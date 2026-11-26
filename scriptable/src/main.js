// Huawei Line Monitor for iPhone (Scriptable). VDSL line stats and drops from the
// Huawei DN8245X6-10, read straight from the box over home Wi-Fi. No server needed.
// https://github.com/YabbaYabbaYabba/huawei-line-monitor
//
// The box's password is kept in the iPhone Keychain, never in this file.
// Be gentle with the box: one login per read with a proper logout, at most one read a
// minute, a pause after any error, and never a second try after a wrong password
// (the box locks logins after 3).

const VERSION = "1.0.0";
const DEFAULTS = { host: "192.168.18.1", user: "Epuser" };
const KC = { pass: "huawei-line-monitor.password", host: "huawei-line-monitor.host", user: "huawei-line-monitor.user" };
const MIN_READ_GAP = 60;          // seconds between real reads of the box
const BACKOFF = [600, 1200, 1800]; // pause after 1, 2, 3+ errors in a row
const RESYNC_GAP = 90;             // a sync time this much later = the line re-synced
const KEEP_DAYS = 30;
const MAX_SAMPLES = 3000;

// ---------------------------------------------------------------- settings

function kcGet(k, dflt) {
  try { return Keychain.contains(k) ? Keychain.get(k) : dflt; } catch (e) { return dflt; }
}
function settings() {
  return { host: kcGet(KC.host, DEFAULTS.host), user: kcGet(KC.user, DEFAULTS.user), pass: kcGet(KC.pass, null) };
}

async function askSettings(first) {
  const s = settings();
  const a = new Alert();
  a.title = first ? "Connect to your Huawei box" : "Settings";
  a.message = "The password is stored in your iPhone Keychain and only ever sent to the box.";
  a.addTextField("Router address", s.host);
  a.addTextField("Username", s.user);
  a.addSecureTextField(s.pass ? "Password (leave blank to keep)" : "Password", "");
  a.addAction("Save");
  if (!first) a.addDestructiveAction("Clear history");
  a.addCancelAction("Cancel");
  const i = await a.presentAlert();
  if (i === -1) return false;
  if (!first && i === 1) {
    const st = loadStore();
    st.samples = []; st.events = []; st.meta.last_reset_ts = null;
    saveStore(st);
    return true;
  }
  const host = a.textFieldValue(0).trim() || DEFAULTS.host;
  const user = a.textFieldValue(1).trim() || DEFAULTS.user;
  const pass = a.textFieldValue(2);
  Keychain.set(KC.host, host);
  Keychain.set(KC.user, user);
  if (pass) Keychain.set(KC.pass, pass);
  const st = loadStore();
  st.meta.fails = 0; st.meta.next_try = 0; st.meta.bad_login = false;
  saveStore(st);
  return !!(pass || s.pass);
}

// ---------------------------------------------------------------- storage

const FM = FileManager.local();
const STORE = FM.joinPath(FM.documentsDirectory(), "huawei-line-monitor-data.json");

function loadStore() {
  try {
    if (FM.fileExists(STORE)) {
      const s = JSON.parse(FM.readString(STORE));
      s.meta = s.meta || {};
      s.samples = s.samples || [];
      s.events = s.events || [];
      return s;
    }
  } catch (e) { /* start fresh */ }
  return { samples: [], events: [], meta: {} };
}

function saveStore(st) {
  const cutoff = Date.now() / 1000 - KEEP_DAYS * 86400;
  st.samples = st.samples.filter((x) => x.ts >= cutoff).slice(-MAX_SAMPLES);
  st.events = st.events.filter((x) => x.ts >= cutoff - 86400);
  FM.writeString(STORE, JSON.stringify(st));
}

function addEvent(st, ts, kind, source, text) {
  ts = Math.round(ts);
  if (st.events.some((e) => e.kind === kind && Math.abs(e.ts - ts) <= 20)) return;
  st.events.push({ ts, kind, source, text });
}

// ---------------------------------------------------------------- Huawei web client
// Same steps as the box's own login page: token from GetRandCount.asp, base64 password
// to login.cgi, session cookie "Cookie=sid=...", read the DSL page, logout.cgi.

const LANG = "english";
const DSL_PAGE = "/html/ssmp/deviceinfo/dslinfo.asp";
const INFO_PAGE = "/html/ssmp/deviceinfo/deviceinfo.asp";

class BoxError extends Error {
  constructor(code, msg) { super(msg || code); this.code = code; }
}

