#!/usr/bin/env python3
"""Asanagi Control — local web UI for the running gateway.

Started by `asanagi serve --webui` (or `asanagi webui`). It binds to loopback
only, uses the Python standard library, and never touches the official
OpenCode service, Lattice, or an unrelated gateway process.

The panel can:
* show gateway / WARP / Tor / model / DB status,
* switch the gateway egress method live (auto, Tor-only, direct, custom),
* toggle the portable recovery features adapted from Switchback and
  OpenCode Infinite,
* rotate the current egress, clear client lockout rows, and resume chats
  whose newest message is a terminal free-limit error.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import quota_guard  # noqa: E402


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">
<title>Asanagi Control</title>
<style>
:root {
  --bg: #07090c;
  --panel: #0e1319;
  --panel-2: #111821;
  --line: #1f2a36;
  --text: #e8eef5;
  --muted: #8593a3;
  --dim: #5d6b7a;
  --cyan: #59e1ff;
  --green: #62e6a7;
  --amber: #ffc766;
  --red: #ff6b7a;
  --violet: #b69cff;
  --radius: 16px;
  --shadow: 0 18px 60px rgba(0,0,0,.45);
}
* { box-sizing: border-box; }
html, body { margin: 0; min-height: 100%; }
body {
  background:
    radial-gradient(1000px 520px at 10% -10%, rgba(89,225,255,.10), transparent 60%),
    radial-gradient(900px 500px at 95% 0%, rgba(182,156,255,.08), transparent 55%),
    var(--bg);
  color: var(--text);
  font: 14px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  padding: 28px clamp(14px, 3vw, 40px) 48px;
}
a { color: var(--cyan); text-decoration: none; }
a:hover { text-decoration: underline; }
.wrap { max-width: 1180px; margin: 0 auto; }
header { display: flex; align-items: center; justify-content: space-between; gap: 18px; flex-wrap: wrap; margin-bottom: 22px; }
.brand { display: flex; align-items: center; gap: 14px; }
.mark {
  width: 44px; height: 44px; border-radius: 13px; display: grid; place-items: center;
  background: linear-gradient(145deg, #0c2b35, #101822 65%);
  border: 1px solid #1c3d49; color: var(--cyan); font-size: 22px;
  box-shadow: inset 0 0 24px rgba(89,225,255,.12);
}
h1 { font-size: 19px; letter-spacing: .14em; margin: 0; font-weight: 700; }
.sub { color: var(--muted); font-size: 12px; margin-top: 3px; }
.pill {
  display: inline-flex; align-items: center; gap: 8px; padding: 7px 12px;
  border: 1px solid var(--line); border-radius: 999px; background: rgba(14,19,25,.8);
  color: var(--muted); font-size: 12px; white-space: nowrap;
}
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--dim); box-shadow: 0 0 0 3px rgba(93,107,122,.12); }
.dot.ok { background: var(--green); box-shadow: 0 0 0 3px rgba(98,230,167,.14), 0 0 14px rgba(98,230,167,.55); }
.dot.bad { background: var(--red); box-shadow: 0 0 0 3px rgba(255,107,122,.14); }
.dot.warn { background: var(--amber); box-shadow: 0 0 0 3px rgba(255,199,102,.14); }
.grid { display: grid; gap: 16px; }
.cols { grid-template-columns: 1.35fr .9fr; }
@media (max-width: 900px) { .cols { grid-template-columns: 1fr; } }
.card {
  background: linear-gradient(180deg, rgba(17,24,33,.92), rgba(14,19,25,.92));
  border: 1px solid var(--line); border-radius: var(--radius); padding: 18px;
  box-shadow: var(--shadow);
}
.card h2 { font-size: 12px; text-transform: uppercase; letter-spacing: .13em; color: var(--muted); margin: 0 0 14px; font-weight: 650; }
.hero { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.hero .big { font-size: 28px; font-weight: 750; letter-spacing: -.02em; margin: 0; }
.hero .small { color: var(--muted); font-size: 12px; margin-top: 4px; }
.hero .now { color: var(--cyan); }
.stats { display: grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap: 10px; margin-top: 18px; }
@media (max-width: 620px) { .stats { grid-template-columns: repeat(2, minmax(0,1fr)); } }
.stat { border: 1px solid var(--line); background: var(--panel-2); border-radius: 12px; padding: 11px 12px; min-width: 0; }
.stat .k { color: var(--dim); font-size: 10px; letter-spacing: .12em; text-transform: uppercase; }
.stat .v { font-weight: 650; font-size: 13px; margin-top: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.methods { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 10px; }
@media (max-width: 620px) { .methods { grid-template-columns: 1fr; } }
.method {
  text-align: left; cursor: pointer; border: 1px solid var(--line); background: var(--panel-2);
  border-radius: 13px; padding: 13px; color: var(--text); transition: .18s ease;
  position: relative; overflow: hidden;
}
.method:hover { border-color: #2d4557; transform: translateY(-1px); }
.method.active { border-color: rgba(89,225,255,.55); background: linear-gradient(160deg, rgba(89,225,255,.12), rgba(14,19,25,.9)); }
.method.active::after { content: ""; position: absolute; inset: auto 0 0 0; height: 2px; background: var(--cyan); }
.method .t { font-weight: 650; display: flex; align-items: center; gap: 8px; }
.method .d { color: var(--muted); font-size: 11.5px; margin-top: 5px; }
.tag { font-size: 9px; letter-spacing: .1em; text-transform: uppercase; padding: 2px 6px; border-radius: 999px; border: 1px solid var(--line); color: var(--dim); }
.method.active .tag { color: var(--cyan); border-color: rgba(89,225,255,.35); }
.toggle-row { display: flex; align-items: center; justify-content: space-between; gap: 16px; padding: 11px 0; border-bottom: 1px solid rgba(31,42,54,.65); }
.toggle-row:last-child { border-bottom: 0; }
.toggle-copy .t { font-weight: 600; font-size: 13px; }
.toggle-copy .d { color: var(--muted); font-size: 11.5px; margin-top: 2px; }
.switch { position: relative; width: 42px; height: 24px; flex: 0 0 auto; }
.switch input { opacity: 0; width: 0; height: 0; }
.slider { position: absolute; inset: 0; cursor: pointer; background: #1b2733; border: 1px solid #26394a; border-radius: 999px; transition: .18s; }
.slider::before { content: ""; position: absolute; width: 16px; height: 16px; left: 3px; top: 3px; border-radius: 50%; background: #7c8b9c; transition: .18s; }
.switch input:checked + .slider { background: rgba(89,225,255,.16); border-color: rgba(89,225,255,.45); }
.switch input:checked + .slider::before { transform: translateX(18px); background: var(--cyan); box-shadow: 0 0 10px rgba(89,225,255,.5); }
select {
  background: var(--panel-2); color: var(--text); border: 1px solid var(--line); border-radius: 10px;
  padding: 8px 10px; font: inherit; width: 100%; margin-top: 8px;
}
.actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
button {
  border: 1px solid var(--line); background: #121b24; color: var(--text); border-radius: 10px;
  padding: 9px 13px; font: inherit; font-weight: 600; cursor: pointer; transition: .16s;
}
button:hover { border-color: #335064; background: #16232e; }
button.primary { background: linear-gradient(160deg, #0f4652, #102833); border-color: rgba(89,225,255,.4); color: #d8faff; }
button.primary:hover { border-color: var(--cyan); }
button:disabled { opacity: .45; cursor: not-allowed; }
.activity { list-style: none; margin: 0; padding: 0; max-height: 260px; overflow: auto; }
.activity li { padding: 8px 0; border-bottom: 1px solid rgba(31,42,54,.55); color: var(--muted); font-size: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-word; }
.activity li:last-child { border-bottom: 0; }
.activity .time { color: var(--dim); margin-right: 7px; }
.note { color: var(--dim); font-size: 11.5px; margin-top: 12px; }
.bar { height: 6px; border-radius: 999px; background: #17222d; overflow: hidden; margin-top: 10px; }
.bar > span { display: block; height: 100%; width: 0%; background: linear-gradient(90deg, var(--cyan), var(--green)); transition: width .3s; }
.toast {
  position: fixed; right: 20px; bottom: 20px; max-width: min(420px, calc(100vw - 40px));
  background: #111b24; border: 1px solid #2a3f50; border-left: 3px solid var(--cyan);
  color: var(--text); padding: 12px 14px; border-radius: 10px; box-shadow: var(--shadow);
  opacity: 0; transform: translateY(10px); pointer-events: none; transition: .2s; z-index: 9;
}
.toast.show { opacity: 1; transform: translateY(0); }
.toast.err { border-left-color: var(--red); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.right { text-align: right; }
.footer { color: var(--dim); font-size: 11.5px; margin-top: 18px; text-align: center; }
.kv { display: flex; justify-content: space-between; gap: 10px; padding: 6px 0; border-bottom: 1px solid rgba(31,42,54,.5); font-size: 12px; }
.kv:last-child { border-bottom: 0; }
.kv span:first-child { color: var(--muted); }
.kv span:last-child { text-align: right; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="brand">
      <div class="mark">✦</div>
      <div>
        <h1>ASANAGI CONTROL</h1>
        <div class="sub">Local gateway &amp; quota recovery panel</div>
      </div>
    </div>
    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
      <span class="pill"><span id="gw-dot" class="dot"></span><span id="gw-label">checking gateway…</span></span>
      <span class="pill mono" id="clock">—</span>
    </div>
  </header>

  <div class="grid cols">
    <section class="card">
      <div class="hero">
        <div>
          <h2 style="margin-bottom:8px">Current route</h2>
          <p class="big"><span id="method-name" class="now">—</span></p>
          <div class="small" id="method-desc">Reading gateway state…</div>
        </div>
        <div class="right small">
          <div id="switch-note">—</div>
          <div class="mono" id="gw-url">127.0.0.1:8123</div>
        </div>
      </div>
      <div class="stats">
        <div class="stat"><div class="k">WARP</div><div class="v" id="stat-warp">—</div></div>
        <div class="stat"><div class="k">Tor</div><div class="v" id="stat-tor">—</div></div>
        <div class="stat"><div class="k">Models</div><div class="v" id="stat-models">—</div></div>
        <div class="stat"><div class="k">Recovery</div><div class="v" id="stat-engine">—</div></div>
      </div>
      <div class="bar"><span id="health-bar"></span></div>
      <div class="note" id="health-note">—</div>

      <h2 style="margin-top:22px">Bypass route</h2>
      <div class="methods" id="methods">
        <button class="method" data-method="auto"><div class="t">Auto <span class="tag">recommended</span></div><div class="d">WARP IPv6 pool, then Tor / custom fallback.</div></button>
        <button class="method" data-method="tor"><div class="t">Tor only <span class="tag">SOCKS5</span></div><div class="d">Force every request through the local Tor circuit.</div></button>
        <button class="method" data-method="direct"><div class="t">Direct only <span class="tag">no proxy</span></div><div class="d">No WARP and no proxy; the phone/network address is used.</div></button>
        <button class="method" data-method="custom"><div class="t">Custom proxy <span class="tag">proxies[]</span></div><div class="d">Only user-provided HTTP/SOCKS entries from config.json.</div></button>
      </div>
      <div class="note">Switching a route restarts the gateway engine only. The OpenCode server, official service, and old chats stay alive.</div>
    </section>

    <section class="card">
      <h2>Recovery engine</h2>
      <div class="toggle-copy">
        <div class="t">Mode</div>
        <div class="d">Switchback rotates once and resumes. Infinite probes a fresh exit until it really answers.</div>
      </div>
      <select id="engine">
        <option value="switchback">Switchback · balanced</option>
        <option value="infinite">OpenCode Infinite · rotate until clean</option>
        <option value="off">Off · observe only</option>
      </select>
      <div style="margin-top:10px">
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Auto-rotate on wall</div><div class="d">Detect free-tier exhaustion in the gateway log and rotate egress.</div></div><label class="switch"><input type="checkbox" data-feature="auto_rotate"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Auto-resume chats</div><div class="d">Send “continue” to chats whose newest message is a terminal quota error.</div></div><label class="switch"><input type="checkbox" data-feature="auto_resume"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Auto-approve resumed tools</div><div class="d">Adds <span class="mono">--auto</span> when resuming. Off is safer.</div></div><label class="switch"><input type="checkbox" data-feature="auto_resume_auto_approve"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Session re-mint</div><div class="d">Strip pinned session headers so the gateway mints a fresh quota bucket.</div></div><label class="switch"><input type="checkbox" data-feature="session_strip"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">WARP pool</div><div class="d">Use the IPv6 WARP pool in Auto mode. Restarts the gateway.</div></div><label class="switch"><input type="checkbox" data-feature="warp_pool"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Tor fallback</div><div class="d">Keep Tor ready and allow Auto to fall back to it. Restarts the gateway.</div></div><label class="switch"><input type="checkbox" data-feature="tor_fallback"><span class="slider"></span></label></div>
      </div>
      <div class="actions">
        <button class="primary" id="rotate">New exit now</button>
        <button id="resume">Resume stuck</button>
        <button id="clear">Clear lockout</button>
      </div>
      <div class="note" id="guard-note">—</div>
    </section>
  </div>

  <div class="grid cols" style="margin-top:16px">
    <section class="card">
      <h2>System</h2>
      <div id="system"></div>
    </section>
    <section class="card">
      <h2>Activity</h2>
      <ul class="activity" id="activity"><li>Waiting for the first status…</li></ul>
      <div class="note">Log: <span class="mono">~/.opencode-proxy/quota-guard.log</span></div>
    </section>
  </div>

  <div class="footer">
    Local-only control panel. “Unlimited” means rotating free-tier egress and re-minting sessions — upstream quotas can still be exhausted.
    <span id="admin-link"></span>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
const $ = (s) => document.querySelector(s);
const METHOD_DESC = {
  auto: "WARP IPv6 pool with Tor / custom fallback.",
  tor: "Forced Tor SOCKS5 egress on 127.0.0.1:9050.",
  direct: "Direct egress — no WARP, no proxy.",
  custom: "Custom proxies from config.json only."
};
const METHOD_NAME = { auto: "Auto", tor: "Tor only", direct: "Direct only", custom: "Custom proxy" };
let busy = false;
let toastTimer = null;

function toast(msg, err) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.toggle("err", !!err);
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 4200);
}

async function api(path, body) {
  const res = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body)
  });
  let data = {};
  try { data = await res.json(); } catch (e) {}
  if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}

function setText(id, value) { const el = document.getElementById(id); if (el) el.textContent = value; }
function fmtTime(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function fmtBytes(n) {
  if (!n) return "—";
  if (n > 1e9) return (n / 1e9).toFixed(1) + " GB";
  if (n > 1e6) return (n / 1e6).toFixed(0) + " MB";
  return (n / 1e3).toFixed(0) + " KB";
}

function render(s) {
  const gw = s.gateway;
  const ready = !!(gw && gw.ready && gw.status === "ok");
  $("#gw-dot").className = "dot " + (ready ? "ok" : (gw ? "warn" : "bad"));
  setText("gw-label", ready ? "gateway ready" : (gw ? "gateway degraded" : "gateway offline"));
  $("#clock").textContent = new Date().toLocaleTimeString();
  setText("method-name", METHOD_NAME[s.method] || s.method || "—");
  setText("method-desc", METHOD_DESC[s.method] || "Unknown route");
  document.querySelectorAll(".method").forEach((el) => el.classList.toggle("active", el.dataset.method === s.method));
  $("#switch-note").textContent = s.switching ? "switching route…" : (s.last_action || "live");
  const warp = gw && gw.warp ? gw.warp : null;
  setText("stat-warp", warp ? (warp.status + " · " + (warp.active ?? 0) + "/" + (warp.size ?? 0)) : "offline");
  setText("stat-tor", s.tor && s.tor.running ? ("running" + (s.tor.exit ? " · " + s.tor.exit : "")) : "stopped");
  setText("stat-models", gw && gw.models ? (gw.models.exposed + " exposed") : "—");
  setText("stat-engine", (s.engine || "off") + (s.rotations_15m ? " · " + s.rotations_15m + "/3" : ""));
  const pct = ready ? 100 : (gw ? 55 : 8);
  $("#health-bar").style.width = pct + "%";
  setText("health-note", ready ? "Gateway health checks are passing." : (gw ? "Gateway responds but is not ready." : "Gateway is not reachable on 127.0.0.1:8123."));

  const f = s.features || {};
  document.querySelectorAll("[data-feature]").forEach((el) => {
    el.checked = !!f[el.dataset.feature];
  });
  const engine = $("#engine");
  if (engine.value !== (f.recovery_engine || "switchback")) engine.value = f.recovery_engine || "switchback";
  setText("guard-note", s.cooldown > 0 ? ("Cooling down for " + s.cooldown + "s after repeated walls.") : (s.last_error || "Recovery is armed."));

  const system = [
    ["Gateway", ready ? "ready" : "offline"],
    ["Method", s.method + (s.desired !== s.method ? " → " + s.desired : "")],
    ["Proxies", gw && gw.proxies ? (gw.proxies.healthy + "/" + gw.proxies.total + " healthy") : "—"],
    ["Tor exit", s.tor && s.tor.exit ? s.tor.exit : "—"],
    ["Last wall", s.last_wall ? fmtTime(s.last_wall) : "none"],
    ["DB", s.db ? (fmtBytes(s.db.size) + " · " + (s.db.stuck || 0) + " stuck") : "—"],
    ["Panel port", s.port || "—"]
  ];
  const box = $("#system");
  box.textContent = "";
  system.forEach(([k, v]) => {
    const row = document.createElement("div");
    row.className = "kv";
    const a = document.createElement("span"); a.textContent = k;
    const b = document.createElement("span"); b.textContent = v;
    row.append(a, b); box.append(row);
  });

  const list = $("#activity");
  list.textContent = "";
  const items = (s.activity || []).slice().reverse();
  if (!items.length) {
    const li = document.createElement("li"); li.textContent = "No recovery activity yet."; list.append(li);
  } else {
    items.forEach((line) => {
      const li = document.createElement("li");
      const m = String(line).match(/^\[([^\]]+)\]\s*(.*)$/);
      if (m) {
        const t = document.createElement("span"); t.className = "time"; t.textContent = m[1].split(" ")[1] || m[1];
        li.append(t, document.createTextNode(m[2]));
      } else li.textContent = line;
      list.append(li);
    });
  }
}

async function refresh() {
  try {
    const s = await api("/api/status");
    render(s);
  } catch (e) {
    $("#gw-dot").className = "dot bad";
    setText("gw-label", "control panel offline");
  }
}

async function act(fn, okMsg) {
  if (busy) return;
  busy = true;
  document.querySelectorAll("button").forEach((b) => b.disabled = true);
  try {
    const r = await fn();
    toast(r.message || okMsg || "Done");
  } catch (e) {
    toast(e.message || "Action failed", true);
  } finally {
    busy = false;
    document.querySelectorAll("button").forEach((b) => b.disabled = false);
    refresh();
  }
}

document.querySelectorAll(".method").forEach((el) => {
  el.addEventListener("click", () => act(() => api("/api/method", { method: el.dataset.method }), "Route switch requested"));
});
document.querySelectorAll("[data-feature]").forEach((el) => {
  el.addEventListener("change", () => act(() => api("/api/features", { key: el.dataset.feature, value: el.checked }), "Feature updated"));
});
$("#engine").addEventListener("change", () => act(() => api("/api/features", { key: "recovery_engine", value: $("#engine").value }), "Recovery mode updated"));
$("#rotate").addEventListener("click", () => act(() => api("/api/rotate", {}), "New exit requested"));
$("#resume").addEventListener("click", () => act(() => api("/api/resume", {}), "Resume requested"));
$("#clear").addEventListener("click", () => act(() => api("/api/clear-lockout", {}), "Lockout rows cleared"));

(async () => {
  try {
    const meta = await api("/api/meta");
    if (meta.engine_admin) {
      const a = document.createElement("a");
      a.href = meta.engine_admin; a.target = "_blank"; a.rel = "noreferrer";
      a.textContent = " Engine admin ↗";
      $("#admin-link").append(a);
    }
  } catch (e) {}
  refresh();
  setInterval(refresh, 3000);
})();
</script>
</body>
</html>
"""


