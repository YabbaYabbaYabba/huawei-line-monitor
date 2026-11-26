"""Talks to the Huawei DN8245X6-10 home gateway and turns its DSL page into line stats.

The box has no JSON API. Its own web pages carry the values as JavaScript, e.g.
the DSL information page (/html/ssmp/deviceinfo/dslinfo.asp) contains

    new DSLInfo("InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig","Up","20480","84911",...)

Rates are kbps, attenuation / noise margin / power are tenths of a dB, and
ShowtimeStart is the number of seconds since the line last synced.

Login works like the box's own login page (EUCOMMON firmware):
  1. POST /asp/GetRandCount.asp            -> one-time token
  2. POST /login.cgi  UserName, PassWord=base64(password), Language, x.X_HW_Token
     -> Set-Cookie: Cookie=sid=...
  3. read pages with that cookie
  4. POST /logout.cgi?RequestFile=html/logout.html with the page's onttoken

The box locks logins for a while after 3 wrong passwords, and it allows only a
few web sessions. So every read is one login, one or two page reads and a logout,
and a failed login is never retried straight away.
"""

from __future__ import annotations

import base64
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp

log = logging.getLogger("router")

DSL_PAGE = "/html/ssmp/deviceinfo/dslinfo.asp"
INFO_PAGE = "/html/ssmp/deviceinfo/deviceinfo.asp"
LANG = "english"

# Field order of the page's JavaScript constructors (from dslinfo.asp / deviceinfo.asp)
DSL_FIELDS = ["domain", "Status", "UpstreamCurrRate", "DownstreamCurrRate", "UpstreamMaxRate",
              "DownstreamMaxRate", "UpstreamNoiseMargin", "DownstreamNoiseMargin", "StandardUsed",
              "ModulationType", "UpstreamAttenuation", "DownstreamAttenuation", "UpstreamPower",
              "DownstreamPower", "ShowtimeStart", "X_Sra", "VectoringState", "X_AllowedProfiles",
              "X_ConfigMode", "DataPath", "X_UpInterleaveDepth", "InterleaveDepth",
              "X_InterleaveDelayUs", "X_InterleaveDelayDs", "ACTINP", "ACTINPus"]
TEST_FIELDS = ["domain", "ATUCCRCErrors", "CRCErrors", "ATUCFECErrors", "FECErrors"]
SNR_FIELDS = ["domain", "UpstreamNoiseMargin", "DownstreamNoiseMargin"]
INFO_FIELDS = ["domain", "SerialNumber", "HardwareVersion", "SoftwareVersion", "ModelName", "VendorID",
               "ReleaseTime", "Mac", "Description", "ManufactureInfo", "DeviceAlias"]


@dataclass
class LineSample:
    ts: float
    status: str | None = None
    ds_rate: float | None = None  # Mbps, current sync
    us_rate: float | None = None
    ds_max: float | None = None  # Mbps, attainable line maximum
    us_max: float | None = None
    ds_att: float | None = None  # dB
    us_att: float | None = None
    ds_nm: float | None = None  # dB, noise margin (SNR margin)
    us_nm: float | None = None
    uptime_s: int | None = None  # seconds since the line last synced
    reset_ts: float | None = None  # epoch when the line last synced
    crc_ds: int | None = None  # CRC errors since sync, near end (download)
    crc_us: int | None = None  # far end (upload)
    fec_ds: int | None = None
    fec_us: int | None = None
    standard: str | None = None
    profile: str | None = None
    raw: dict[str, str] = field(default_factory=dict)

    @property
    def is_up(self) -> bool:
        return (self.status or "").lower() in ("up", "showtime", "connected")


class LoginFailed(Exception):
    """Wrong username or password (or logins locked)."""


class SessionLost(Exception):
    """The box answered with its login page instead of the data."""


class BoxError(Exception):
    """The box answered with an HTTP error."""


# ---------------------------------------------------------------- parsing

_ESC = re.compile(r"\\x([0-9a-fA-F]{2})|\\u([0-9a-fA-F]{4})|\\(.)")


def _unescape(s: str) -> str:
    def rep(m: re.Match) -> str:
        if m.group(1):
            return chr(int(m.group(1), 16))
        if m.group(2):
            return chr(int(m.group(2), 16))
        return m.group(3)
    return _ESC.sub(rep, s)