function b64(str) {
  const bytes = unescape(encodeURIComponent(str));
  const A = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let out = "";
  for (let i = 0; i < bytes.length; i += 3) {
    const a = bytes.charCodeAt(i);
    const b = i + 1 < bytes.length ? bytes.charCodeAt(i + 1) : 0;
    const c = i + 2 < bytes.length ? bytes.charCodeAt(i + 2) : 0;
    const v = (a << 16) | (b << 8) | c;
    out += A[(v >> 18) & 63] + A[(v >> 12) & 63] +
      (i + 1 < bytes.length ? A[(v >> 6) & 63] : "=") + (i + 2 < bytes.length ? A[v & 63] : "=");
  }
  return out;
}

const form = (o) => Object.entries(o).map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join("&");

class Box {
  constructor(host, user, pass) {
    this.base = /^https?:\/\//.test(host) ? host.replace(/\/$/, "") : `https://${host}`; // http://... for tests
    this.host = host; this.user = user; this.pass = pass;
    this.cookie = `Cookie=body:Language:${LANG}:id=-1`;
    this.pageToken = null;
  }

  async http(path, method = "GET", body = null) {
    const r = new Request(this.base + path);
    r.method = method;
    r.timeoutInterval = 15;
    r.allowInsecureRequest = true; // the box uses a self-signed certificate
    r.headers = { Cookie: this.cookie };
    if (body !== null) { r.headers["Content-Type"] = "application/x-www-form-urlencoded"; r.body = body; }
    r.onRedirect = () => null; // a redirect means "go to the login page": don't follow it
    let text;
    try {
      text = await r.loadString();
    } catch (e) {
      throw new BoxError("UNREACHABLE", `Can't reach the Huawei box at ${this.host}. Are you on home Wi-Fi?`);
    }
    const res = r.response || {};
    if (res.statusCode >= 400) throw new BoxError("HTTP" + res.statusCode, `The Huawei box returned HTTP ${res.statusCode}.`);
    return { text: String(text || "").replace(/^\uFEFF/, ""), res };
  }

  async login() {
    const t = await this.http("/asp/GetRandCount.asp", "POST", "");
    const token = t.text.trim();
    const { res } = await this.http("/login.cgi", "POST",
      form({ UserName: this.user, PassWord: b64(this.pass), Language: LANG, "x.X_HW_Token": token }));
    let sid = null;
    for (const c of res.cookies || []) if (c.name === "Cookie" && /sid=/.test(c.value)) sid = `Cookie=${c.value}`;
    if (!sid) {
      const h = (res.headers && (res.headers["Set-Cookie"] || res.headers["set-cookie"])) || "";
      const m = /Cookie=([^;,]*sid=[^;,]*)/.exec(h);
      if (m) sid = `Cookie=${m[1]}`;
    }
    if (!sid) {
      let lock = 0;
      try {
        const p = await this.http("/");
        const m = /var\s+LockLeftTime\s*=\s*'(\d+)'/.exec(p.text);
        lock = m ? parseInt(m[1], 10) : 0;
      } catch (e) { /* only for the message */ }
      throw new BoxError(lock ? "LOCKED" : "AUTH", lock ? `The box has locked logins for ${lock} more minute(s).` : null);
    }
    this.cookie = sid;
  }