class Panel:
    def __init__(self, guard: quota_guard.Guard, port: int, engine_admin: str = "") -> None:
        self.guard = guard
        self.port = port
        self.engine_admin = engine_admin
        self.lock = threading.Lock()
        self.switching = False
        self.last_action = ""

    def _background(self, label: str, fn) -> None:
        def run() -> None:
            try:
                fn()
            except Exception as exc:  # keep the panel alive
                self.guard.log(f"{label}: {type(exc).__name__}: {exc}")
            finally:
                with self.lock:
                    self.switching = False
        with self.lock:
            self.switching = True
            self.last_action = label
        threading.Thread(target=run, daemon=True).start()

    def switch_method(self, method: str) -> None:
        def run() -> None:
            ok = self.guard.switch_method(method)
            self.guard.log(f"panel: method={method} {'ready' if ok else 'failed'}")
        self._background(f"switching to {method}", run)

    def apply_features(self, raw: dict[str, Any]) -> dict[str, Any]:
        path = self.guard.features_path
        current = quota_guard.read_json(path, {})
        if not isinstance(current, dict):
            current = {}
        for key, value in raw.items():
            if key in quota_guard.BOOL_KEYS:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be true or false")
            elif key == "recovery_engine":
                if str(value).strip().lower() not in quota_guard.ENGINES:
                    raise ValueError("recovery_engine must be switchback, infinite, or off")
            else:
                raise ValueError(f"unknown feature: {key}")
        before = quota_guard.normalize_features(current)
        merged = dict(current)
        merged.update(raw)
        saved = quota_guard.save_features(path, merged)
        restart = any(before.get(k) != saved.get(k) for k in ("warp_pool", "tor_fallback"))
        if restart:
            self._background("applying network features", lambda: self.guard.restart_gateway(force=True))
        return saved

    def status(self) -> dict[str, Any]:
        data = self.guard.status_snapshot()
        with self.lock:
            data["switching"] = self.switching
            data["last_action"] = self.last_action
        data["port"] = self.port
        return data


