"""Huawei Line Monitor: small web app that polls the Huawei DN8245X6-10 and shows VDSL line health.

Run:  python -m app.server   (settings come from environment variables / .env)
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import os
import time
from dataclasses import asdict
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp
from aiohttp import web

from .router import HuaweiRouter, LoginFailed, SessionLost, BoxError
from .store import Store

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"


def _load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file(BASE.parent / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


CFG = {
    "host": env("ROUTER_HOST", "192.168.18.1"),
    "scheme": env("ROUTER_SCHEME", "https"),
    "user": env("ROUTER_USER", "Epuser"),
    "password": env("ROUTER_PASSWORD"),
    "db_scale": env("DB_SCALE", "tenths"),
    "poll": max(60, int(env("POLL_SECONDS", "300"))),
    "min_refresh": max(30, int(env("MIN_REFRESH_SECONDS", "60"))),
    "max_backoff": int(env("MAX_BACKOFF_SECONDS", "1800")),
    "tz": env("TZ", "Europe/Dublin"),
    "port": int(env("PORT", "8080")),
    "data": Path(env("DATA_DIR", str(BASE.parent / "data"))),
    "keep_days": int(env("KEEP_DAYS", "90")),
    "app_password": env("APP_PASSWORD"),
    "debug": env("DEBUG_ENDPOINTS", "0") == "1",
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("server")
TZ = ZoneInfo(CFG["tz"])
RESYNC_GAP = 90  # seconds: a new sync time this much later than the last one = the line re-synced


class Monitor:
    def __init__(self):
        self.store = Store(CFG["data"] / "line.db")
        self.router = HuaweiRouter(CFG["host"], CFG["user"], CFG["password"], CFG["scheme"], CFG["db_scale"])
        self.lock = asyncio.Lock()
        self.polls = 0
        self.fails = 0
        self.login_fails = 0
        self.wake = asyncio.Event()
        stopped = self.store.get_meta("stopped_since")  # kept in the database, so a restart stays stopped
        self.state = {"ok": None, "error": None, "log_error": None, "retry_in": None,
                      "last_ok_ts": None, "last_try_ts": None, "last_log_ts": None, "paused_until": None,
                      "stopped_since": float(stopped) if stopped else None}
        if stopped:
            log.info("Monitoring is stopped (from the dashboard); press Start monitoring to resume")

    def set_monitoring(self, on: bool) -> None:
        """Stop readings until started again (survives restarts), or start them and read right away."""
        if on:
            self.state["stopped_since"] = None
            self.state["paused_until"] = None
            self.store.set_meta("stopped_since", "")
            self.wake.set()  # take a reading now instead of waiting out the current sleep
        elif not self.state["stopped_since"]:
            now = time.time()
            self.state["stopped_since"] = now
            self.state["retry_in"] = None
            self.store.set_meta("stopped_since", str(now))
        log.info("Monitoring %s", "started" if on else "stopped until started again")

    async def poll(self, manual: bool = False) -> None:
        async with self.lock:
            if self.state["stopped_since"]:
                return  # stopped from the dashboard: no logins to the box at all, Refresh included
            last = self.state["last_try_ts"]
            if manual and last and time.time() - last < CFG["min_refresh"]:
                return  # be gentle with the box: a Refresh within a minute shows the last reading
            if manual and self.fails and last and time.time() - last < self._delay():
                return  # backing off after errors; don't let Refresh hammer the box
            paused = self.state["paused_until"]
            if paused and time.time() < paused and not manual:
                return  # the box allows one web login at a time; leave it to the person using it
            if self.login_fails >= 2:
                return  # wrong password twice: stop before the box's 3-strike lockout; needs a restart
            self.state["last_try_ts"] = time.time()
            try:
                sample = await self.router.fetch()
            except Exception as e:  # noqa: BLE001
                self.fails += 1
                if isinstance(e, LoginFailed):
                    self.login_fails += 1
                    self.fails = max(self.fails, 10)  # wait the longest backoff before a second try
                self.state.update(ok=False, error=_friendly(e), retry_in=self._delay())
                log.warning("Poll failed (next try in %ds): %s", self._delay(), str(e).splitlines()[0][:120])
                return
            self.fails = 0
            self.login_fails = 0
            self.state["retry_in"] = None
            self.state.update(ok=True, error=None, last_ok_ts=sample.ts,
                              line={"standard": sample.standard, "profile": sample.profile})
            self._record(sample)

    def _record(self, s) -> None:
        prev_reset = self.store.get_meta("last_reset_ts")
        if s.reset_ts:
            if prev_reset and s.reset_ts - float(prev_reset) > RESYNC_GAP:
                self.store.add_event(s.reset_ts, "resync", "poll", "Line re-synced (seen by the monitor)")
            self.store.set_meta("last_reset_ts", str(s.reset_ts))
        was_up = self.store.get_meta("was_up")
        if not s.is_up and was_up != "0":
            self.store.add_event(s.ts, "down", "poll", f"Line status: {s.status}")
        self.store.set_meta("was_up", "1" if s.is_up else "0")
        self.store.add_sample(s)

    def _delay(self) -> int:
        if self.login_fails >= 2:
            return 3600
        if not self.fails:
            return CFG["poll"]
        return min(CFG["poll"] * 2 ** self.fails, CFG["max_backoff"])

    async def loop(self) -> None:
        while True:
            self.polls += 1
            await self.poll()
            if self.polls % 500 == 0:
                self.store.prune(CFG["keep_days"])
            try:  # sleep until the next reading, or until monitoring is started again
                await asyncio.wait_for(self.wake.wait(), self._delay())
            except asyncio.TimeoutError:
                pass
            self.wake.clear()

    # ------------------------------------------------------------ views
    def drops(self, since: float) -> list[dict]:
        ev = self.store.events_since(since - 900)
        downs = [e for e in ev if e["kind"] == "down"]
        resyncs = [e for e in ev if e["kind"] == "resync"]
        used = set()
        out = []
        for d in downs:
            match = next((r for r in resyncs if id(r) not in used and d["ts"] < r["ts"] <= d["ts"] + 600), None)
            if match:
                used.add(id(match))
            out.append({"down_ts": d["ts"], "up_ts": match["ts"] if match else None,
                        "duration_s": (match["ts"] - d["ts"]) if match else None,
                        "source": d["source"], "text": d["text"]})
        for r in resyncs:
            if id(r) not in used:
                out.append({"down_ts": None, "up_ts": r["ts"], "duration_s": None,
                            "source": r["source"], "text": r["text"]})
        out = [o for o in out if (o["down_ts"] or o["up_ts"]) >= since]
        out.sort(key=lambda o: o["down_ts"] or o["up_ts"], reverse=True)
        return out

    def status(self, range_key: str) -> dict:
        now = time.time()
        span = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}.get(range_key, 86400)
        all_drops = self.drops(now - 30 * 86400)
        t = lambda o: o["down_ts"] or o["up_ts"]  # noqa: E731
        midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        return {
            "now": now,
            "tz": CFG["tz"],
            "poll_seconds": CFG["poll"],
            "router": {"host": CFG["host"], "info": self.router.device_info, **self.state},
            "current": self.store.last_sample(),
            "history": self.store.samples_since(now - span),
            "drops": [o for o in all_drops if t(o) >= now - span],
            "counts": {
                "h24": sum(1 for o in all_drops if t(o) >= now - 86400),
                "d7": sum(1 for o in all_drops if t(o) >= now - 7 * 86400),
                "d30": len(all_drops),
            },
            "range": range_key,
        }


def _friendly(e: Exception) -> str:
    msg = str(e) or type(e).__name__
    if isinstance(e, LoginFailed):
        return f"Login to the Huawei box failed. {msg}"
    if isinstance(e, SessionLost):
        return "The Huawei box didn't accept the session. Too many people logged in to its web page?"
    if isinstance(e, BoxError):
        return f"The Huawei box's web interface returned an error ({msg}). The monitor is backing off."
    if isinstance(e, (aiohttp.ClientConnectionError, asyncio.TimeoutError, OSError)):
        return f"Can't reach the Huawei box at {CFG['host']}. ({msg[:120]})"
    return f"{type(e).__name__}: {msg[:200]}"


# ---------------------------------------------------------------- web


PUBLIC = {"/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png",
          "/favicon.ico", "/favicon-32.png", "/healthz"}


@web.middleware
async def security(request: web.Request, handler):
    pw = CFG["app_password"]
    if pw and request.path not in PUBLIC:
        ok = False
        h = request.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                _, given = base64.b64decode(h[6:]).decode().split(":", 1)
                ok = hmac.compare_digest(given, pw)
            except Exception:  # noqa: BLE001
                ok = False
        if not ok:
            return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="Line Monitor"'})
    resp = await handler(request)
    resp.headers.update({
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                   "script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
    })
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    elif "Cache-Control" not in resp.headers:
        # static files: browsers must check for a new version (cheap ETag check), so an update
        # never leaves an old app.js / style.css cached next to a new index.html
        resp.headers["Cache-Control"] = "no-cache"
    return resp


async def h_pause(request: web.Request):
    """Stop the automatic readings for a while (the box allows one web login at a time)."""
    mon: Monitor = request.app["mon"]
    try:
        minutes = max(0, min(24 * 60, int(request.query.get("minutes", "60"))))
    except ValueError:
        raise web.HTTPBadRequest()
    mon.state["paused_until"] = time.time() + minutes * 60 if minutes else None
    log.info("Readings %s", f"paused for {minutes} min" if minutes else "resumed")
    return web.json_response(mon.status(request.query.get("range", "24h")))


async def h_monitoring(request: web.Request):
    """Stop monitoring until started again (?on=0), or start it (?on=1)."""
    mon: Monitor = request.app["mon"]
    on = request.query.get("on")
    if on not in ("0", "1"):
        raise web.HTTPBadRequest()
    mon.set_monitoring(on == "1")
    return web.json_response(mon.status(request.query.get("range", "24h")))


async def h_status(request: web.Request):
    mon: Monitor = request.app["mon"]
    return web.json_response(mon.status(request.query.get("range", "24h")))


async def h_refresh(request: web.Request):
    mon: Monitor = request.app["mon"]
    await mon.poll(manual=True)
    return web.json_response(mon.status(request.query.get("range", "24h")))


async def h_debug_parse(request: web.Request):
    """Read the DSL page now and show what the app understood."""
    if not CFG["debug"]:
        raise web.HTTPNotFound()
    mon: Monitor = request.app["mon"]
    try:
        async with mon.lock:
            s = await mon.router.fetch()
        return web.json_response({"device": mon.router.device_info, "sample": asdict(s)}, dumps=_dumps)
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": _friendly(e)}, status=502)


def _dumps(obj):
    import json
    return json.dumps(obj, indent=2, default=str)


async def h_index(_):
    return web.FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


async def h_health(_):
    return web.Response(text="ok")


async def on_start(app: web.Application):
    app["task"] = asyncio.create_task(app["mon"].loop())


async def on_stop(app: web.Application):
    app["task"].cancel()


def make_app() -> web.Application:
    if not CFG["password"]:
        log.warning("ROUTER_PASSWORD is not set; logins to the Huawei box will fail.")
    app = web.Application(middlewares=[security])
    app["mon"] = Monitor()
    app.router.add_get("/", h_index)
    app.router.add_get("/healthz", h_health)
    app.router.add_get("/api/status", h_status)
    app.router.add_post("/api/refresh", h_refresh)
    app.router.add_post("/api/pause", h_pause)
    app.router.add_post("/api/monitoring", h_monitoring)
    app.router.add_get("/api/debug/parse", h_debug_parse)
    app.router.add_static("/", STATIC, show_index=False, append_version=False)
    app.on_startup.append(on_start)
    app.on_cleanup.append(on_stop)
    return app


if __name__ == "__main__":
    log.info("Line Monitor on port %s, router %s, polling every %ss", CFG["port"], CFG["host"], CFG["poll"])
    web.run_app(make_app(), port=CFG["port"], access_log=None)
