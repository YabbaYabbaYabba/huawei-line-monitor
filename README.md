# Huawei Line Monitor

A small web app for the **Huawei DN8245X6-10** (OptiXstar home gateway) on a VDSL2 line, such as the one Pure Telecom sends out on Open eir. It reads the line from the box, keeps a history, and shows it on an iPhone-friendly page with a **Refresh** button:

- **Sync speed** down/up, and the line maximum
- **Downstream attenuation**, with a quality rating
- **Noise margin** down/up
- **Line resets**: when the line last re-synced, and every drop with its date and time and how long it was offline
- **CRC and FEC error counts** since the last sync
- Charts of attenuation, sync speed and noise margin over 24 hours, 7 days or 30 days, with drops marked

It is the sister project of [pure-line-monitor](https://github.com/YabbaYabbaYabba/pure-line-monitor), which does the same for Pure's Sagemcom box. The dashboard is the same; only the way it talks to the router is different.

| Dark | Light |
| --- | --- |
| <img src="docs/screenshot-dark.png" width="300"> | <img src="docs/screenshot-light.png" width="300"> |

*(Screenshots use demo data from the fake router in `tests/`.)*

## Two ways to run it

| | **NAS (Docker)** | **iPhone only (Scriptable)** |
| --- | --- | --- |
| Needs | An always-on NAS or PC at home | Just the iPhone and the free Scriptable app |
| Readings | Every 5 minutes, 24/7 | When you open the app, and when iOS refreshes the widget (roughly every 15–30 minutes) |
| Drop history | Complete | Gaps while the phone is away or idle |
| Home-screen widget | – | Yes |

Both show the same dashboard. The iPhone-only version is a backup for when the NAS is down.

## One login at a time

The Huawei box allows **one web login per user**. Each reading logs in, reads the DSL page and logs out again, and that ends any other session for the same user. So if you have the box's own admin page open in a browser, the next reading logs you out of it.

When you want to use the box's admin page, tap **Pause 1 h** at the bottom of the dashboard (or stop the container). **Resume readings** starts them again. A reading takes about a second, so the chance of it landing while you click around is small, but it does happen.

## Stop and start monitoring

The bar under the title always says whether monitoring is on ("Monitoring on · reads every 5 min") and has the **Refresh** button next to a red **Stop** button. Tap **Stop** to stop all readings until you decide to monitor the line again. While stopped:

- the bar says **Monitoring stopped** in red, Refresh is greyed out and the red **Stop** button becomes a green **Start** button
- nothing logs in to the Huawei box: no automatic readings and no Refresh
- the dashboard shows the last reading, the history and a **Stopped** badge
- it stays stopped across container restarts and NAS reboots (the setting is kept in the database in `/data`)

Tap **Start** to take a reading straight away and go back to a reading every 5 minutes.

The same thing from a script: `curl -X POST "http://NAS:8080/api/monitoring?on=0"` stops it and `?on=1` starts it (add `-u x:APP_PASSWORD` if you set one).

## iPhone only (Scriptable)

The app runs inside [Scriptable](https://apps.apple.com/app/scriptable/id1405459188), a free app that runs JavaScript on iOS. Safari can't do this, because it won't let a web page talk to the Huawei box; Scriptable can. The box's password is stored in the iPhone **Keychain** and only ever sent to the box.

**Install (once):**
1. Install **Scriptable** from the App Store and open it.
2. Tap **+** (top right), then tap the title and name the script `Install Huawei Line Monitor`.
3. Paste in the contents of [`scriptable/Install Huawei Line Monitor.js`](scriptable/Install%20Huawei%20Line%20Monitor.js). On GitHub, open the file and tap the **copy** button.
4. Tap **▶︎** (bottom right). A new script, **Huawei Line Monitor**, appears in the list. Run the installer again any time to update.

**First run (on home Wi-Fi):**
1. Tap **Huawei Line Monitor**. Enter the box address (`192.168.18.1`), username (`Epuser`, or whatever you log in to the box with) and password.
2. When iOS asks **"Scriptable would like to find and connect to devices on your local network"**, tap **Allow**. Without it, the app can't reach the box. To change it later: Settings → Privacy & Security → Local Network → Scriptable.
3. The dashboard opens. Tap **Refresh** to read again. **Settings** at the bottom changes the login or clears the history.

**Home-screen widget:** long-press the home screen → **+** → **Scriptable** → pick the small or medium size → **Add Widget**. Then long-press the widget → **Edit Widget** → Script: **Huawei Line Monitor**. It shows download sync, attenuation and drops in the last 24 hours. Tapping it opens the full dashboard. Lock-screen widgets work too.

**How it treats the box:** each read is one login, one or two page reads and a logout. It reads at most once a minute, and after any error it leaves the box alone for 10, then 20, then 30 minutes. After a wrong password it stops completely until you change the login in **Settings**, so it can never trigger the box's lockout (3 wrong passwords).

It only works on home Wi-Fi, or over a VPN that can reach 192.168.18.1. Away from home it shows the last reading and says it can't reach the box.

The script is built from `scriptable/src/` plus the shared dashboard in `app/static/` (`python scriptable/build.py`). Edit those files, not the generated `scriptable/Huawei Line Monitor.js`.

## How it works

```
iPhone (Safari / home-screen app)
        │  http://<nas>:8087
        ▼
Line Monitor (Docker on the NAS) ── reads every 5 min + on Refresh ──▶ Huawei box https://192.168.18.1
        │                                                              (its own web pages)
        └─ SQLite history in ./data
```

The box has no API. Its web pages carry the values as JavaScript, so the app reads the same page you see under **Information → DSL** (`/html/ssmp/deviceinfo/dslinfo.asp`) and picks the numbers out of it. Rates are in kbit/s, attenuation and noise margin in tenths of a dB, and the DSL up time in seconds.

Logging in works like the box's own login page: a one-time token from `/asp/GetRandCount.asp`, then the username and base64-encoded password to `/login.cgi` over HTTPS. The box uses a self-signed certificate, so the app doesn't check it. The password stays in `.env` on the NAS. It is never sent to the phone or stored in this repo.

**Why it isn't a GitHub Pages site.** A page served from GitHub can't call a device on your home network, and the router password would have to sit in the phone's browser. So GitHub holds the code, and a small server on your own network does the reading.

## Set up on the NAS

You need Docker: Container Station on QNAP, or Docker on UGREEN.

1. **Connect** from PowerShell (Windows) or Terminal (Mac): `ssh <your-admin-user>@<NAS-IP>`.
2. **Get the code.** If the NAS has no `git`, download the archive instead. Paste **one line at a time**:
   ```sh
   cd /share/Container            # or wherever your compose projects live
   wget https://github.com/YabbaYabbaYabba/huawei-line-monitor/archive/refs/heads/main.tar.gz
   tar xzf main.tar.gz && mv huawei-line-monitor-main huawei-line-monitor && cd huawei-line-monitor
   cp .env.example .env
   ```
3. **Add the box's password.** Run `vi .env` and move to the `ROUTER_PASSWORD=` line. Press **Shift+A**, type the password, press **Esc**, then type `:wq` and press Enter. Then lock the file:
   ```sh
   chmod 600 .env
   grep -c '^ROUTER_PASSWORD=.' .env     # prints 1 when the password is set
   ```
   Keep `.env` to plain `NAME=value` lines; some Docker versions reject comments in it.
4. **Check the NAS can reach the box:** `curl -skI https://192.168.18.1/ | head -1` should print an HTTP status line.
5. **Start it** (on QNAP, Docker needs `sudo`):
   ```sh
   sudo docker compose up -d --build
   sudo docker compose logs --tail 20
   ```
6. Open `http://<NAS-IP>:8087` from a device on the home network.

It uses port **8087**, so it can run next to pure-line-monitor (8088) while you switch over. To update later, download the archive again into a new folder, copy your `.env` across, and run `sudo docker compose up -d --build`. The history lives in a Docker volume (`line-data`), so it is kept.

### Without Docker

Any always-on machine with Python 3.10+ on the home network can run it:

```sh
pip install -r requirements.txt
cp .env.example .env   # fill in the password
python -m app.server   # http://<machine>:8080
```

## Put it on your iPhone

1. On the iPhone, connected to home Wi-Fi (or over a VPN), open **Safari** and go to `http://<NAS-IP>:8087`.
2. Tap **Share** → **Add to Home Screen** → **Add**.

It opens full-screen like an app. Tap **Refresh** to read the box straight away. The page also updates itself every minute while open, and the server keeps reading every 5 minutes even when the phone is closed.

## How drops are detected

On each reading, the app works out when the line last synced (now minus the DSL up time). If that time has moved forward since the last reading, the line re-synced, and the app records a drop with the resync time. If the line is down at the moment of a reading, that is recorded too, and the drop's length is shown once the line is back.

With readings 5 minutes apart, several drops in one burst show as one resync. The 7-day history is still clear evidence of an unstable line. Rising CRC errors are a sign of a noisy line even when it doesn't drop.

## Settings (`.env`)

| Setting | Default | Meaning |
| --- | --- | --- |
| `ROUTER_HOST` | `192.168.18.1` | Huawei box address |
| `ROUTER_SCHEME` | `https` | `https` or `http` (the box answers on both) |
| `ROUTER_USER` / `ROUTER_PASSWORD` | `Epuser` / – | Box login (the one printed on its label, or your own) |
| `POLL_SECONDS` | `300` | Seconds between readings (minimum 60) |
| `APP_PASSWORD` | – | If set, the page asks for this password (HTTP basic auth, any username) |
| `DB_SCALE` | `tenths` | `tenths` (box reports 217 for 21.7 dB) or `db` |
| `KEEP_DAYS` | `90` | How long history is kept |
| `DEBUG_ENDPOINTS` | `0` | `1` turns on `/api/debug/parse` (reads the box and shows what was understood) |

## Security notes

- The app only **reads** from the box: it logs in, gets the device and DSL pages and logs out. It never changes settings.
- Wrong password: it waits 30 minutes before a second try, and after a second failure it stops reading until it is restarted. The box locks logins after 3 wrong passwords, so the app never gets there on its own.
- Credentials live only in `.env` on the NAS (git-ignored, `chmod 600`). The browser never sees them.
- The container runs as a non-root user (uid 10001).
- The page is served over plain HTTP on your home network. Don't port-forward it. For access away from home, use a VPN.
- Responses carry a strict Content-Security-Policy (no third-party scripts, fonts or trackers) and `no-store` on API calls.

## Troubleshooting

| You see | Do this |
| --- | --- |
| "Login to the Huawei box failed" | Check the username and password by logging in at https://192.168.18.1. Then restart the app. |
| "The box has locked logins" | Wait the minutes it says, then restart the app. |
| You keep getting logged out of the box's admin page | That's the monitor reading it. Tap **Pause 1 h** (or **Stop**) on the dashboard first. |
| "Can't reach the Huawei box" | Run the reachability check from the NAS (setup step 4) |
| "The Huawei box didn't accept the session" | Someone logged in to the box at the same moment. It sorts itself out on the next reading. |

## Try it without the router

```sh
python tests/fake_router.py &                                                    # fake box on 127.0.0.1:8099
ROUTER_HOST=127.0.0.1:8099 ROUTER_SCHEME=http ROUTER_PASSWORD=x python -m app.server
python tests/test_parsing.py                                                     # parsing checks
FAKE_PASSWORD=pw python tests/fake_router.py &                                   # strict fake box: checks the password, locks after 3
python tests/seed_demo.py demo-data                                              # a week of made-up history (for screenshots)
node tests/scriptable_harness.js scenario.json                                   # runs the iPhone script with stand-in iPhone APIs
```

For the harness, set the router address to `http://127.0.0.1:8099` so the iPhone script talks plain HTTP to the fake box.
