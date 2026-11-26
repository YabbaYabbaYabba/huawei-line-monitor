"""A fake Huawei DN8245X6-10 for trying the app without the real box.

    python tests/fake_router.py            # listens on 127.0.0.1:8099 (plain HTTP)
    ROUTER_HOST=127.0.0.1:8099 ROUTER_SCHEME=http ROUTER_PASSWORD=x python -m app.server

It logs in like the real box (token from /asp/GetRandCount.asp, base64 password
to /login.cgi, session cookie "Cookie=sid=..."), serves the DSL and device pages
with their values embedded as JavaScript, and allows one session at a time.
The fake line re-syncs every RESYNC_EVERY seconds (default 300).

FAKE_PASSWORD=pw makes it check the password; after 3 wrong ones it locks logins.
"""

import base64
import os
import random
import secrets
import time

from aiohttp import web

START = time.time()
RESYNC_EVERY = int(os.environ.get("RESYNC_EVERY", "300"))
FAKE_USER = os.environ.get("FAKE_USER", "Epuser")
PASSWORD_OK = os.environ.get("FAKE_PASSWORD")  # unset = any password works
STATS = {"logins": 0, "logouts": 0, "auth_failures": 0, "pages": 0}
STATE = {"tokens": set(), "sid": None, "page_token": None, "fails": 0, "locked_until": 0}


def esc(s: str) -> str:
    """Escape like the box: non-alphanumerics as \\xNN."""
    return "".join(c if c.isalnum() else f"\\x{ord(c):02x}" for c in str(s))


def js(ctor: str, *args) -> str:
    return f"new {ctor}(" + ",".join(f'"{esc(a)}"' for a in args) + ")"


SYNC_TS = float(os.environ.get("FAKE_SYNC_TS", "0"))  # fixed "line synced at" time (no re-syncs)


def showtime() -> int:
    if SYNC_TS:
        return int(time.time() - SYNC_TS)
    return int((time.time() - START) % RESYNC_EVERY) + 60


def token_input() -> str:
    STATE["page_token"] = secrets.token_hex(16)
    return f'<input type="hidden" name="onttoken" id="hwonttoken" value="{STATE["page_token"]}">'


def dsl_page() -> str:
    att, nm = 217 + random.randint(-2, 2), 96 + random.randint(-4, 4)
    up = showtime()
    info = js("DSLInfo", "InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig", "Up", "20480", "84911",
              "40973", "87785", "218", str(nm), "G.993.5", "Vdsl2_Vectoring", "379", str(att), "28", "136",
              str(up), "1", "1", "511", "ALL", "Interleaved", "4", "5", "0", "11", "133", "40")
    test = js("DSLInfoTEST", "InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig.Stats.Total",
              "0", str(up // 600), "6", str(up * 15))
    snr = js("DSLInfoSNR", "InternetGatewayDevice.WANDevice.1.WANDSLInterfaceConfig", "218", str(nm))
    return f"""<html><head><script language="JavaScript" type="text/javascript">
function DSLInfo(domain,Status,UpstreamCurrRate) {{ this.domain = domain; }}
var DSLInfos = new Array({info},null);
var DSLTests = new Array({test},null);
var DSLSnrs = new Array({snr},null);
var Channel = new Array(new stDSLInfoChannelType("InternetGatewayDevice.X_HW_DSLCONFIG.X_HW_WANDSLInterfaceConfig.1","Interleaved","4","5"),null);
</script></head><body>{token_input()}<div>DSL Information</div></body></html>"""


def info_page() -> str:
    d = js("stDeviceInfo", "InternetGatewayDevice.DeviceInfo", "FAKE00000001", "3B1A.C", "V500R023C00SPC310",
           "DN8245X6-10", "HWTC", "2025-03-30_08:06:43 ", "00:11:22:33:44:55",
           "OptiXstar DN8245X6-10 Home Gateway (fake)", "FAKE", "")
    return f"<html><script>var deviceInfo = new Array({d},null);</script><body>{token_input()}</body></html>"


def login_page() -> str:
    lock = max(0, int((STATE["locked_until"] - time.time() + 59) // 60))
    return (f"<html><script>var FailStat = '0';\nvar LoginTimes = '{STATE['fails']}';\n"
            f"var LockLeftTime = '{lock}';\nvar errloginlockNum = '3';</script><body>login</body></html>")


def session_ok(request) -> bool:
    c = request.headers.get("Cookie", "")
    return STATE["sid"] is not None and f"sid={STATE['sid']}" in c


async def rand_count(_):
    t = secrets.token_hex(32)
    STATE["tokens"].add(t)
    return web.Response(text="\ufeff" + t)


async def login(request):
    f = await request.post()
    token_ok = f.get("x.X_HW_Token") in STATE["tokens"]
    STATE["tokens"].discard(f.get("x.X_HW_Token"))
    pw = base64.b64decode(f.get("PassWord", "")).decode(errors="replace")
    locked = time.time() < STATE["locked_until"]
    good = token_ok and not locked and f.get("UserName") == FAKE_USER and (PASSWORD_OK is None or pw == PASSWORD_OK)
    if not good:
        STATS["auth_failures"] += 1
        if not locked and token_ok:
            STATE["fails"] += 1
            if STATE["fails"] >= 3:
                STATE["locked_until"] = time.time() + 60
                STATE["fails"] = 0
        return web.Response(text="<html><script>window.location='/';</script></html>", content_type="text/html")
    STATE["fails"] = 0
    STATS["logins"] += 1
    STATE["sid"] = secrets.token_hex(32)  # one session at a time: a new login replaces the old one
    r = web.Response(text="<html><script>window.location='/index.asp';</script></html>", content_type="text/html")
    r.headers["Set-Cookie"] = f"Cookie=sid={STATE['sid']}:Language:english:id=1;path=/;HttpOnly"
    return r


async def logout(request):
    f = await request.post()
    if session_ok(request) and f.get("x.X_HW_Token") == STATE["page_token"]:
        STATE["sid"] = None
        STATS["logouts"] += 1
    return web.Response(text="<html>bye</html>", content_type="text/html")


def page(fn):
    async def h(request):
        if not session_ok(request):
            raise web.HTTPFound("/")
        STATS["pages"] += 1
        return web.Response(text=fn(), content_type="text/html")
    return h


async def root(_):
    return web.Response(text=login_page(), content_type="text/html")


async def stats(_):
    return web.json_response({**STATS, "session_open": STATE["sid"] is not None})


app = web.Application()
app.router.add_get("/", root)
app.router.add_get("/stats", stats)
app.router.add_post("/asp/GetRandCount.asp", rand_count)
app.router.add_post("/login.cgi", login)
app.router.add_post("/logout.cgi", logout)
app.router.add_get("/html/ssmp/deviceinfo/dslinfo.asp", page(dsl_page))
app.router.add_get("/html/ssmp/deviceinfo/deviceinfo.asp", page(info_page))

if __name__ == "__main__":
    web.run_app(app, host="127.0.0.1", port=int(os.environ.get("FAKE_PORT", "8099")))