class Handler(BaseHTTPRequestHandler):
    server_version = "AsanagiControl/1.0"

    @property
    def panel(self) -> Panel:
        return self.server.panel  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]").lower()
        if host not in ("127.0.0.1", "localhost", "::1"):
            return False
        origin = self.headers.get("Origin")
        if origin:
            allowed = {
                f"http://127.0.0.1:{self.panel.port}",
                f"http://localhost:{self.panel.port}",
                f"http://[::1]:{self.panel.port}",
            }
            if origin not in allowed:
                return False
        return True

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: Any) -> None:
        self._send(code, json.dumps(data).encode("utf-8"), "application/json; charset=utf-8")

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > 65536:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8", "replace"))
            return data if isinstance(data, dict) else {}
        except (ValueError, OSError):
            return {}

    def do_GET(self) -> None:
        if not self._allowed():
            self._json(403, {"error": "loopback access only"})
            return
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/healthz":
            self._json(200, {"ok": True, "pid": os.getpid()})
            return
        if path == "/api/status":
            self._json(200, self.panel.status())
            return
        if path == "/api/meta":
            self._json(200, {"engine_admin": self.panel.engine_admin, "pid": os.getpid()})
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self._allowed():
            self._json(403, {"error": "loopback access only"})
            return
        path = self.path.split("?", 1)[0]
        body = self._read_json()
        try:
            if path == "/api/method":
                method = str(body.get("method", "")).strip().lower()
                if method not in ("auto", "tor", "direct", "custom"):
                    raise ValueError("unknown method")
                if method == "custom" and not self.panel.guard.custom_available():
                    raise ValueError("custom method needs a custom proxy in config.json")
                self.panel.switch_method(method)
                self._json(202, {"ok": True, "message": f"Switching to {method}…"})
                return
            if path == "/api/features":
                if "features" in body and isinstance(body["features"], dict):
                    patch = body["features"]
                elif "key" in body:
                    patch = {str(body["key"]): body.get("value")}
                else:
                    raise ValueError("missing feature key")
                if not patch:
                    raise ValueError("empty feature patch")
                saved = self.panel.apply_features(patch)
                self._json(200, {"ok": True, "features": saved, "message": "Feature updated"})
                return
            if path == "/api/rotate":
                self.panel._background("rotating egress", self.panel.guard.rotate_now)
                self._json(202, {"ok": True, "message": "New exit requested"})
                return
            if path == "/api/clear-lockout":
                count = self.panel.guard.clear_lockout()
                self._json(200, {"ok": True, "count": count, "message": f"Cleared {count} lockout row(s)"})
                return
            if path == "/api/resume":
                def run() -> None:
                    self.panel.guard.resume_sessions(limit=3, force=True)
                self.panel._background("resuming stuck chats", run)
                self._json(202, {"ok": True, "message": "Resume requested"})
                return
            if path == "/api/restart":
                self.panel._background("restarting gateway", lambda: self.panel.guard.restart_gateway(force=True))
                self._json(202, {"ok": True, "message": "Gateway restart requested"})
                return
            self._json(404, {"error": "not found"})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})