def js_objects(page: str, ctor: str) -> list[list[str]]:
    """Arguments of every `new <ctor>("a","b",...)` in a page, unescaped."""
    out = []
    for m in re.finditer(r"new\s+" + re.escape(ctor) + r"\s*\(((?:\s*\"(?:[^\"\\]|\\.)*\"\s*,?)*)\)", page):
        out.append([_unescape(a) for a in re.findall(r"\"((?:[^\"\\]|\\.)*)\"", m.group(1))])
    return out


def _record(page: str, ctor: str, fields: list[str]) -> dict[str, str]:
    objs = js_objects(page, ctor)
    return dict(zip(fields, objs[0])) if objs else {}


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(str(v).strip().split()[0])
    except (ValueError, IndexError):
        return None


def _db(v: Any, scale: str) -> float | None:
    """The box reports dB as tenths (218 = 21.8 dB)."""
    n = _num(v)
    if n is None:
        return None
    if scale != "db":
        n = n / 10
    return round(n, 1)


def _mbps(v: Any) -> float | None:
    n = _num(v)
    return None if n is None else round(n / 1000, 1)


def _int(v: Any) -> int | None:
    n = _num(v)
    return None if n is None else int(n)


def has_dsl_data(page: str) -> bool:
    return bool(js_objects(page, "DSLInfo"))


def parse_dsl_page(page: str, db_scale: str = "tenths", now: float | None = None) -> LineSample:
    now = now or time.time()
    d = _record(page, "DSLInfo", DSL_FIELDS)
    snr = _record(page, "DSLInfoSNR", SNR_FIELDS)
    tst = _record(page, "DSLInfoTEST", TEST_FIELDS)

    s = LineSample(ts=now)
    s.status = d.get("Status") or None
    s.ds_rate = _mbps(d.get("DownstreamCurrRate"))
    s.us_rate = _mbps(d.get("UpstreamCurrRate"))
    s.ds_max = _mbps(d.get("DownstreamMaxRate"))
    s.us_max = _mbps(d.get("UpstreamMaxRate"))
    s.ds_att = _db(d.get("DownstreamAttenuation"), db_scale)
    s.us_att = _db(d.get("UpstreamAttenuation"), db_scale)
    # The page shows the separately-read SNR values when it has them; so do we
    s.ds_nm = _db(snr.get("DownstreamNoiseMargin") or d.get("DownstreamNoiseMargin"), db_scale)
    s.us_nm = _db(snr.get("UpstreamNoiseMargin") or d.get("UpstreamNoiseMargin"), db_scale)
    s.standard = d.get("StandardUsed") or None
    s.profile = d.get("ModulationType") or None
    s.crc_ds, s.crc_us = _int(tst.get("CRCErrors")), _int(tst.get("ATUCCRCErrors"))
    s.fec_ds, s.fec_us = _int(tst.get("FECErrors")), _int(tst.get("ATUCFECErrors"))

    up = _num(d.get("ShowtimeStart"))
    if up is not None and up >= 0 and s.is_up:
        s.uptime_s = int(up)
        s.reset_ts = round(now - up)
    s.raw = {k: v for k, v in d.items() if k != "domain"}
    return s


def parse_device_info(page: str) -> dict[str, str]:
    d = _record(page, "stDeviceInfo", INFO_FIELDS)
    return {"model_name": d.get("ModelName", ""), "software_version": d.get("SoftwareVersion", ""),
            "hardware_version": d.get("HardwareVersion", ""), "description": d.get("Description", "")}


def page_token(page: str) -> str | None:
    m = re.search(r"<input[^>]*id=[\"']hwonttoken[\"'][^>]*>", page) or \
        re.search(r"<input[^>]*name=[\"']onttoken[\"'][^>]*>", page)
    if not m:
        return None
    v = re.search(r"value=[\"']([^\"']*)[\"']", m.group(0))
    return v.group(1) if v else None


def login_page_lock(page: str) -> tuple[int, int]:
    """(failed attempts, lock minutes left) from the login page's script variables."""
    def var(name: str) -> int:
        m = re.search(r"var\s+" + name + r"\s*=\s*'(\d*)'", page)
        return int(m.group(1)) if m and m.group(1) else 0
    return var("LoginTimes"), var("LockLeftTime")


# ---------------------------------------------------------------- client


