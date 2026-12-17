#!/usr/bin/env python3
"""Asanagi Control — local web UI for the running gateway.

Started by `asanagi serve --webui` (or `asanagi webui`). It binds to loopback
only, uses the Python standard library, and never touches the official
OpenCode service, Lattice, or an unrelated gateway process.

The panel can:
* show gateway / WARP / Tor / model / DB status,
* save the next gateway egress method (auto, Tor-only, direct, custom),
* toggle the portable recovery features adapted from Switchback and
  OpenCode Infinite,
* request a new Tor exit, clear client lockout rows, and resume chats
  whose newest message is a terminal free-limit error.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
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
import diagnostics  # noqa: E402
import re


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
input:disabled + .slider { opacity: .45; cursor: not-allowed; }
.switch:focus-within { outline:2px solid var(--cyan); border-radius:20px }
button:disabled { opacity: .45; cursor: not-allowed; }
.activity { list-style: none; margin: 0; padding: 0; max-height: 260px; overflow: auto; }
.activity li { padding: 8px 0; border-bottom: 1px solid rgba(31,42,54,.55); color: var(--muted); font-size: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; word-break: break-word; }
.activity li:last-child { border-bottom: 0; }
.activity .time { color: var(--dim); margin-right: 7px; }
#activation { width:100%; border-collapse:collapse; font-size:12px; margin-top:8px; }
#activation th, #activation td { text-align:left; padding:8px 4px; border-bottom:1px solid var(--line); }
#activation thead, #activation td:last-child { color:var(--dim); }
#activation [data-state=applied] td:last-child { color:var(--green); }
#activation [data-state=pending] td:last-child, #activation [data-state=overridden] td:last-child { color:var(--amber); }
#network-pending { color:var(--amber); }
#network-pending.ok { color:var(--green); }
@media (max-width:440px) {
  #activation { font-size:11px; }
  #activation th, #activation td { padding:7px 2px; }
}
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

      <h2 style="margin-top:22px" id="activation-label">Gateway activation</h2>
      <div class="note" id="gateway-start">Checking gateway…</div>
      <table aria-labelledby="activation-label" id="activation">
        <thead><tr><th>Setting</th><th>Saved</th><th>Running</th><th>Status</th></tr></thead>
        <tbody></tbody>
      </table>
      <div class="note" role="status" id="network-pending"></div>
      <h2 style="margin-top:22px">Route preference</h2>
      <div class="methods" id="methods">
        <button class="method" data-method="auto"><div class="t">Auto <span class="tag">recommended</span></div><div class="d">Use saved WARP and fallback preferences.</div></button>
        <button class="method" data-method="tor"><div class="t">Tor only <span class="tag">SOCKS5</span></div><div class="d">Force every request through the local Tor circuit.</div></button>
        <button class="method" data-method="direct"><div class="t">Direct only <span class="tag">no proxy</span></div><div class="d">No WARP and no proxy; the phone/network address is used.</div></button>
        <button class="method" data-method="custom"><div class="t">Custom proxy <span class="tag">proxies[]</span></div><div class="d">Only user-provided HTTP/SOCKS entries from config.json.</div></button>
      </div>
      <div class="note">Saving leaves the running gateway alone. A later launcher or recovery action may restart it to apply changes. Custom requires configured proxies.</div>
    </section>

    <section class="card">
      <h2>Recovery engine</h2>
      <div class="toggle-copy">
        <div class="t">Mode</div>
        <div class="d">Guard changes apply on the next check. Switchback attempts one rotation. Infinite checks up to three. Off disables rotation only.</div>
      </div>
      <select id="engine">
        <option value="switchback">Switchback · balanced</option>
        <option value="infinite">OpenCode Infinite · up to three attempts</option>
        <option value="off">Off · rotation disabled</option>
      </select>
      <div style="margin-top:10px">
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Auto-rotate on wall</div><div class="d">On a quota wall the guard may restart the gateway. Disable this to prevent automatic rotation.</div></div><label class="switch"><input type="checkbox" data-feature="auto_rotate"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Auto-resume chats</div><div class="d">Send “continue” to chats whose newest message is a terminal quota error.</div></div><label class="switch"><input type="checkbox" data-feature="auto_resume"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Auto-approve resumed tools</div><div class="d">Adds <span class="mono">--auto</span> when resuming. Off is safer.</div></div><label class="switch"><input type="checkbox" data-feature="auto_resume_auto_approve"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Session re-mint</div><div class="d">Remove session headers from new requests. Existing streams stay unchanged.</div></div><label class="switch"><input type="checkbox" data-feature="session_strip"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">WARP pool</div><div class="d">Use the IPv6 WARP pool in Auto mode. See Gateway activation for the running value.</div></div><label class="switch"><input type="checkbox" data-feature="warp_pool"><span class="slider"></span></label></div>
        <div class="toggle-row"><div class="toggle-copy"><div class="t">Tor fallback</div><div class="d">Guard checks this before switching to Tor. Auto fallback changes at the next gateway launch.</div></div><label class="switch"><input type="checkbox" data-feature="tor_fallback"><span class="slider"></span></label></div>
      </div>
      <div class="actions">
        <button class="primary" id="rotate">New Tor exit</button>
        <button id="resume">Resume stuck</button>
        <button id="clear">Clear lockout</button>
      </div>
      <div class="note">Exit rotation is available only in Tor mode. Auto and custom rotation require gateway maintenance. Direct has no exit pool.</div>
      <div class="note" role="status" id="save-result"></div>
      <div class="note" id="guard-warning" style="color:var(--amber)" role="status"></div>
      <div class="note" id="guard-note">—</div>
    </section>
  </div>

  <div class="grid cols" style="margin-top:16px">
    <section class="card">
      <h2>System</h2>
      <div id="system"></div>
      <div class="note">Launch file values can differ from the current gateway. WARP status above comes from gateway health. Tor status checks the local SOCKS port.</div>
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
<div class="toast" role="status" id="toast"></div>

<script>
const $ = (s) => document.querySelector(s);
const METHOD_DESC = {
  auto: "Automatic routing. See gateway status and launch settings below.",
  tor: "Forced Tor SOCKS5 egress on 127.0.0.1:9050.",
  direct: "Direct egress — no WARP, no proxy.",
  custom: "Custom proxies from config.json only."
};
const METHOD_NAME = { auto: "Auto", tor: "Tor only", direct: "Direct only", custom: "Custom proxy" };
let busy = false, snapshot = null, readID = 0;
const controlList = ".method, [data-feature], #engine, #rotate, #resume, #clear";
function controls(enabled) {
  document.querySelectorAll(controlList).forEach(el => el.disabled = !enabled);
  if (!enabled) return;
  const s = snapshot;
  if (s.feature_error)
    document.querySelectorAll("[data-feature], #engine").forEach(el => el.disabled = true);
  $(".method[data-method=custom]").disabled = !s.custom_available;
  $("#resume").disabled = s.switching || !s.can_resume;
  $("#rotate").disabled = s.switching || s.method !== "tor" || !s.tor?.running || !s.gateway?.ready;
  $("#clear").disabled = s.switching;
}
document.querySelectorAll("[data-feature]").forEach(el =>
  el.setAttribute("aria-label", el.closest(".toggle-row").querySelector(".t").textContent));
$("#engine").setAttribute("aria-label", "Recovery mode");
controls(false);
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
  try { data = await res.json(); } catch (e) { throw Error("Invalid panel response"); }
  if (!res.ok || (body !== undefined && data.ok !== true)) throw new Error(data.error || ("HTTP " + res.status));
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

function renderActivation(s) {
  const n = s.network;
  const active = s.activation.route.active;
  setText("gateway-start", active && n.started ?
    "Gateway PID " + n.pid + " · Started " + new Date(n.started * 1000).toLocaleString() :
    "Gateway process unverified. Waiting for a healthy gateway.");
  const labels = {route:"Route", warp_pool:"WARP pool", tor_fallback:"Tor fallback"};
  const states = {applied:"Applied", pending:"Pending", unknown:"Unverified",
                  inactive:"Auto only", overridden:"Overridden"};
  const fmt = v => v == null ? "—" : typeof v === "boolean" ? (v ? "On" : "Off") : METHOD_NAME[v];
  const body = $("#activation tbody");
  body.replaceChildren();
  const pending = [], messages = [];
  let unknown = false;
  for (const [key, label] of Object.entries(labels)) {
    const item = s.activation[key];
    const row = body.insertRow();
    row.dataset.state = item.state;
    const th = document.createElement("th");
    th.scope = "row";
    th.textContent = label;
    row.append(th);
    for (const v of [fmt(item.saved), fmt(item.active), states[item.state]]) row.insertCell().textContent = v;
    if (item.state === "pending") pending.push(label);
    if (item.state === "unknown") unknown = true;
    if (item.state === "overridden") messages.push(key === "warp_pool" ?
      n.override + " disabled the WARP pool." : "Gateway proxy fallback is disabled.");
  }
  if (pending.length) messages.push("Pending activation · " + pending.join(", ") +
    ". The gateway must restart to apply these changes. Restarting OpenCode or this panel can reuse the same gateway.");
  if (unknown) messages.push("Running settings could not be verified.");
  $("#network-pending").classList.toggle("ok", !messages.length);
  setText("network-pending", messages.join(" ") || "Applied · All applicable settings match the running gateway.");
}

function render(s) {
  snapshot = s;
  const gw = s.gateway;
  const ready = !!(gw && gw.ready && gw.status === "ok");
  $("#gw-dot").className = "dot " + (ready ? "ok" : (gw ? "warn" : "bad"));
  setText("gw-label", ready ? "gateway ready" : (gw ? "gateway degraded" : "gateway offline"));
  $("#clock").textContent = new Date().toLocaleTimeString();
  setText("method-name", s.activation.route.active ? METHOD_NAME[s.method] || "Unknown" : "Unverified");
  setText("method-desc", !s.activation.route.active ? "Check gateway health below." : METHOD_DESC[s.method] || "Unknown route");
  document.querySelectorAll(".method").forEach((el) => {
    el.classList.toggle("active", el.dataset.method === s.desired);
    el.setAttribute("aria-pressed", String(el.dataset.method === s.desired));
  });
  $("#switch-note").textContent = s.last_action || (ready ? "ready" : "unverified");
  const warp = gw && gw.warp ? gw.warp : null;
  setText("stat-warp", warp ? (warp.status + " · " + (warp.active ?? 0) + "/" + (warp.size ?? 0)) : "unknown");
  setText("stat-tor", s.tor && s.tor.running ? ("running" + (s.tor.exit ? " · " + s.tor.exit : "")) : "stopped");
  setText("stat-models", gw && gw.models ? (gw.models.exposed + " exposed") : "—");
  setText("stat-engine", (s.engine || "off") + (s.rotations_15m ? " · " + s.rotations_15m + "/3" : ""));
  const pct = ready ? 100 : 0;
  $("#health-bar").style.width = pct + "%";
  setText("health-note", ready ? "Gateway health checks are passing." : (gw ? "Gateway responds but is not ready." : "Gateway is not reachable on 127.0.0.1:8123."));

  const n = s.network;
  renderActivation(s);
  const pending = [];
  if (!n.strip_bound) pending.push("Session re-mint activation unverified. The running proxy must load features.json.");
  if (s.feature_error) pending.push(s.feature_error);
  setText("guard-warning", pending.join(" "));
  const f = s.features || {};
  document.querySelectorAll("[data-feature]").forEach((el) => {
    el.checked = !!f[el.dataset.feature];
  });
  const engine = $("#engine");
  if (engine.value !== (f.recovery_engine || "switchback")) engine.value = f.recovery_engine || "switchback";
  const rotating = f.auto_rotate && f.recovery_engine !== "off";
  setText("guard-note", (s.cooldown > 0 ? "Rotation cooldown " + s.cooldown + "s. " : "") +
    (s.last_error || (rotating ? "Automatic rotation enabled." : "Automatic rotation off.")) +
    (f.auto_resume ? " Automatic resume enabled." : " Automatic resume off.") +
    (!s.can_resume ? " Resume needs a client binary and database." : ""));
  const flag = x => x == null ? "unknown" : x ? "enabled" : "disabled";

  const system = [
    ["Gateway", ready ? "ready" : gw ? "degraded" : "offline"],
    ["Proxy feature file", n.strip_bound ? "bound" : "unverified"],
    ["WARP in launch file", flag(n.warp_pool)],
    ["Tor fallback in launch file", flag(n.tor_fallback)],
    ["Launch method", n.launch_method || "unknown"],
    ["Saved method", s.desired],
    ["Proxies", gw && gw.proxies ? (gw.proxies.healthy + "/" + gw.proxies.total + " healthy") : "—"],
    ["Tor process", s.tor && s.tor.running ? "running" : "stopped"],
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

let refreshing = false;
async function refresh(force = false) {
  if ((refreshing || busy) && !force) return;
  const id = ++readID;
  refreshing = true;
  try {
    const s = await api("/api/status");
    if (id !== readID) return;
    render(s);
    controls(true);
  } catch (e) {
    if (id !== readID) return;
    controls(false);
    $("#gw-dot").className = "dot bad";
    setText("gw-label", "status unavailable");
    setText("method-name", "Unverified");
    setText("method-desc", "Showing the last sample. Retrying…");
    $("#activation tbody").replaceChildren();
    setText("gateway-start", "Gateway unverified");
    $("#network-pending").classList.remove("ok");
    setText("network-pending", "Status unavailable. Retrying…");
  } finally {
    if (id === readID) refreshing = false;
  }
}

async function act(path, payload = {}) {
  if (busy || !snapshot) return;
  busy = true;
  ++readID;
  controls(false);
  setText("save-result", "Sending…");
  try {
    const r = await api(path, payload);
    setText("save-result", r.message);
    $("#save-result").style.color = "var(--green)";
    toast(r.message);
  } catch (e) {
    const reason = "Action not confirmed. " + e.message;
    setText("save-result", reason);
    $("#save-result").style.color = "var(--red)";
    toast(reason, true);
    render(snapshot);
  } finally {
    await refresh(true);
    busy = false;
  }
}

document.querySelectorAll(".method").forEach((el) => {
  el.addEventListener("click", () => act("/api/method", {method: el.dataset.method, previous: snapshot.desired}));
});
function saveFeature(key, value) {
  return act("/api/features", {key, value, revision:snapshot.revision});
}
document.querySelectorAll("[data-feature]").forEach((el) => {
  el.addEventListener("change", () => saveFeature(el.dataset.feature, el.checked));
});
$("#engine").addEventListener("change", () => saveFeature("recovery_engine", $("#engine").value));
$("#rotate").addEventListener("click", () => act("/api/rotate"));
$("#resume").addEventListener("click", () => act("/api/resume"));
$("#clear").addEventListener("click", () => act("/api/clear-lockout"));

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


PAGE = PAGE.replace('  <div class="footer">', (HERE / "diagnostics.html").read_text(encoding="utf-8") + '\n  <div class="footer">')


class Panel:
    def __init__(self, guard: quota_guard.Guard, port: int, engine_admin: str = "") -> None:
        self.guard = guard
        self.port = port
        self.dashboard = diagnostics.Dashboard(guard)
        self.engine_admin = engine_admin if re.fullmatch(
            r"http://(?:127\.0\.0\.1|localhost|\[::1\]):[0-9]{1,5}/?", engine_admin) else ""
        self.lock = threading.Lock()
        self.switching = False
        self.last_action = ""
        self.feature_lock = threading.Lock()

    def _background(self, label: str, fn) -> None:
        def run() -> None:
            try:
                outcome = fn()
            except Exception as exc:
                outcome = "Action failed. Inspect the guard log."
                self.guard.log(f"panel: action failed ({type(exc).__name__})")
            finally:
                with self.lock:
                    self.last_action = outcome
                    self.switching = False
        with self.lock:
            if self.switching:
                raise ValueError("An action is already running. Wait for it to finish.")
            self.switching = True
            self.last_action = label
        threading.Thread(target=run, daemon=True).start()

    def saved_features(self):
        path = self.guard.gw / "features.json"
        raw = quota_guard.read_json(path, None) if path.exists() else {}
        if (not isinstance(raw, dict)
                or any(k in raw and type(raw[k]) is not bool for k in quota_guard.BOOL_KEYS)
                or str(raw.get("recovery_engine", "off")).strip().lower() not in quota_guard.ENGINES):
            raise ValueError("Invalid features.json. Restore it before changing features.")
        return raw

    def apply_features(self, raw: dict[str, Any], revision=None) -> dict[str, Any]:
        path = self.guard.features_path
        current = self.saved_features()
        before = quota_guard.normalize_features(current)
        if revision is not None and diagnostics.revision(before) != revision:
            raise diagnostics.Conflict("Features changed elsewhere. Check the refreshed values.")
        for key, value in raw.items():
            if key in quota_guard.BOOL_KEYS:
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be true or false")
            elif key == "recovery_engine":
                if str(value).strip().lower() not in quota_guard.ENGINES:
                    raise ValueError("recovery_engine must be switchback, infinite, or off")
            else:
                raise ValueError("Unknown feature.")
        saved = quota_guard.normalize_features({**current, **raw})
        if saved != before or not path.exists():
            merged = {**current, **saved}
            if any(before[k] != saved[k] for k in ("warp_pool", "tor_fallback")):
                merged["_network_saved_ns"] = time.time_ns()
            quota_guard.write_json(path, merged)
            if self.saved_features() != merged:
                raise diagnostics.Conflict("Feature save could not be verified.")
        return saved

    def route(self, name):
        try:
            value = (self.guard.gw / name).read_text().strip()
            return value if value in ("auto", "tor", "direct", "custom") else "unknown"
        except (OSError, ValueError):
            return "unknown"

    def save_method(self, method, previous=None):
        current = self.route("egress-method")
        if previous is not None and previous != current:
            raise diagnostics.Conflict("Route preference changed elsewhere. Check the refreshed values.")
        if current != method:
            self.guard._set_method(method)
        if self.route("egress-method") != method:
            raise diagnostics.Conflict("Route preference could not be verified.")
        net = diagnostics.network(self.guard.gw)
        return (net["launch_method"] or self.route("egress-method.active")) != method

    def network_pending(self):
        raw = quota_guard.read_json(self.guard.gw / "features.json", {})
        stamp = raw.get("_network_saved_ns") if isinstance(raw, dict) else None
        marker = self.guard.gw / "features.active"
        net = diagnostics.network(self.guard.gw)
        if net.get("pid"):
            rows = diagnostics.activation(net, self.route("egress-method"),
                                          quota_guard.normalize_features(raw), True)
            return any(row["state"] == "pending" for row in rows.values())
        # Older clients use the save acknowledgement even if /proc is unavailable.
        # Only the status endpoint reports health-checked activation.
        if type(stamp) is not int:
            return False
        try:
            if marker.stat().st_mtime_ns < stamp:
                return True
        except OSError:
            return True
        flags = quota_guard.read_json(marker, {})
        return isinstance(flags, dict) and any(
            k in flags and flags[k] != raw.get(k) for k in ("warp_pool", "tor_fallback"))

    def status(self) -> dict[str, Any]:
        data = diagnostics.public_status(self.guard.status_snapshot())
        with self.lock:
            data["switching"] = self.switching
            data["last_action"] = self.last_action
        data["port"] = self.port
        with self.feature_lock:
            data["network"] = diagnostics.network(self.guard.gw)
            data["method"] = data["network"]["launch_method"] or self.route("egress-method.active")
            data["desired"] = self.route("egress-method")
            try:
                data["features"] = quota_guard.normalize_features(self.saved_features())
                data["revision"] = diagnostics.revision(data["features"])
            except ValueError as exc:
                data["feature_error"] = str(exc)
            gateway = data.get("gateway") or {}
            ready = gateway.get("ready") is True and gateway.get("status") == "ok"
            data["activation"] = diagnostics.activation(
                data["network"], data["desired"], data["features"] if "revision" in data else {}, ready)
            data["network_pending"] = any(row["state"] == "pending" for row in data["activation"].values())
        data["can_resume"] = bool(self.guard.db and self.guard.db.is_file()
                                   and getattr(self.guard, "binary", None) and self.guard.binary.is_file())
        data["custom_available"] = self.guard.custom_available()
        return data


class Handler(BaseHTTPRequestHandler):
    server_version = "AsanagiControl/1.0"

    @property
    def panel(self) -> Panel:
        return self.server.panel  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        if not re.fullmatch(r"(?:127\.0\.0\.1|localhost|\[::1\])(?::[0-9]{1,5})?", host):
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

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if 0 < length <= 65536 and "Transfer-Encoding" not in self.headers:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if isinstance(data, dict):
                    return data
        except (ValueError, RecursionError, OSError):
            pass
        return None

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
        if path == "/api/diagnostics":
            self._diagnostics()
            return
        if path == "/api/status":
            try:
                status = self.panel.status()
            except Exception:
                self._json(500, {"error": "Cannot read status. Check panel logs and file permissions."})
                return
            self._json(200, status)
            return
        if path == "/api/meta":
            self._json(200, {"engine_admin": self.panel.engine_admin, "pid": os.getpid()})
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._json(404, {"error": "not found"})

    def _diagnostics(self, body=None):
        try:
            dashboard = self.panel.dashboard
            result = dashboard.snapshot() if body is None else dashboard.save(body)
        except diagnostics.Conflict as exc:
            self._json(409, {"error": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception:
            self._json(500, {"error": "Cannot read or save diagnostics. Check local storage and permissions."})
        else:
            self._json(200, result)

    def do_POST(self) -> None:
        if not self._allowed():
            self._json(403, {"error": "loopback access only"})
            return
        path = self.path.split("?", 1)[0]
        if self.headers.get_content_type() != "application/json":
            self._json(415, {"error": "Expected application/json"})
            return
        body = self._read_json()
        if body is None:
            self._json(400, {"error": "Expected a valid JSON object up to 64 KiB."})
            return
        if path == "/api/diagnostics":
            self._diagnostics(body)
            return
        try:
            if path == "/api/method":
                method = str(body.get("method", "")).strip().lower()
                if method not in ("auto", "tor", "direct", "custom"):
                    raise ValueError("unknown method")
                if method == "custom" and not self.panel.guard.custom_available():
                    raise ValueError("custom method needs a custom proxy in config.json")
                with self.panel.feature_lock:
                    pending = self.panel.save_method(method, body.get("previous"))
                self._json(200, {"ok": True, "desired": method, "network_pending": pending,
                                 "message": "Route saved. Check Gateway activation."})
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
                with self.panel.feature_lock:
                    saved = self.panel.apply_features(patch, body.get("revision"))
                    pending = self.panel.network_pending()
                message = "Saved. Guard reads changes on the next check."
                if "session_strip" in patch:
                    if diagnostics.network(self.panel.guard.gw)["strip_bound"]:
                        message = "Saved. Proxy reads this on the next request."
                    else:
                        message = "Saved. Proxy has no verified feature binding. Activation pending."
                if {"warp_pool", "tor_fallback"} & patch.keys():
                    message = "Auto preference saved. Check Gateway activation."
                self._json(200, {"ok": True, "features": saved, "network_pending": pending, "message": message})
                return
            if path == "/api/rotate":
                def rotate():
                    if self.panel.guard.current_method() != "tor":
                        return "Route changed. Tor rotation cancelled."
                    return "Tor exit changed." if self.panel.guard.rotate_tor() else "No new Tor exit confirmed."
                if self.panel.route("egress-method.active") != "tor" or not self.panel.guard.tor_running():
                    raise diagnostics.Conflict("Only an active Tor route can rotate without a gateway restart.")
                self.panel._background("Rotating Tor…", rotate)
                self._json(202, {"ok": True, "message": "Tor rotation requested."})
                return
            if path == "/api/clear-lockout":
                count = self.panel.guard.clear_lockout()
                self._json(200, {"ok": True, "count": count, "message": f"Cleared {count} lockout row(s)"})
                return
            if path == "/api/resume":
                def resume():
                    count = self.panel.guard.resume_sessions(limit=3, force=True)
                    return f"Resumed {count} chat(s)." if count else "No continuation completed. Check activity."
                self.panel._background("Resuming chats…", resume)
                self._json(202, {"ok": True, "message": "Resume requested."})
                return
            if path == "/api/restart":
                raise diagnostics.Conflict("Gateway restart is unavailable from this panel.")
            self._json(404, {"error": "not found"})
        except diagnostics.Conflict as exc:
            self._json(409, {"error": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            self._json(500, {"error": "Action failed. Inspect the local service log."})


def build_server(panel: Panel, requested: int) -> ThreadingHTTPServer:
    inherited = os.environ.pop("ASANAGI_LISTEN_FD", "")
    if inherited:
        listener = socket.socket(fileno=int(inherited))
        if (listener.getsockname() != ("127.0.0.1", requested)
                or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
            raise ValueError("wrong panel listener")
        server = ThreadingHTTPServer(listener.getsockname(), Handler, bind_and_activate=False)
        server.socket.close()
        server.socket = listener
        server.server_name, server.server_port = listener.getsockname()
        server.panel = panel
        panel.port = server.server_port
        return server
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
            panel.port = server.server_port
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