def build_server(panel: Panel, requested: int) -> ThreadingHTTPServer:
    candidates = [requested] + [p for p in range(requested + 1, requested + 20)]
    last: OSError | None = None
    for port in candidates:
        # 8124/8125 belong to the gateway engine (built-in admin UI and API).
        if port in (8124, 8125):
            continue
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            server.daemon_threads = True
            server.panel = panel  # type: ignore[attr-defined]
            panel.port = port
            return server
        except OSError as exc:
            last = exc
    raise SystemExit(f"cannot bind control panel near port {requested}: {last}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Asanagi Control local web UI")
    parser.add_argument("--port", type=int, default=int(os.environ.get("ASANAGI_WEBUI_PORT", "8126")))
    parser.add_argument("--gw", default=os.environ.get("ASANAGI_GW", str(quota_guard.DEFAULT_GW)))
    parser.add_argument("--db", default="")
    parser.add_argument("--bin", dest="binary", default="")
    parser.add_argument("--home", default=os.environ.get("HOME", "/root"))
    parser.add_argument("--env", dest="env_mode", default="termux")
    args = parser.parse_args(argv)

    gw = Path(args.gw)
    db = Path(args.db) if args.db else None
    binary = Path(args.binary) if args.binary else None
    guard = quota_guard.Guard(gw=gw, db=db, binary=binary, home=Path(args.home), env_mode=args.env_mode)
    # Materialize defaults once so the launcher, strip proxy, and gateway see
    # the same feature state.
    if not guard.features_path.exists():
        quota_guard.save_features(guard.features_path, quota_guard.load_features(guard.features_path))

    engine_admin = ""
    try:
        cfg = quota_guard.read_json(gw / "config.json", {})
        webui = cfg.get("webui") if isinstance(cfg, dict) else None
        if isinstance(webui, dict) and webui.get("enabled") and webui.get("listen"):
            engine_admin = "http://" + str(webui["listen"])
    except Exception:
        pass

    panel = Panel(guard, args.port, engine_admin)
    server = build_server(panel, args.port)
    port = panel.port
    (gw / "webui.port").write_text(str(port) + "\n", encoding="utf-8")
    (gw / "webui.pid").write_text(str(os.getpid()) + "\n", encoding="utf-8")

    def monitor() -> None:
        while True:
            try:
                guard.tick()
            except Exception as exc:
                guard.log(f"monitor: {type(exc).__name__}: {exc}")
            time.sleep(5)

    threading.Thread(target=monitor, daemon=True).start()

    def stop(signum: int, frame: Any) -> None:
        guard.log(f"panel: signal {signum}, shutting down")
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    guard.log(f"panel: listening http://127.0.0.1:{port} (gw={gw})")
    print(f"Asanagi Control: http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        try:
            server.server_close()
        except Exception:
            pass
        for name in ("webui.pid", "webui.port"):
            path = gw / name
            try:
                if path.read_text(encoding="utf-8").strip() == str(os.getpid() if name.endswith("pid") else port):
                    path.unlink()
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