class HuaweiRouter:
    """Reads the Huawei box with one short session per read: login, read, logout."""

    def __init__(self, host: str, username: str, password: str, scheme: str = "https",
                 db_scale: str = "tenths"):
        self.host = host
        self.username = username
        self.password = password
        self.base = f"{scheme}://{host}"
        self.db_scale = db_scale
        self.device_info: dict[str, str] = {}
        self.logins = 0

    def _session(self) -> aiohttp.ClientSession:
        # Cookies are handled by hand: the box's cookie is literally named "Cookie" and its
        # value contains ':' and '=', which cookie jars like to quote.
        return aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20),
            cookie_jar=aiohttp.DummyCookieJar(),
            connector=aiohttp.TCPConnector(ssl=False, limit=1),  # the box uses a self-signed certificate
            headers={"User-Agent": "Mozilla/5.0 (line-monitor)"},
        )

    async def _text(self, resp: aiohttp.ClientResponse) -> str:
        if resp.status >= 400:
            raise BoxError(f"HTTP {resp.status} from {resp.url.path}")
        return (await resp.read()).decode("utf-8", "replace").lstrip("\ufeff")

    async def _login(self, http: aiohttp.ClientSession) -> str:
        pre = f"Cookie=body:Language:{LANG}:id=-1"
        async with http.post(self.base + "/asp/GetRandCount.asp", headers={"Cookie": pre}) as r:
            token = (await self._text(r)).strip()
        form = {"UserName": self.username,
                "PassWord": base64.b64encode(self.password.encode()).decode(),
                "Language": LANG, "x.X_HW_Token": token}
        async with http.post(self.base + "/login.cgi", data=form, headers={"Cookie": pre},
                             allow_redirects=False) as r:
            await self._text(r)
            sid = None
            for h in r.headers.getall("Set-Cookie", []):
                m = re.match(r"\s*Cookie=([^;]*sid=[^;]*)", h)
                if m:
                    sid = "Cookie=" + m.group(1)
        if not sid:
            tries, lock = 0, 0
            try:
                async with http.get(self.base + "/", headers={"Cookie": pre}) as r:
                    tries, lock = login_page_lock(await self._text(r))
            except Exception:  # noqa: BLE001
                pass
            if lock:
                raise LoginFailed(f"The box has locked logins for {lock} more minute(s) after wrong passwords.")
            raise LoginFailed("Check ROUTER_USER and ROUTER_PASSWORD."
                              + (f" ({tries} failed attempt(s); the box locks logins after 3.)" if tries else ""))
        self.logins += 1
        return sid

    async def _get(self, http: aiohttp.ClientSession, cookie: str, path: str) -> str:
        async with http.get(self.base + path, headers={"Cookie": cookie}, allow_redirects=False) as r:
            if r.status in (301, 302, 303, 307):
                raise SessionLost("The box sent the login page instead of the data.")
            return await self._text(r)

    async def _logout(self, http: aiohttp.ClientSession, cookie: str, token: str | None) -> None:
        try:
            async with http.post(self.base + "/logout.cgi?RequestFile=html/logout.html",
                                 data={"x.X_HW_Token": token or ""}, headers={"Cookie": cookie},
                                 allow_redirects=False) as r:
                await r.read()
        except Exception as e:  # noqa: BLE001
            log.debug("Logout failed: %s", e)

    async def read_pages(self, paths: list[str]) -> list[str]:
        """Log in, fetch each page, log out. Returns the pages' HTML."""
        async with self._session() as http:
            cookie = await self._login(http)
            pages: list[str] = []
            try:
                for p in paths:
                    pages.append(await self._get(http, cookie, p))
            finally:
                token = next((t for t in map(page_token, reversed(pages)) if t), None)
                await self._logout(http, cookie, token)
            return pages

    async def fetch(self) -> LineSample:
        paths = [DSL_PAGE] if self.device_info else [INFO_PAGE, DSL_PAGE]
        pages = await self.read_pages(paths)
        if len(pages) == 2:
            self.device_info = {k: v for k, v in parse_device_info(pages[0]).items() if v}
        dsl = pages[-1]
        if not has_dsl_data(dsl):
            raise SessionLost("The DSL page had no line data (session not accepted).")
        return parse_dsl_page(dsl, self.db_scale)

    async def close(self) -> None:
        """Nothing stays open between reads."""
