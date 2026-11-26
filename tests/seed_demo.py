"""Fills a data folder with a week of made-up readings, for screenshots and trying the UI.

    python tests/seed_demo.py demo-data
    DATA_DIR=demo-data ROUTER_HOST=127.0.0.1:8099 ROUTER_SCHEME=http ROUTER_PASSWORD=x python -m app.server

Nothing here comes from a real line.
"""

import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.router import LineSample  # noqa: E402
from app.store import Store  # noqa: E402

out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-data")
db = out / "line.db"
if db.exists():
    db.unlink()
st = Store(db)
random.seed(7)
now = time.time()
start = now - 7 * 86400
drops = sorted(now - h * 3600 for h in (150, 97, 30.5, 5.2))  # hours ago
last_sync = start - 3 * 86400
t = start
crc = fec = 0
while t < now - 120:
    if drops and t >= drops[0]:
        down = drops.pop(0)
        st.add_event(down, "down", "poll", "Line status: NoSignal")
        last_sync = round(down + random.randint(60, 140))
        st.add_event(last_sync, "resync", "poll", "Line re-synced (seen by the monitor)")
        crc = fec = 0
        t = last_sync + 30
    day = math.sin((t % 86400) / 86400 * 2 * math.pi)
    crc += random.choice([0, 0, 0, 0, 1])
    fec += random.randint(20, 60)
    s = LineSample(ts=t, status="Up",
                   ds_rate=round(84.9 + random.choice([0, 0, -1.3]), 1), us_rate=20.5,
                   ds_max=round(87.8 + random.uniform(-1.5, 1.0) + day, 1), us_max=41.0,
                   ds_att=round(21.7 + random.choice([0, 0.1, -0.1]), 1), us_att=37.9,
                   ds_nm=round(9.6 + 0.6 * day + random.uniform(-0.4, 0.4), 1), us_nm=21.8,
                   crc_ds=crc, crc_us=crc // 4, fec_ds=fec, fec_us=fec // 900)
    s.uptime_s = int(t - last_sync)
    s.reset_ts = round(last_sync)
    st.add_sample(s)
    t += 300
st.set_meta("last_reset_ts", str(round(last_sync)))
st.set_meta("was_up", "1")
print(f"wrote {db}; run the fake box with FAKE_SYNC_TS={round(last_sync)}")