  async get(path) {
    const p = await this.http(path);
    const m = /<input[^>]*id=["']hwonttoken["'][^>]*value=["']([^"']*)["']/.exec(p.text) ||
      /<input[^>]*name=["']onttoken["'][^>]*value=["']([^"']*)["']/.exec(p.text);
    if (m) this.pageToken = m[1];
    return p.text;
  }

  async logout() {
    try {
      await this.http("/logout.cgi?RequestFile=html/logout.html", "POST", form({ "x.X_HW_Token": this.pageToken || "" }));
    } catch (e) { /* the session times out anyway */ }
  }
}

// ---------------------------------------------------------------- parsing (same rules as the NAS app)

const DSL_FIELDS = ["domain", "Status", "UpstreamCurrRate", "DownstreamCurrRate", "UpstreamMaxRate",
  "DownstreamMaxRate", "UpstreamNoiseMargin", "DownstreamNoiseMargin", "StandardUsed", "ModulationType",
  "UpstreamAttenuation", "DownstreamAttenuation", "UpstreamPower", "DownstreamPower", "ShowtimeStart"];
const TEST_FIELDS = ["domain", "ATUCCRCErrors", "CRCErrors", "ATUCFECErrors", "FECErrors"];
const SNR_FIELDS = ["domain", "UpstreamNoiseMargin", "DownstreamNoiseMargin"];

function unesc(s) {
  return s.replace(/\\x([0-9a-fA-F]{2})|\\u([0-9a-fA-F]{4})|\\(.)/g,
    (_, x, u, c) => (x ? String.fromCharCode(parseInt(x, 16)) : u ? String.fromCharCode(parseInt(u, 16)) : c));
}

function jsObject(page, ctor, fields) {
  const re = new RegExp(`new\\s+${ctor}\\s*\\(((?:\\s*"(?:[^"\\\\]|\\\\.)*"\\s*,?)*)\\)`);
  const m = re.exec(page);
  if (!m) return null;
  const args = [...m[1].matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((a) => unesc(a[1]));
  const o = {};
  fields.forEach((f, i) => { o[f] = args[i]; });
  return o;
}

function n(v) {
  if (v === null || v === undefined || v === "") return null;
  const x = parseFloat(String(v).trim());
  return Number.isFinite(x) ? x : null;
}
const dB = (v) => { const x = n(v); return x === null ? null : Math.round(x) / 10; };
const mbps = (v) => { const x = n(v); return x === null ? null : Math.round(x / 100) / 10; };
const int = (v) => { const x = n(v); return x === null ? null : Math.round(x); };

const isUp = (s) => /^(up|showtime|connected)$/i.test(s.status || "");

function parseDsl(page, now) {
  const d = jsObject(page, "DSLInfo", DSL_FIELDS);
  if (!d) throw new BoxError("NODATA", "The Huawei box didn't send the line data (session not accepted).");
  const snr = jsObject(page, "DSLInfoSNR", SNR_FIELDS) || {};
  const t = jsObject(page, "DSLInfoTEST", TEST_FIELDS) || {};
  const s = { ts: now, status: d.Status || null };
  s.ds_rate = mbps(d.DownstreamCurrRate); s.us_rate = mbps(d.UpstreamCurrRate);
  s.ds_max = mbps(d.DownstreamMaxRate); s.us_max = mbps(d.UpstreamMaxRate);
  s.ds_att = dB(d.DownstreamAttenuation); s.us_att = dB(d.UpstreamAttenuation);
  s.ds_nm = dB(snr.DownstreamNoiseMargin || d.DownstreamNoiseMargin);
  s.us_nm = dB(snr.UpstreamNoiseMargin || d.UpstreamNoiseMargin);
  s.crc_ds = int(t.CRCErrors); s.crc_us = int(t.ATUCCRCErrors);
  s.fec_ds = int(t.FECErrors); s.fec_us = int(t.ATUCFECErrors);
  s.standard = d.StandardUsed || null; s.profile = d.ModulationType || null;
  const up = n(d.ShowtimeStart);
  s.uptime_s = up !== null && up >= 0 && isUp(s) ? Math.round(up) : null;
  s.reset_ts = s.uptime_s !== null ? Math.round(now - s.uptime_s) : null;
  return s;
}

// ---------------------------------------------------------------- one gentle read

async function readBox(cfg, st, manual) {
  const now = Date.now() / 1000;
  const m = st.meta;
  if (m.last_try && now - m.last_try < MIN_READ_GAP) return "skipped";
  if (m.fails && m.next_try && now < m.next_try) return "backoff";
  if (m.bad_login) return "badlogin"; // wrong password: wait for Settings, never risk the 3-strike lockout
  m.last_try = now;
  const box = new Box(cfg.host, cfg.user, cfg.pass);
  let loggedIn = false;
  try {
    await box.login();
    loggedIn = true;
    if (!m.model) {
      const info = jsObject(await box.get(INFO_PAGE), "stDeviceInfo",
        ["domain", "SerialNumber", "HardwareVersion", "SoftwareVersion", "ModelName"]);
      if (info) { m.model = info.ModelName || null; m.firmware = info.SoftwareVersion || null; }
    }
    const s = parseDsl(await box.get(DSL_PAGE), Date.now() / 1000);
    record(st, s);
    m.fails = 0; m.next_try = 0; m.error = null; m.last_ok = s.ts;
    return "ok";
  } catch (e) {
    m.fails = (m.fails || 0) + 1;
    m.next_try = now + BACKOFF[Math.min(m.fails, BACKOFF.length) - 1];
    if (e.code === "AUTH") m.bad_login = true;
    m.error = friendly(e, cfg);
    return "error";
  } finally {
    if (loggedIn) await box.logout(); // never leave a session open on the box
  }
}

function record(st, s) {
  const m = st.meta;
  if (s.reset_ts) {
    if (m.last_reset_ts && s.reset_ts - m.last_reset_ts > RESYNC_GAP) {
      addEvent(st, s.reset_ts, "resync", "poll", "Line re-synced (seen by the app)");
    }
    m.last_reset_ts = s.reset_ts;
  }
  if (!isUp(s) && m.was_up !== false) addEvent(st, s.ts, "down", "poll", `Line status: ${s.status}`);
  m.was_up = isUp(s);
  st.samples.push(s);
}

function friendly(e, cfg) {
  const c = e.code || "";
  if (c === "UNREACHABLE" || c === "NODATA" || c === "LOCKED") return e.message;
  if (c === "AUTH") return "Login to the Huawei box failed. Check the username and password in Settings.";
  if (c.startsWith("HTTP5")) return "The Huawei box's web interface returned an error.";
  return `Huawei box error: ${e.message || c}`;
}

// ---------------------------------------------------------------- data for the dashboard

function view(st, cfg) {
  const now = Date.now() / 1000;
  const downs = st.events.filter((e) => e.kind === "down").sort((a, b) => a.ts - b.ts);
  const resyncs = st.events.filter((e) => e.kind === "resync").sort((a, b) => a.ts - b.ts);
  const used = new Set();
  const drops = [];
  for (const d of downs) {
    const r = resyncs.find((x) => !used.has(x) && x.ts > d.ts && x.ts <= d.ts + 600);
    if (r) used.add(r);
    drops.push({ down_ts: d.ts, up_ts: r ? r.ts : null, duration_s: r ? r.ts - d.ts : null, source: d.source, text: d.text });
  }
  for (const r of resyncs) if (!used.has(r)) drops.push({ down_ts: null, up_ts: r.ts, duration_s: null, source: r.source, text: r.text });
  drops.sort((a, b) => (b.down_ts || b.up_ts) - (a.down_ts || a.up_ts));
  const t = (o) => o.down_ts || o.up_ts;
  const m = st.meta;
  let error = m.error || null;
  if (error && m.fails && m.next_try > now) error += ` Trying again after ${new Date(m.next_try * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.`;
  return {
    now,
    tz: null,
    poll_seconds: null,
    router: {
      host: cfg.host, info: { model_name: m.model || "Huawei", software_version: m.firmware || null },
      ok: m.error ? false : (m.last_ok ? true : null), error, retry_in: null,
      last_ok_ts: m.last_ok || null, last_try_ts: m.last_try || null, last_log_ts: null, log_error: null,
    },
    current: st.samples.length ? st.samples[st.samples.length - 1] : null,
    history: thin(st.samples, 600),
    drops: drops.filter((o) => t(o) >= now - 30 * 86400),
    counts: {
      h24: drops.filter((o) => t(o) >= now - 86400).length,
      d7: drops.filter((o) => t(o) >= now - 7 * 86400).length,
      d30: drops.filter((o) => t(o) >= now - 30 * 86400).length,
    },
    range: "30d",
  };
}

function thin(arr, max) {
  if (arr.length <= max) return arr;
  const step = arr.length / max;
  const out = [];
  for (let i = 0; i < max; i++) out.push(arr[Math.floor(i * step)]);
  out.push(arr[arr.length - 1]);
  return out;
}

// ---------------------------------------------------------------- dashboard (WebView)

const CSS = /*__CSS__*/"";
const APPJS = /*__APPJS__*/"";
const BODY = /*__BODY__*/"";

function page(data) {
  const safe = (o) => JSON.stringify(o).replace(/</g, "\\u003c");
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<style>${CSS}</style></head><body>${BODY}
<script>window.LM_EMBED = true; window.LM_DATA = ${safe(data)};</script>
<script>${APPJS}</script></body></html>`;
}

async function runApp() {
  let cfg = settings();
  if (!cfg.pass) {
    if (!(await askSettings(true))) return;
    cfg = settings();
  }
  const st = loadStore();
  const wv = new WebView();
  await wv.loadHTML(page(view(st, cfg)));
  let open = true;
  const closed = wv.present(true).then(() => { open = false; });
  const push = async () => {
    try { await wv.evaluateJavaScript(`window.LM_render(${JSON.stringify(view(st, cfg))})`, false); } catch (e) { /* closed */ }
  };
  // Read the box once on open (respects the 1-minute gap and any backoff)
  await readBox(cfg, st, false);
  saveStore(st);
  await push();

  while (open) {
    const action = await Promise.race([wv.evaluateJavaScript("LM_wait(completion)", true), closed]);
    if (!open || !action) break;
    if (action === "refresh") {
      await readBox(cfg, st, true);
      saveStore(st);
      await push();
    } else if (action === "settings") {
      if (await askSettings(false)) {
        cfg = settings();
        Object.assign(st, loadStore());
        st.meta.last_try = 0;
        await readBox(cfg, st, true);
        saveStore(st);
      }
      await push();
    }
  }
}

// ---------------------------------------------------------------- home-screen widget

function fmtDur(s) {
  if (s === null || s === undefined) return "–";
  s = Math.max(0, Math.round(s));
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), mm = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${mm}m` : `${mm}m`;
}

async function runWidget() {
  const cfg = settings();
  const st = loadStore();
  if (cfg.pass) {
    await readBox(cfg, st, false);
    saveStore(st);
  }
  const v = view(st, cfg);
  const c = v.current;
  const fam = config.widgetFamily || "medium";
  const w = new ListWidget();
  w.refreshAfterDate = new Date(Date.now() + 15 * 60 * 1000);
  const accent = new Color("#38bdf8"), muted = new Color("#8a94a6"), bad = new Color("#f87171"), good = new Color("#34d399");

  if (fam.startsWith("accessory")) {
    const t = w.addText(c ? `↓${c.ds_rate ?? "–"} · ${c.ds_att ?? "–"} dB` : "Line –");
    t.font = Font.boldSystemFont(14);
    const t2 = w.addText(`Drops 24h: ${v.counts.h24}`);
    t2.font = Font.systemFont(12);
    Script.setWidget(w);
    return;
  }

  const g = new LinearGradient();
  g.colors = [new Color("#111827"), new Color("#0b0f17")];
  g.locations = [0, 1];
  w.backgroundGradient = g;
  w.setPadding(14, 16, 14, 16);

  const head = w.addStack();
  head.centerAlignContent();
  const dot = head.addText("●");
  const up = c && isUp(c) && v.router.ok !== false;
  dot.textColor = !c ? muted : up ? good : bad;
  dot.font = Font.systemFont(10);
  head.addSpacer(5);
  const title = head.addText(!cfg.pass ? "Tap to set up" : v.router.ok === false ? "Can't read box" : up ? "Line up" : c ? "Line down" : "No reading yet");
  title.font = Font.semiboldSystemFont(12);
  title.textColor = Color.white();
  head.addSpacer();
  if (v.router.last_ok_ts) {
    const when = head.addDate(new Date(v.router.last_ok_ts * 1000));
    when.applyTimeStyle();
    when.font = Font.systemFont(11);
    when.textColor = muted;
  }
  w.addSpacer(6);

  const big = w.addStack();
  big.bottomAlignContent();
  const ds = big.addText(c && c.ds_rate !== null ? c.ds_rate.toFixed(1) : "–");
  ds.font = Font.boldRoundedSystemFont(fam === "small" ? 30 : 34);
  ds.textColor = Color.white();
  big.addSpacer(4);
  const unit = big.addText("Mbps ↓");
  unit.font = Font.mediumSystemFont(12);
  unit.textColor = accent;
  w.addSpacer(6);

  const row = (label, value, color) => {
    const s = w.addStack();
    const l = s.addText(label);
    l.font = Font.systemFont(12);
    l.textColor = muted;
    s.addSpacer();
    const r = s.addText(value);
    r.font = Font.semiboldSystemFont(12);
    r.textColor = color || Color.white();
  };
  row("Attenuation", c && c.ds_att !== null ? `${c.ds_att.toFixed(1)} dB` : "–");
  row("Drops 24h", String(v.counts.h24), v.counts.h24 ? bad : good);
  if (fam !== "small") {
    row("Up for", c && up ? fmtDur(v.now - c.reset_ts) : "–");
    row("Upload · margin", c ? `${c.us_rate ?? "–"} Mbps · ${c.ds_nm ?? "–"} dB` : "–");
  }
  Script.setWidget(w);
}

// ---------------------------------------------------------------- start

if (config.runsInWidget) {
  await runWidget();
} else {
  await runApp();
}
Script.complete();
