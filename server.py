#!/usr/bin/env python3
"""
MOTION CRICKET - a Wii Sports style 3D cricket game in a single file.

    pip install fastapi uvicorn websockets
    python server.py

  TV / PC screen : http://localhost:8000/
  Phone bat      : <same address>/bat

Phone motion sensors only work on a secure (HTTPS) page. Easiest options:

  A) Tunnel (no certificates):
       cloudflared tunnel --url http://localhost:8000
     Open the printed https://....trycloudflare.com URL on the PC and scan the QR code.

  B) Local HTTPS with your own certificate (for example made with mkcert):
       python server.py --cert cert.pem --key key.pem

Anyone who knows the address can join, so do not leave a public tunnel running.
"""

import argparse
import asyncio
import json
import socket

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

MAX_MESSAGE = 4096
PHONE_TYPES = {"ori", "swing_start", "swing", "bowl", "calibrated", "menu"}
TV_TYPES = {"state", "impact"}

app = FastAPI(title="Motion Cricket")
CONFIG = {"port": 8000, "scheme": "http"}


# ---------------------------------------------------------------------------
# WebSocket hub: one active TV and one active phone. The newest one wins.
# ---------------------------------------------------------------------------
class Hub:
    def __init__(self):
        self.peers = {"tv": None, "phone": None}
        self.locks = {}

    async def send(self, ws, message):
        if ws is None:
            return
        lock = self.locks.get(ws)
        if lock is None:
            return
        try:
            async with lock:
                await asyncio.wait_for(ws.send_text(json.dumps(message)), timeout=2.0)
        except Exception:
            pass  # a dead socket is cleaned up by its own receive loop

    async def announce(self):
        status = {
            "type": "peers",
            "tv": self.peers["tv"] is not None,
            "phone": self.peers["phone"] is not None,
        }
        for ws in list(self.peers.values()):
            await self.send(ws, status)

    async def serve(self, ws: WebSocket, role: str):
        await ws.accept()
        old = self.peers[role]
        self.peers[role] = ws
        self.locks[ws] = asyncio.Lock()
        if old is not None:
            try:
                await old.close(code=4000)  # "replaced": that client will not reconnect
            except Exception:
                pass
        other = "phone" if role == "tv" else "tv"
        allowed = TV_TYPES if role == "tv" else PHONE_TYPES
        await self.announce()
        try:
            while True:
                raw = await ws.receive_text()
                if len(raw) > MAX_MESSAGE:
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                if kind == "ping":
                    await self.send(ws, {"type": "pong", "t": msg.get("t")})
                elif isinstance(kind, str) and kind in allowed and self.peers[role] is ws:
                    await self.send(self.peers[other], msg)
        except (WebSocketDisconnect, RuntimeError, KeyError):
            pass
        finally:
            self.locks.pop(ws, None)
            if self.peers[role] is ws:
                self.peers[role] = None
                await self.announce()


hub = Hub()


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is actually sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


# ===========================================================================
# TV SCREEN
# ===========================================================================
TV_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Motion Cricket - TV</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  html,body{height:100%;overflow:hidden;background:#0b1630;color:#fff;font-family:"Trebuchet MS",system-ui,sans-serif}
  canvas{display:block}
  .panel{position:fixed;background:rgba(8,16,40,.82);border:2px solid rgba(255,255,255,.18);border-radius:16px}
  #hud{top:16px;left:16px;right:260px;display:flex;gap:26px;align-items:center;padding:10px 20px;min-height:104px}
  #tm{display:flex;flex-direction:column;align-items:center;gap:6px;min-width:64px}
  #tm i{display:block;width:54px;height:12px;border-radius:6px;background:#888}
  #tm b{font-size:26px;letter-spacing:2px}
  #sc{text-align:center;min-width:130px}
  #score{font-size:50px;font-weight:900;line-height:1;color:#ffd54a;white-space:nowrap}
  #overs{font-size:15px;opacity:.85;margin-top:4px}
  #bats,#bwl{flex:1;min-width:0;display:flex;flex-direction:column;gap:5px}
  .bt{font-size:18px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .bt b{color:#fff}.bt .st{color:#ffd54a;font-weight:900}.bt .fg{color:#7fe3ff;float:right;margin-left:12px;font-weight:700}
  .bt.dim{font-size:14px;opacity:.8}
  #chase{font-size:14px;color:#ffb74d;margin-top:2px}
  .row{display:flex;justify-content:space-between;gap:16px;margin-top:8px;font-size:15px}
  .row b{color:#7fe3ff}
  #thisover{display:flex;gap:6px;margin-top:4px;min-height:28px;flex-wrap:wrap}
  #info{top:136px;left:16px;padding:10px 16px;min-width:250px}
  #info .row{margin-top:4px}
  #moveTag{right:16px;top:200px;width:214px;padding:10px 12px;text-align:center;opacity:0;transition:opacity .25s;pointer-events:none}
  #moveTag.show{opacity:1}
  #mvKind{font-size:22px;font-weight:900;letter-spacing:2px}
  #mvSpd{font-size:12px;opacity:.75;margin-top:2px}
  #mvTxt{font-size:13px;margin-top:2px;font-weight:700}
  #menu,#final{position:fixed;inset:0;z-index:8;display:none;align-items:flex-start;justify-content:center;background:rgba(5,10,25,.86);backdrop-filter:blur(6px);overflow:auto}
  #menu.show,#final.show{display:flex}
  .mbox{width:min(980px,94vw);padding:16px 30px 20px;text-align:center;margin:auto}
  .mbox h1{font-size:38px;letter-spacing:4px;color:#ffd54a;text-shadow:0 4px 0 rgba(0,0,0,.4)}
  .mbox h2{font-size:15px;letter-spacing:3px;margin:12px 0 8px;opacity:.75;font-weight:700}
  .tgrid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
  .tc{background:#1a2750;border:2px solid transparent;border-radius:14px;padding:6px 6px;cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:4px}
  .tc i{display:block;width:56px;height:14px;border-radius:7px}
  .tc b{font-size:22px;letter-spacing:2px}.tc span{font-size:12px;opacity:.7}
  .tc:hover{background:#243566}.tc.on{border-color:#ffd54a;background:#2b3d78}
  .ovs{display:flex;gap:10px;justify-content:center}
  .ovs button{font-size:16px;padding:10px 24px}
  .ovs button.on{background:#ffd54a;color:#222}.ovs button:not(.on){background:#26345f;color:#fff}
  #mAttack{font-size:14px;line-height:1.7;opacity:.9}
  #mAttack b{color:#7fe3ff}
  #mStart{margin-top:14px;font-size:22px;padding:13px 42px}
  #mHint{margin-top:12px;font-size:13px;opacity:.65}
  .fres{font-size:44px;font-weight:900;margin:6px 0 4px}
  .fsub{font-size:20px;opacity:.9;margin-bottom:14px}
  .ftab{display:grid;grid-template-columns:1fr 1fr;gap:18px;text-align:left;margin-top:8px;font-size:16px;line-height:1.8}
  .ftab h3{font-size:13px;letter-spacing:2px;opacity:.7;margin-bottom:4px}
  .ftab div div{display:flex;justify-content:space-between;gap:14px;border-bottom:1px solid rgba(255,255,255,.1)}
  .chip{width:28px;height:28px;border-radius:50%;background:#26345f;display:flex;align-items:center;justify-content:center;font-weight:900;font-size:13px}
  .chip.b4{background:#1976d2}.chip.b6{background:#8e24aa}.chip.W{background:#d32f2f}
  #minimap{left:16px;bottom:16px;width:220px;height:220px;padding:0;border-radius:50%;background:rgba(10,20,40,.55)}
  #conn{top:16px;right:16px;padding:12px;text-align:center;width:220px;font-size:13px}
  #qr{background:#fff;padding:8px;border-radius:8px;margin:8px auto;width:148px;display:none}
  #url{word-break:break-all;color:#7fe3ff;font-weight:700;margin-top:4px}
  #warn{color:#ffb74d;margin-top:6px;line-height:1.35}
  .dot{display:inline-block;width:10px;height:10px;border-radius:50%;background:#e53935;margin-right:6px}
  .dot.on{background:#43e06b}
  #banner{position:fixed;top:30%;left:0;right:0;text-align:center;font-size:min(11vw,120px);font-weight:900;
    text-shadow:0 6px 0 rgba(0,0,0,.45);opacity:0;transform:scale(.5);transition:all .25s ease-out;pointer-events:none}
  #banner.show{opacity:1;transform:scale(1)}
  #sub{display:block;font-size:.26em;letter-spacing:2px}
  #shotTag{left:250px;bottom:16px;padding:12px 20px;font-size:26px;color:#ffd54a;opacity:0;transition:opacity .2s;pointer-events:none}
  #shotTag.show{opacity:1}
  #bar{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);display:flex;gap:10px;align-items:center}
  button{font:inherit;font-weight:900;font-size:18px;border:0;border-radius:40px;padding:13px 26px;cursor:pointer;background:#ffd54a;color:#222}
  button.alt{background:#26345f;color:#fff;font-size:14px}
  button:disabled{opacity:.45;cursor:default}
  #help{position:fixed;bottom:84px;left:16px;padding:12px 16px;font-size:13px;line-height:1.6;display:none}
  #err{position:fixed;inset:0;display:flex;align-items:center;justify-content:center;padding:30px;text-align:center;background:#0b1630;z-index:9;font-size:20px;line-height:1.6;white-space:pre-line}
</style>
</head>
<body>
<div id="err">Loading the 3D engine...</div>
<div id="hud" class="panel">
  <div id="tm"><i id="tmc"></i><b id="tmn">---</b></div>
  <div id="sc"><div id="score">0 / 0</div><div id="overs">0.0 / 5 ov</div></div>
  <div id="bats"><div id="b1" class="bt"></div><div id="b2" class="bt"></div><div id="chase"></div></div>
  <div id="bwl"><div id="bw1" class="bt"></div><div id="bw2" class="bt dim"></div><div id="thisover"></div></div>
</div>
<div id="info" class="panel">
  <div class="row"><span>Delivery</span><b id="delivery">-</b></div>
  <div class="row"><span>Speed</span><b id="speed">- km/h</b></div>
  <div class="row"><span>Timing</span><b id="timing">-</b></div>
  <div class="row"><span>Last shot</span><b id="last">-</b></div>
</div>
<div id="moveTag" class="panel">
  <div id="mvKind">-</div><div id="mvSpd"></div>
  <svg id="mvSvg" width="190" height="64" viewBox="0 0 190 64"></svg>
  <div id="mvTxt"></div>
</div>
<canvas id="minimap" class="panel" width="220" height="220"></canvas>
<div id="conn" class="panel">
  <div><span id="pdot" class="dot"></span><span id="pstat">Phone not connected</span></div>
  <div id="qr"></div>
  <div>Open on your phone:</div>
  <div id="url"></div>
  <div id="warn"></div>
</div>
<div id="menu" class="show"><div class="mbox panel" style="position:relative">
  <h1>MOTION CRICKET</h1>
  <h2>YOUR TEAM (BATTING)  &middot;  keys &larr; &rarr;</h2><div id="mTeams" class="tgrid"></div>
  <h2>OPPONENT (BOWLING)  &middot;  keys &uarr; &darr;</h2><div id="mOpp" class="tgrid"></div>
  <div id="mAttack"></div>
  <h2>OVERS  &middot;  key O</h2><div id="mOvers" class="ovs"></div>
  <button id="mStart">START MATCH</button>
  <div id="mHint">Press Enter, or press Bowl on your phone, to start. Chase the target before the overs or wickets run out.</div>
</div></div>
<div id="final"><div class="mbox panel" style="position:relative">
  <div id="fWho" style="font-size:14px;letter-spacing:3px;opacity:.7"></div>
  <div id="fRes" class="fres"></div><div id="fSub" class="fsub"></div>
  <div class="ftab"><div><h3>BATTING</h3><div id="fBat"></div></div><div><h3>BOWLING</h3><div id="fBowl"></div></div></div>
  <div style="margin-top:22px;display:flex;gap:12px;justify-content:center"><button id="fAgain">PLAY AGAIN</button><button id="fMenu" class="alt">Team menu</button></div>
</div></div>
<div id="banner"><span id="big"></span><span id="sub"></span></div>
<div id="shotTag" class="panel"><b id="shotName"></b></div>
<div id="help" class="panel">
  <b>Keyboard testing</b><br>
  B / Enter: bowl<br>
  A leg glance &middot; S pull &middot; D straight<br>
  F cover drive &middot; G cut<br>
  Hold Shift: lofted six &middot; Space: block<br>
  R: restart match &middot; M: menu &middot; H: hide help
</div>
<div id="bar">
  <button id="bowlBtn">BOWL (B)</button>
  <button id="resetBtn" class="alt">Restart</button>
  <button id="menuBtn" class="alt">Menu</button>
  <button id="helpBtn" class="alt">Keys</button>
</div>

<script>
var gameStarted = false;
function showError(text) {
  var el = document.getElementById("err");
  if (el) { el.textContent = text; el.style.display = "flex"; }
}
window.onerror = function(msg, url, line) {
  if (!gameStarted && msg) {
    showError("The game could not start:\n" + msg + (line ? " (line " + line + ")" : ""));
  }
};
window.addEventListener("unhandledrejection", function(e) {
  if (!gameStarted) {
    var reason = e && e.reason ? (e.reason.message || e.reason) : "Unknown error";
    showError("The game could not start:\n" + reason);
  }
});
</script>

<script id="physics">
var CK = (function() {
  var G = 9.81, BALL_R = 0.045;
  var STUMP_Z = 10.06, CONTACT_Z = 8.9, RELEASE_Z = -9.3;
  var STUMP_HALF = 0.115, STUMP_H = 0.72;
  var BOUNDARY = 55;
  var TIME_SCALE = 0.62;
  var SWING_LEAD = 0.07;

  function rand(a, b) { return a + Math.random() * (b - a); }
  function pick(a) { return a[Math.floor(Math.random() * a.length)]; }
  function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

  var FIELDERS = [
    {name:"keeper",       x:0.2,  z:13.4},
    {name:"slip",         x:2.4,  z:14.0},
    {name:"point",        x:23,   z:8},
    {name:"cover",        x:19,   z:-8},
    {name:"mid-off",      x:8,    z:-17},
    {name:"mid-on",       x:-9,   z:-16},
    {name:"mid-wicket",   x:-23,  z:-2},
    {name:"fine leg",     x:-25,  z:37},
    {name:"third man",    x:29,   z:35},
    {name:"long-on",      x:-18,  z:-43},
    {name:"bowler",       x:0.6,  z:-7}
  ];

  /* Bowling types. kinds = [name, weight]. Swing bends the ball in the air (ax, m/s^2, + = toward the off side);
     spin / seam changes direction off the pitch (turn, m/s, + = toward the off side, - = toward the leg side). */
  var BOWL_TYPES = {
    fast:    {label:"Fast",         pace:[34, 39], spin:false, kinds:[["Outswing", 3], ["Inswing", 3], ["Seam", 2], ["Slower ball", 1]]},
    medium:  {label:"Medium swing", pace:[29, 33], spin:false, kinds:[["Outswing", 3], ["Inswing", 3], ["Seam", 1]]},
    offspin: {label:"Off spin",     pace:[20, 24], spin:true,  kinds:[["Off break", 4], ["Arm ball", 1]]},
    legspin: {label:"Leg spin",     pace:[21, 25], spin:true,  kinds:[["Leg break", 3], ["Googly", 1]]}
  };
  function weighted(list) {
    var tot = 0, i;
    for (i = 0; i < list.length; i++) tot += list[i][1];
    var r = Math.random() * tot;
    for (i = 0; i < list.length; i++) { r -= list[i][1]; if (r <= 0) return list[i][0]; }
    return list[0][0];
  }

  function makeDelivery(type) {
    var bt = BOWL_TYPES[type] || BOWL_TYPES.fast;
    var kind = weighted(bt.kinds);
    var lo = bt.pace[0], hi = bt.pace[1];
    if (kind === "Slower ball") { lo = 25; hi = 28; }
    var speed = rand(lo, hi);
    var length = bt.spin ? pick(["Good length", "Good length", "Good length", "Short"]) : pick(["Yorker", "Good length", "Good length", "Short"]);
    var line = pick(["Off", "Middle", "Leg"]);
    var bounceZ = length === "Yorker" ? rand(8.95, 9.4) : length === "Short" ? rand(-1.2, 1.0) : rand(3.0, 4.8);
    var e = length === "Yorker" ? 0.35 : length === "Short" ? 0.57 : 0.55;
    var lineMap = {Off:0.13, Middle:0, Leg:-0.13};
    var target = lineMap[line] + rand(-0.09, 0.09);
    var ax = 0, turn = rand(-0.25, 0.25);
    if (kind === "Outswing") { ax = rand(1.7, 2.8); turn = rand(-0.15, 0.15); }
    else if (kind === "Inswing") { ax = -rand(1.7, 2.8); turn = rand(-0.15, 0.15); }
    else if (kind === "Seam") { turn = (Math.random() < 0.5 ? -1 : 1) * rand(0.35, 0.7); }
    else if (kind === "Off break") { turn = -rand(1.0, 1.8); }
    else if (kind === "Leg break") { turn = rand(1.0, 1.8); }
    else if (kind === "Googly") { turn = -rand(0.9, 1.6); }
    else if (kind === "Arm ball") { turn = 0; ax = -0.6; }
    var x0 = -0.45, y0 = 2.1, vz1 = speed, vz2 = speed * 0.9;
    var t1 = (bounceZ - RELEASE_Z) / vz1;
    var vy1 = (BALL_R - y0 + 0.5 * G * t1 * t1) / t1;
    var vyUp = -(vy1 - G * t1) * e;
    var tStumpAfter = (STUMP_Z - bounceZ) / vz2;
    var vx1 = (target - x0 - 0.5 * ax * t1 * t1 - (ax * t1 + turn) * tStumpAfter) / (t1 + tStumpAfter);
    var d = {
      x0:x0, y0:y0, vz1:vz1, vz2:vz2, t1:t1, vy1:vy1, vyUp:vyUp,
      vx1:vx1, ax:ax, vx2:vx1 + ax * t1 + turn, bounceZ:bounceZ,
      turn:turn, line:line, length:length, pace:bt.label, kind:kind, type:type || "fast", kmh:Math.round(speed * 3.6)
    };
    d.tContact = timeAtZ(d, CONTACT_Z);
    d.tStumps = timeAtZ(d, STUMP_Z);
    return d;
  }

  function timeAtZ(d, z) {
    return z <= d.bounceZ ? (z - RELEASE_Z) / d.vz1 : d.t1 + (z - d.bounceZ) / d.vz2;
  }

  function deliveryPos(d, t) {
    if (t <= d.t1) {
      return {x:d.x0 + d.vx1 * t + 0.5 * d.ax * t * t, y:d.y0 + d.vy1 * t - 0.5 * G * t * t, z:RELEASE_Z + d.vz1 * t};
    }
    var u = t - d.t1;
    var y = BALL_R + d.vyUp * u - 0.5 * G * u * u, vy = d.vyUp, left = u;
    if (y < BALL_R) {
      for (var i = 0; i < 4 && vy > 0.3; i++) {
        var air = 2 * vy / G;
        if (left <= air) break;
        left -= air; vy *= 0.5;
      }
      y = Math.max(BALL_R, BALL_R + vy * left - 0.5 * G * left * left);
    }
    return {x:d.x0 + d.vx1 * d.t1 + 0.5 * d.ax * d.t1 * d.t1 + d.vx2 * u, y:y, z:d.bounceZ + d.vz2 * u};
  }

  function hitsStumps(d) {
    var p = deliveryPos(d, d.tStumps);
    return Math.abs(p.x) <= STUMP_HALF + BALL_R && p.y <= STUMP_H + BALL_R;
  }

  function shotAngle(yaw, roll, dt) {
    return clamp((yaw + 0.6 * roll) * 1.4 + clamp(dt, -0.2, 0.2) * 150, -150, 125);
  }
  function shotName(a) {
    if (a > 55) return "Cut";
    if (a > 18) return "Cover drive";
    if (a >= -18) return "Straight drive";
    if (a >= -110) return "Pull";
    return "Leg glance";
  }
  function powerClass(peak) {
    if (peak < 15) return "block";
    if (peak < 20) return "one";
    if (peak < 25) return "two";
    if (peak < 30) return "three";
    if (peak < 38) return "four";
    return "six";
  }
  var POWER = {
    block:{v:[3.5,5],   el:[-14,-6]},
    one:  {v:[11,13],   el:[1,6]},
    two:  {v:[15,18],   el:[2,7]},
    three:{v:[19,22],   el:[3,8]},
    four: {v:[29,34],   el:[3,9]},
    six:  {v:[31,35],   el:[31,39]}
  };

  function judgeContact(d, swing) {
    var dt = swing.dt, cls = powerClass(swing.peak);
    var angle = shotAngle(swing.yaw, swing.roll, dt);
    var err = Math.abs(dt);
    if (d.length === "Yorker" && cls === "six") err += 0.05;
    if (d.length === "Short" && angle > -18 && angle < 55 && cls !== "block") err += 0.035;
    if (d.line === "Off" && angle < -55) err += 0.035;
    if (d.line === "Leg" && angle > 55) err += 0.035;
    if (cls === "block") err -= 0.03;
    var result = "miss";
    if (Math.abs(dt) <= 0.23) {
      if (err <= 0.085) result = "perfect";
      else if (err <= 0.16) result = "good";
      else result = "edge";
    }
    var timing = Math.abs(dt) < 0.06 ? "Perfect" : dt < 0 ? (dt < -0.23 ? "Too early" : "Early") : (dt > 0.23 ? "Too late" : "Late");
    return {result:result, cls:cls, angle:angle, timing:timing, dt:dt};
  }

  function simulateFlight(start, vel) {
    var path = [], h = 1 / 120;
    var x = start.x, y = Math.max(BALL_R, start.y), z = start.z, vx = vel.x, vy = vel.y, vz = vel.z;
    var bounced = false, t = 0;
    while (t < 12) {
      path.push({t:t, x:x, y:y, z:z, bounced:bounced});
      var sp = Math.sqrt(vx * vx + vy * vy + vz * vz), k = 0.0035 * sp * h;
      vx -= vx * k; vz -= vz * k; vy -= vy * k + G * h;
      x += vx * h; y += vy * h; z += vz * h; t += h;
      if (y <= BALL_R) {
        y = BALL_R;
        if (vy < -1.2) { vy = -vy * 0.42; vx *= 0.82; vz *= 0.82; bounced = true; }
        else {
          vy = 0; bounced = true;
          var hs = Math.sqrt(vx * vx + vz * vz), f = hs > 0 ? Math.max(0, hs - 3.2 * h) / hs : 0;
          vx *= f; vz *= f;
        }
      }
      if (Math.sqrt(x * x + z * z) >= BOUNDARY) { path.push({t:t, x:x, y:y, z:z, bounced:bounced, boundary:true}); break; }
      if (bounced && Math.sqrt(vx * vx + vz * vz) < 0.4 && y <= BALL_R + 0.01) { path.push({t:t, x:x, y:y, z:z, bounced:bounced}); break; }
    }
    return path;
  }

  function resolveFlight(path, opts) {
    var dropped = {};
    for (var i = 1; i < path.length; i++) {
      var p = path[i];
      if (p.boundary) return {type:"boundary", runs:p.bounced ? 4 : 6, i:i, t:p.t, fielder:-1};
      var best = -1, bestSlack = 0;
      for (var f = 0; f < FIELDERS.length; f++) {
        if (dropped[f]) continue;
        var fl = FIELDERS[f], close = f <= 1;
        if (fl.name === "bowler" && p.t < 0.7) continue;
        var react = close ? 0.18 : 0.45;
        var range = (close ? 1.0 : 0.9) + Math.max(0, p.t - react) * (close ? 3.5 : 5.2);
        var dist = Math.sqrt((p.x - fl.x) * (p.x - fl.x) + (p.z - fl.z) * (p.z - fl.z));
        var slack = range - dist;
        if (slack >= 0 && p.y <= 2.5 && (best < 0 || slack > bestSlack)) { best = f; bestSlack = slack; }
      }
      if (best < 0) continue;
      if (!p.bounced) {
        if (p.t < 0.15) continue;
        if (Math.random() < (best <= 1 ? 0.6 : 0.82)) return {type:"caught", runs:0, i:i, t:p.t, fielder:best};
        dropped[best] = true;
        continue;
      }
      if (p.y > 1.4) continue;
      return {type:"fielded", runs:runsFor(p, opts), i:i, t:p.t, fielder:best, dropped:Object.keys(dropped).length > 0};
    }
    var lastIdx = path.length - 1;
    var bestF = 0, bd = 1e9;
    for (var n = 0; n < FIELDERS.length; n++) {
      var fn = FIELDERS[n];
      var q = Math.sqrt((path[lastIdx].x - fn.x) * (path[lastIdx].x - fn.x) + (path[lastIdx].z - fn.z) * (path[lastIdx].z - fn.z));
      if (q < bd) { bd = q; bestF = n; }
    }
    var tEnd = path[lastIdx].t + Math.max(0, bd - 1) / 5.2;
    return {type:"fielded", runs:runsFor({x:path[lastIdx].x, z:path[lastIdx].z, t:tEnd}, opts), i:lastIdx, t:tEnd, fielder:bestF, dropped:Object.keys(dropped).length > 0};
  }

  function runsFor(p, opts) {
    if (opts && opts.cls === "block") return 0;
    var earnedMap = {one:1, two:2, three:3};
    var earned = earnedMap[opts && opts.cls];
    if (earned) return p.t < 0.75 ? earned - 1 : earned;
    var w1 = Math.sqrt(p.x * p.x + (p.z - STUMP_Z) * (p.z - STUMP_Z));
    var w2 = Math.sqrt(p.x * p.x + (p.z + STUMP_Z) * (p.z + STUMP_Z));
    var wicket = Math.min(w1, w2);
    var total = p.t + 0.6 + wicket / 22;
    return total < 1.7 ? 0 : total < 3.2 ? 1 : total < 4.8 ? 2 : 3;
  }

  function strike(d, swing) {
    var j = judgeContact(d, swing);
    if (j.result === "miss") return j;
    var contact = deliveryPos(d, d.tContact);
    var angle = j.angle, v, el;
    if (j.result === "edge") {
      var inside = Math.random() < (d.line === "Leg" ? 0.7 : d.line === "Off" ? 0.2 : 0.45);
      if (inside && d.line !== "Off" && Math.random() < 0.3) { j.dragOn = true; return j; }
      angle = (inside ? -1 : 1) * rand(150, 177);
      v = rand(11, 22); el = rand(-3, 20);
      j.shot = inside ? "Inside edge" : "Outside edge";
    } else {
      var pw = POWER[j.cls];
      v = rand(pw.v[0], pw.v[1]); el = rand(pw.el[0], pw.el[1]);
      if (j.result === "good" && j.cls !== "block") {
        v *= j.cls === "six" ? 0.86 : 0.9;
        if (j.cls === "six") el += rand(2, 12);
        else if (Math.random() < 0.2) el += rand(8, 18);
      }
      angle += rand(-5, 5);
      j.shot = j.cls === "block" ? "Defensive block" : shotName(angle) + (j.cls === "six" ? " (lofted)" : "");
    }
    var a = angle * Math.PI / 180, e = el * Math.PI / 180;
    var vel = {x:Math.sin(a) * Math.cos(e) * v, y:Math.sin(e) * v, z:-Math.cos(a) * Math.cos(e) * v};
    j.path = simulateFlight(contact, vel);
    j.outcome = resolveFlight(j.path, {cls:j.cls});
    return j;
  }

  return {
    G:G, BALL_R:BALL_R, STUMP_Z:STUMP_Z, CONTACT_Z:CONTACT_Z, RELEASE_Z:RELEASE_Z,
    STUMP_HALF:STUMP_HALF, STUMP_H:STUMP_H, BOUNDARY:BOUNDARY, TIME_SCALE:TIME_SCALE,
    SWING_LEAD:SWING_LEAD, FIELDERS:FIELDERS, makeDelivery:makeDelivery, BOWL_TYPES:BOWL_TYPES,
    deliveryPos:deliveryPos, hitsStumps:hitsStumps, judgeContact:judgeContact,
    shotAngle:shotAngle, shotName:shotName, powerClass:powerClass,
    simulateFlight:simulateFlight, resolveFlight:resolveFlight, strike:strike,
    clamp:clamp, rand:rand
  };
})();
</script>

<script>
var THREE_URLS = [
  "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js",
  "https://unpkg.com/three@0.160.0/build/three.module.js",
  "https://cdnjs.cloudflare.com/ajax/libs/three.js/0.160.0/three.module.min.js"
];

function loadThreeWithFallback(idx, done) {
  if (window.THREE) { done(window.THREE); return; }
  if (idx >= THREE_URLS.length) { done(null); return; }
  showError("Loading the 3D engine... (source " + (idx + 1) + " of " + THREE_URLS.length + ")");
  var url = THREE_URLS[idx];
  var finished = false;
  var timer = setTimeout(function() {
    if (!finished) { finished = true; loadThreeWithFallback(idx + 1, done); }
  }, 15000);

  if (url.indexOf("three.module.js") !== -1) {
    import(url).then(function(mod) {
      if (finished) return;
      finished = true; clearTimeout(timer);
      done(mod);
    }).catch(function() {
      if (!finished) { finished = true; clearTimeout(timer); loadThreeWithFallback(idx + 1, done); }
    });
  } else {
    var s = document.createElement("script");
    s.src = url;
    s.onload = function() {
      if (finished) return;
      finished = true; clearTimeout(timer);
      done(window.THREE || null);
    };
    s.onerror = function() {
      if (!finished) { finished = true; clearTimeout(timer); loadThreeWithFallback(idx + 1, done); }
    };
    document.head.appendChild(s);
  }
}

loadThreeWithFallback(0, function(THREE) {
  if (!THREE) {
    showError("Could not download the 3D engine (Three.js).\nCheck this computer's internet connection, turn off ad blockers or VPN for this page, then reload.");
    gameStarted = true;
    return;
  }

  function $(id) { return document.getElementById(id); }
  var LAN_URL = __LAN_URL__;
  function V3(x, y, z) { return new THREE.Vector3(x, y, z); }

  var renderer;
  try {
    renderer = new THREE.WebGLRenderer({antialias:true});
  } catch (e) {
    showError("This browser cannot start 3D graphics (WebGL).\nIn Chrome: Settings > System > turn on 'Use graphics acceleration', then relaunch.\nAlso update Chrome, or try Microsoft Edge.");
    gameStarted = true;
    return;
  }

  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(window.innerWidth, window.innerHeight);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  document.body.insertBefore(renderer.domElement, document.body.firstChild);

  var scene = new THREE.Scene();
  scene.background = new THREE.Color(0x79c4ff);
  scene.fog = new THREE.Fog(0x79c4ff, 110, 260);
  var camera = new THREE.PerspectiveCamera(50, window.innerWidth / window.innerHeight, 0.1, 600);
  var HOME_POS = V3(0.35, 3.5, 17.4), HOME_LOOK = V3(0, 0.7, 0);
  camera.position.copy(HOME_POS);
  var look = HOME_LOOK.clone();

  window.addEventListener("resize", function() {
    camera.aspect = window.innerWidth / window.innerHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(window.innerWidth, window.innerHeight);
  });

  scene.add(new THREE.HemisphereLight(0xdcefff, 0x3d6b2f, 1.5));
  var sun = new THREE.DirectionalLight(0xfff2d0, 1.8);
  sun.position.set(25, 45, 20);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.camera.left = -30;
  sun.shadow.camera.right = 30;
  sun.shadow.camera.top = 30;
  sun.shadow.camera.bottom = -30;
  sun.shadow.camera.near = 1;
  sun.shadow.camera.far = 120;
  scene.add(sun);

  function mat(color, extra) {
    var cfg = {color:color, roughness:0.75};
    if (extra) {
      for (var k in extra) cfg[k] = extra[k];
    }
    return new THREE.MeshStandardMaterial(cfg);
  }
  function mesh(geo, material, x, y, z, parent, shadow) {
    var m = new THREE.Mesh(geo, material);
    m.position.set(x, y, z);
    m.castShadow = (shadow === undefined) ? true : shadow;
    (parent || scene).add(m);
    return m;
  }
  function box(w, h, d) { return new THREE.BoxGeometry(w, h, d); }
  function cyl(r1, r2, h, s) { return new THREE.CylinderGeometry(r1, r2, h, s || 12); }
  function ball3(r, s) { return new THREE.SphereGeometry(r, s || 16, s || 16); }

  var gc = document.createElement("canvas"); gc.width = gc.height = 1024;
  var g2 = gc.getContext("2d");
  for (var i = 0; i < 16; i++) { g2.fillStyle = i % 2 ? "#3f9b3a" : "#48ab42"; g2.fillRect(i * 64, 0, 64, 1024); }
  for (var j = 0; j < 9000; j++) { g2.fillStyle = "rgba(0,50,0,.12)"; g2.fillRect(Math.random() * 1024, Math.random() * 1024, 2, 4); }
  var grassTex = new THREE.CanvasTexture(gc);
  if (THREE.SRGBColorSpace) grassTex.colorSpace = THREE.SRGBColorSpace;
  var ground = mesh(new THREE.CircleGeometry(CK.BOUNDARY + 12, 80), mat(0xffffff, {map:grassTex, roughness:1}), 0, 0, 0, null, false);
  ground.rotation.x = -Math.PI / 2; ground.receiveShadow = true;

  var pitch = mesh(box(3.05, 0.02, 23), mat(0xcfae74, {roughness:1}), 0, 0, 0, null, false);
  pitch.receiveShadow = true;
  var white = mat(0xffffff);
  var sides = [-1, 1];
  for (var si = 0; si < sides.length; si++) {
    var s = sides[si];
    mesh(box(2.9, 0.006, 0.06), white, 0, 0.014, s * CK.STUMP_Z, null, false);
    mesh(box(3.05, 0.006, 0.06), white, 0, 0.014, s * 8.84, null, false);
    var creaseXs = [-1.32, 1.32];
    for (var xi = 0; xi < creaseXs.length; xi++) {
      mesh(box(0.06, 0.006, 2.4), white, creaseXs[xi], 0.014, s * 9.8, null, false);
    }
  }

  var rope = mesh(new THREE.TorusGeometry(CK.BOUNDARY, 0.18, 8, 160), white, 0, 0.18, 0, null, false);
  rope.rotation.x = Math.PI / 2;
  var adColors = [0xe53935, 0x1e88e5, 0xfdd835, 0x8e24aa, 0xfb8c00];
  for (var ai = 0; ai < 72; ai++) {
    var ang = ai / 72 * Math.PI * 2, rad = CK.BOUNDARY + 4;
    var bMesh = mesh(box(4.6, 1.1, 0.3), mat(adColors[ai % 5]), Math.sin(ang) * rad, 0.55, Math.cos(ang) * rad, null, false);
    bMesh.rotation.y = ang;
  }
  for (var tier = 0; tier < 6; tier++) {
    var tr = CK.BOUNDARY + 12 + tier * 2.6;
    mesh(new THREE.CylinderGeometry(tr, tr, 1.7, 96, 1, true), mat(tier % 2 ? 0x56627e : 0x6b7897, {side:THREE.DoubleSide}), 0, 0.85 + tier * 1.7, 0, null, false);
  }
  var crowdCount = 4200, crowd = new THREE.InstancedMesh(box(0.55, 0.8, 0.4), new THREE.MeshLambertMaterial(), crowdCount);
  var dummy = new THREE.Object3D(), tint = new THREE.Color();
  var crowdSeats = [];
  for (var ci = 0; ci < crowdCount; ci++) {
    var cTier = ci % 6, ca = Math.random() * Math.PI * 2, cr = CK.BOUNDARY + 11.4 + cTier * 2.6;
    crowdSeats.push({x:Math.sin(ca) * cr, y:2.1 + cTier * 1.7, z:Math.cos(ca) * cr, a:ca, p:Math.random() * 7});
    tint.setHSL(Math.random(), 0.75, 0.6); crowd.setColorAt(ci, tint);
  }
  function updateCrowd(time, excited) {
    for (var k = 0; k < crowdCount; k++) {
      var seat = crowdSeats[k];
      dummy.position.set(seat.x, seat.y + (excited ? Math.abs(Math.sin(time * 9 + seat.p)) * 0.5 : 0), seat.z);
      dummy.rotation.y = seat.a; dummy.updateMatrix(); crowd.setMatrixAt(k, dummy.matrix);
    }
    crowd.instanceMatrix.needsUpdate = true;
  }
  updateCrowd(0, false); scene.add(crowd);
  var lights = [[-58,-58],[58,-58],[-58,58],[58,58]];
  for (var li = 0; li < lights.length; li++) {
    var lx = lights[li][0], lz = lights[li][1];
    mesh(cyl(0.4, 0.7, 30), mat(0xbfc6d6), lx, 15, lz, null, false);
    var head = mesh(box(8, 4, 0.8), mat(0xffffee, {emissive:0xffffcc, emissiveIntensity:0.7}), lx, 31, lz, null, false);
    head.lookAt(0, 0, 0);
  }
  mesh(box(13, 6.5, 0.4), mat(0xf4f4f4), 0, 3.3, -(CK.BOUNDARY + 8), null, false);

  var wood = mat(0xf2d79b);
  function makeWicket(z) {
    var parts = [];
    var stumpXs = [-0.095, 0, 0.095];
    for (var i = 0; i < stumpXs.length; i++) {
      var sx = stumpXs[i];
      var pivot = new THREE.Group(); pivot.position.set(sx, 0, z); scene.add(pivot);
      mesh(cyl(0.02, 0.02, 0.71), wood, 0, 0.355, 0, pivot);
      parts.push({o:pivot, home:V3(sx, 0, z)});
    }
    var bailXs = [-0.048, 0.048];
    for (var bi = 0; bi < bailXs.length; bi++) {
      var bx = bailXs[bi];
      var bail = mesh(box(0.1, 0.025, 0.025), mat(0xff7043), bx, 0.725, z);
      parts.push({o:bail, home:V3(bx, 0.725, z), bail:true});
    }
    return parts;
  }
  var batWicket = makeWicket(CK.STUMP_Z);
  makeWicket(-CK.STUMP_Z);
  var stumpBlast = null;
  function resetStumps() {
    stumpBlast = null;
    for (var i = 0; i < batWicket.length; i++) {
      batWicket[i].o.position.copy(batWicket[i].home);
      batWicket[i].o.rotation.set(0, 0, 0);
    }
  }
  function blastStumps(ballX) {
    var arr = [];
    for (var i = 0; i < batWicket.length; i++) {
      var p = batWicket[i];
      arr.push({
        p:p,
        v:p.bail ? V3(CK.rand(-1.5, 1.5), CK.rand(2.5, 4.5), CK.rand(1, 3)) : V3(0, 0, 0),
        lean:p.bail ? 0 : (Math.abs(p.home.x - ballX) < 0.08 ? 1.35 : CK.rand(0.15, 0.55)),
        side:(p.home.x - ballX) >= 0 ? 1 : -1
      });
    }
    stumpBlast = {t:0, parts:arr};
  }
  function updateStumps(dt) {
    if (!stumpBlast) return;
    stumpBlast.t += dt;
    for (var i = 0; i < stumpBlast.parts.length; i++) {
      var st = stumpBlast.parts[i];
      var o = st.p.o;
      if (st.p.bail) {
        if (o.position.y > 0.03) {
          st.v.y -= CK.G * dt; o.position.addScaledVector(st.v, dt);
          o.rotation.x += 12 * dt; o.rotation.z += 9 * dt;
        } else o.position.y = 0.025;
      } else {
        var k = Math.min(1, stumpBlast.t * 4);
        o.rotation.x = st.lean * k; o.rotation.z = -st.side * st.lean * 0.4 * k;
      }
    }
  }

  var skin = mat(0xf0b48a);
  function makePlayer(shirt, pants) {
    var g = new THREE.Group(), body = mat(shirt), legMat = mat(pants);
    function limb(x, y, len, w, m) {
      var p = new THREE.Group(); p.position.set(x, y, 0); g.add(p);
      mesh(cyl(w, w * 0.8, len), m, 0, -len / 2, 0, p);
      return p;
    }
    var legL = limb(-0.13, 0.85, 0.85, 0.095, legMat), legR = limb(0.13, 0.85, 0.85, 0.095, legMat);
    mesh(cyl(0.24, 0.19, 0.65), body, 0, 1.17, 0, g);
    mesh(ball3(0.19), skin, 0, 1.7, 0, g);
    mesh(new THREE.SphereGeometry(0.205, 16, 8, 0, Math.PI * 2, 0, Math.PI / 2), body, 0, 1.73, 0, g);
    var armL = limb(-0.3, 1.43, 0.65, 0.065, skin), armR = limb(0.3, 1.43, 0.65, 0.065, skin);
    scene.add(g);
    return {g:g, legL:legL, legR:legR, armL:armL, armR:armR, body:body, legMat:legMat};
  }
  var fielders = [];
  var bowlerIdx = 0;
  for (var fi = 0; fi < CK.FIELDERS.length; fi++) {
    var fd = CK.FIELDERS[fi];
    if (fd.name === "bowler") bowlerIdx = fi;
    var fp = makePlayer(fd.name === "keeper" ? 0x00897b : 0xd84343, 0xf5f5f5);
    fp.g.position.set(fd.x, 0, fd.z);
    fp.g.lookAt(0, 0, 9);
    if (fd.name === "keeper") fp.g.scale.set(0.85, 0.65, 0.85);
    if (fd.name === "keeper" || fd.name === "slip") {
      fp.g.traverse(function(o) {
        if (o.isMesh) {
          o.material = o.material.clone();
          o.material.transparent = true;
          o.material.opacity = 0.35;
          o.castShadow = false;
        }
      });
    }
    fielders.push(fp);
  }
  var bowler = fielders[bowlerIdx];
  var umpire = makePlayer(0x222831, 0x222831); umpire.g.position.set(-1.1, 0, -11.8);

  var batter = makePlayer(0x1565c0, 0x1565c0);
  batter.g.position.set(-0.62, 0, 9.05);
  batter.g.rotation.y = Math.PI / 2;
  var helmet = mesh(ball3(0.22), mat(0x0d47a1, {metalness:0.3}), 0, 1.75, 0, batter.g);

  var bat = new THREE.Group();
  bat.position.set(-0.2, 1.05, 9.0);
  mesh(cyl(0.025, 0.025, 0.3), mat(0x222222), 0, -0.05, 0, bat);
  mesh(box(0.11, 0.62, 0.05), mat(0xe0b672), 0, -0.5, 0, bat);
  mesh(box(0.07, 0.15, 0.052), mat(0x1e88e5), 0, -0.34, 0, bat);
  mesh(ball3(0.065), mat(0xffffff), 0, 0.02, 0, bat);
  scene.add(bat);

  var restQ = new THREE.Quaternion().setFromEuler(new THREE.Euler(-0.35, 0, 0.15));
  var phoneQ = new THREE.Quaternion();

  var S = {phase:"idle", runup:1.7, runStart:-17.5, t:0, d:null, release:0, pending:null, swung:false, judge:null, flight:null, ft:0, hold:0};
  var score = {runs:0, wkts:0, balls:0, last:"-", over:[], done:false, target:0, maxBalls:30, bats:[], cur:[0, 1], str:0, next:2, bstats:[], result:""};

  /* ---------------- TEAMS ----------------
     Each team: 11 batters in batting order. The last five are the bowlers (fast, off spin, medium swing, leg spin, fast). */
  function mkTeam(name, short, css, css2, names) {
    var types = ["fast", "offspin", "medium", "legspin", "fast"], bowl = [];
    for (var i = 0; i < 5; i++) bowl.push({n:names[10 - i], t:types[i]});
    return {name:name, short:short, css:css, css2:css2, c1:parseInt(css.slice(1), 16), c2:parseInt(css2.slice(1), 16), bat:names, bowl:bowl};
  }
  var TEAMS = [
    mkTeam("Pakistan", "PAK", "#0b7a3b", "#ffffff", ["A. Malik","F. Zaman","H. Qureshi","S. Ahmed","I. Baig","M. Rauf","Z. Nawaz","T. Hussain","O. Mir","Y. Raza","K. Shah"]),
    mkTeam("India", "IND", "#1f6fe0", "#0d2a66", ["R. Sharma","S. Gill","V. Kohli","K. Rahul","S. Iyer","H. Pandya","R. Jadeja","K. Yadav","M. Shami","J. Bumrah","R. Ashwin"]),
    mkTeam("Australia", "AUS", "#f2c200", "#1b5e20", ["D. Warner","T. Head","S. Smith","M. Labuschagne","G. Maxwell","J. Inglis","M. Marsh","P. Cummins","A. Zampa","M. Starc","J. Hazlewood"]),
    mkTeam("England", "ENG", "#e8ecf5", "#1a2a6c", ["J. Roy","P. Salt","J. Root","H. Brook","B. Stokes","J. Buttler","M. Ali","S. Curran","A. Rashid","M. Wood","J. Archer"]),
    mkTeam("South Africa", "RSA", "#2fa84f", "#f2b705", ["Q. de Kock","T. Bavuma","R. Rossouw","A. Markram","H. Klaasen","D. Miller","M. Jansen","K. Maharaj","T. Shamsi","K. Rabada","A. Nortje"]),
    mkTeam("New Zealand", "NZL", "#222831", "#9e9e9e", ["F. Allen","D. Conway","K. Williamson","D. Mitchell","G. Phillips","M. Chapman","M. Santner","I. Sodhi","L. Ferguson","T. Boult","M. Henry"]),
    mkTeam("West Indies", "WIN", "#8c1d40", "#f2c200", ["B. King","K. Mayers","S. Hope","N. Pooran","R. Powell","J. Holder","A. Russell","R. Shepherd","A. Hosein","G. Motie","O. Thomas"]),
    mkTeam("Sri Lanka", "SRI", "#1fa7c9", "#0d3b66", ["P. Nissanka","K. Mendis","C. Asalanka","D. de Silva","W. Hasaranga","D. Shanaka","C. Karunaratne","M. Theekshana","D. Wellalage","L. Kumara","M. Pathirana"])
  ];
  var sel = {bat:0, bowl:1, overs:5};
  try { var sv = JSON.parse(localStorage.getItem("cricketSel") || "null"); if (sv && TEAMS[sv.bat] && TEAMS[sv.bowl] && sv.bat !== sv.bowl) { sel.bat = sv.bat; sel.bowl = sv.bowl; sel.overs = [2, 5, 10].indexOf(sv.overs) >= 0 ? sv.overs : 5; } } catch (e) {}
  var menuOpen = true, finalOpen = false;


  var lastOri = 0, swingAnim = null, shotMotion = null, mapShot = null;
  /* BODY POSE per shot. x / z: how far the batter moves (x + = off side, z - = toward the bowler).
     turn: chest turn (- opens toward the bowler / leg side). lean: forward lean.
     front / back: leg swing in radians (+ = toward the bowler), so front = how far the front foot steps out.
     up: how much the arms rise with power. reach / sweep: hands forward / sideways. */
  var SHOT_PROFILES = {
    "Straight drive": {x:0.05, z:-0.45, turn:-0.7, lean:0.18, front:0.62, back:-0.10, up:1.0, reach:-0.25, sweep:0.0},
    "Cover drive":    {x:0.30, z:-0.40, turn:-0.5, lean:0.18, front:0.55, back:-0.10, up:1.0, reach:-0.20, sweep:0.15},
    "Cut":            {x:0.35, z:0.22,  turn:0.35, lean:0.05, front:-0.15,back:-0.45, up:0.45,reach:0.0,   sweep:0.35},
    "Pull":           {x:-0.15,z:0.25,  turn:-1.5, lean:-0.10,front:-0.10,back:-0.40, up:0.5, reach:0.05,  sweep:-0.4},
    "Leg glance":     {x:-0.28,z:-0.22, turn:-1.0, lean:0.12, front:0.40, back:-0.05, up:0.25,reach:-0.10, sweep:-0.3},
    "Defensive block":{x:0.03, z:-0.22, turn:-0.15,lean:0.12, front:0.40, back:0.0,   up:0.0, reach:-0.15, sweep:0.0},
    "Inside edge":    {x:-0.05,z:-0.05,turn:-0.2, lean:0.05, front:0.10, back:0.0,   up:0.0, reach:0.0,   sweep:0.0},
    "Outside edge":   {x:0.05, z:-0.05,turn:-0.1, lean:0.05, front:0.10, back:0.0,   up:0.0, reach:0.0,   sweep:0.0}
  };
  /* BAT SWING per shot: tip direction at contact (c) and at the finish (f). Backlift is shared. */
  var BAT_POSES = {
    "Straight drive": {c:[0, -1, -0.3],      f:[-0.15, 0.8, -0.6]},   // straight down the line, finish high over the front shoulder
    "Cover drive":    {c:[0.45, -0.9, -0.3], f:[0.95, 0.35, -0.2]},   // angled to off side, finish high and across
    "Cut":            {c:[1, -0.15, 0.15],   f:[0.7, 0.15, 0.9]},     // flat horizontal slash to the off side, behind square
    "Pull":           {c:[-0.9, -0.1, -0.35],f:[-0.45, 0.2, 0.95]},   // flat horizontal swing across to the leg side
    "Leg glance":     {c:[-0.35, -0.95, -0.2],f:[-0.9, -0.35, 0.3]},  // bat face turned to leg, small flick
    "Defensive block":{c:[0, -1, -0.35],     f:[0, -1, -0.35]},       // bat stays down, no follow-through
    "Edge":           {c:[0.1, -1, -0.2],    f:[0.1, -1, -0.2]}
  };
  var BACKLIFT = [0.05, 0.75, 0.65];
  function batPoseFor(name) {
    var key = "Edge";
    if (name) {
      if (name.indexOf("Edge") === -1 && name.indexOf("edge") === -1) {
        for (var k in BAT_POSES) if (name.indexOf(k) !== -1) key = k;
      }
    }
    var pose = BAT_POSES[key], f = pose.f.slice();
    if (name && name.indexOf("lofted") !== -1) { f[1] += 0.7; f[2] -= 0.25; }   // lofted shots finish higher
    function q(v) { return new THREE.Quaternion().setFromUnitVectors(V3(0, -1, 0), V3(v[0], v[1], v[2]).normalize()); }
    return {back:q(BACKLIFT), contact:q(pose.c), finish:q(f)};
  }

  function shotProfile(name) {
    var base = SHOT_PROFILES["Outside edge"];
    if (name) {
      var keys = ["Cover drive", "Straight drive", "Pull", "Cut", "Leg glance", "Defensive block", "Inside edge", "Outside edge"];
      for (var i = 0; i < keys.length; i++) if (name.indexOf(keys[i]) !== -1) { base = SHOT_PROFILES[keys[i]]; break; }
    }
    var pr = {}; for (var k in base) pr[k] = base[k];
    if (name && name.indexOf("lofted") !== -1) { pr.up *= 1.4; pr.front *= 1.2; pr.z *= 1.2; }   // lofted: bigger stride, arms higher
    return pr;
  }
  function smooth01(v) { v = CK.clamp(v, 0, 1); return v * v * (3 - 2 * v); }

  var ball = mesh(ball3(CK.BALL_R * 1.8), mat(0xc62828, {emissive:0x550000}), 0, -5, 0);
  var shadow = mesh(new THREE.CircleGeometry(0.13, 20), new THREE.MeshBasicMaterial({color:0x000000, transparent:true, opacity:0.4}), 0, -5, 0, null, false);
  shadow.rotation.x = -Math.PI / 2;
  var trailPts = [];
  for (var tp = 0; tp < 24; tp++) trailPts.push(V3(0, -5, 0));
  var trailGeo = new THREE.BufferGeometry().setFromPoints(trailPts);
  var trail = new THREE.Line(trailGeo, new THREE.LineBasicMaterial({color:0xffffff, transparent:true, opacity:0.65}));
  trail.frustumCulled = false; scene.add(trail);
  var bounceMark = mesh(new THREE.RingGeometry(0.12, 0.17, 24), new THREE.MeshBasicMaterial({color:0xffffff, transparent:true, opacity:0}), 0, 0.025, 0, null, false);
  bounceMark.rotation.x = -Math.PI / 2;

  function placeBall(p, resetTrail) {
    ball.position.set(p.x, p.y, p.z);
    shadow.position.set(p.x, 0.022, p.z);
    if (resetTrail) {
      for (var i = 0; i < trailPts.length; i++) trailPts[i].copy(ball.position);
    } else {
      for (var j = trailPts.length - 1; j > 0; j--) trailPts[j].copy(trailPts[j - 1]);
      trailPts[0].copy(ball.position);
    }
    trailGeo.setFromPoints(trailPts);
  }

  var audio = null;
  function unlockAudio() {
    var AC = window.AudioContext || window.webkitAudioContext;
    if (AC) {
      audio = audio || new AC();
      if (audio.resume) audio.resume();
    }
  }
  window.addEventListener("pointerdown", unlockAudio);
  window.addEventListener("keydown", unlockAudio);

  function noise(dur, freq, vol) {
    if (!audio) return;
    var n = Math.floor(audio.sampleRate * dur);
    var buf = audio.createBuffer(1, n, audio.sampleRate);
    var data = buf.getChannelData(0);
    for (var i = 0; i < n; i++) data[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / n, 2);
    var src = audio.createBufferSource(), filt = audio.createBiquadFilter(), gain = audio.createGain();
    src.buffer = buf; filt.type = "bandpass"; filt.frequency.value = freq; gain.gain.value = vol;
    src.connect(filt); filt.connect(gain); gain.connect(audio.destination); src.start();
  }

  function now() { return performance.now() / 1000; }

  /* Arrow on the right of the screen: which way the ball moves (right = off side, left = leg side). */
  function showMove(d) {
    var tAfter = (CK.STUMP_Z - d.bounceZ) / d.vz2;
    var air = 0.5 * d.ax * d.t1 * d.t1, off = d.turn * tAfter;
    var spin = d.type === "offspin" || d.type === "legspin";
    var main = spin ? off : (Math.abs(air) >= Math.abs(off) ? air : off);
    var inAir = !spin && Math.abs(air) >= Math.abs(off);
    var dir = main > 0 ? 1 : -1, mag = Math.abs(main), straight = mag < 0.07;
    var col = straight ? "#bdbdbd" : spin ? "#ffb74d" : inAir ? "#4dd0e1" : "#aed581";
    var len = Math.round(18 + 62 * CK.clamp(mag / 0.5, 0, 1));
    var svg = '<line x1="12" y1="46" x2="178" y2="46" stroke="rgba(255,255,255,.25)" stroke-width="2"/>' +
      '<text x="10" y="62" fill="#fff" opacity=".7" font-size="11" font-weight="700">LEG</text>' +
      '<text x="180" y="62" fill="#fff" opacity=".7" font-size="11" font-weight="700" text-anchor="end">OFF</text>';
    if (straight) svg += '<circle cx="95" cy="26" r="8" fill="' + col + '"/>';
    else {
      var x1 = 95 - dir * len / 2, x2 = 95 + dir * len / 2;
      svg += '<line x1="' + x1 + '" y1="26" x2="' + x2 + '" y2="26" stroke="' + col + '" stroke-width="9" stroke-linecap="round"/>' +
        '<polygon points="' + (x2 + dir * 16) + ',26 ' + x2 + ',10 ' + x2 + ',42" fill="' + col + '"/>';
    }
    $("mvSvg").innerHTML = svg;
    $("mvKind").textContent = d.kind.toUpperCase(); $("mvKind").style.color = col;
    $("mvSpd").textContent = d.kmh + " km/h \u00B7 " + d.pace;
    $("mvTxt").textContent = straight ? "Straight on" : (inAir ? "Swings in the air " : "Turns off the pitch ") + "to the " + (dir > 0 ? "OFF" : "LEG") + " side";
    $("moveTag").className = "panel show";
  }
  function curBowlerIdx() { return Math.floor(score.balls / 6) % 5; }
  function ovText(b) { return Math.floor(b / 6) + "." + (b % 6); }
  function batLine(i, strike) {
    var b = score.bats[score.cur[i]];
    if (!b) return "";
    return '<span class="st">' + (strike ? "\u25B6 " : "\u00A0\u00A0 ") + '</span><b>' + b.n + '</b><span class="fg">' + b.r + ' (' + b.b + ')</span>';
  }
  function renderBoard() {
    var bt = TEAMS[sel.bat], bw = TEAMS[sel.bowl];
    $("tmn").textContent = bt.short; $("tmc").style.background = bt.css;
    $("score").textContent = score.runs + " / " + score.wkts;
    $("overs").textContent = ovText(score.balls) + " / " + (score.maxBalls / 6) + " ov";
    $("b1").innerHTML = batLine(0, score.str === 0);
    $("b2").innerHTML = batLine(1, score.str === 1);
    var need = score.target - score.runs, left = score.maxBalls - score.balls;
    $("chase").textContent = score.done ? "" : bw.short + " set a target of " + score.target + "  \u00B7  need " + Math.max(0, need) + " off " + left;
    var st = score.bstats[curBowlerIdx()];
    if (st) {
      $("bw1").innerHTML = '<b>' + st.n + '</b><span class="fg">' + st.runs + '-' + st.w + ' (' + ovText(st.balls) + ')</span>';
      $("bw2").textContent = bw.short + " \u00B7 " + CK.BOWL_TYPES[st.t].label;
    }
    $("last").textContent = score.last;
    var container = $("thisover");
    while (container.firstChild) container.removeChild(container.firstChild);
    for (var i = 0; i < score.over.length; i++) {
      var v = score.over[i];
      var c = document.createElement("div");
      c.className = "chip " + (v === 4 ? "b4" : v === 6 ? "b6" : v === "W" ? "W" : "");
      c.textContent = v === 0 ? "\u2022" : v;
      container.appendChild(c);
    }
  }
  function banner(big, sub, color) {
    $("big").textContent = big; $("sub").textContent = sub || "";
    $("banner").style.color = color || "#fff";
    $("banner").className = "show";
  }
  function hideBanner() { $("banner").className = ""; }
  function canBowl() { return S.phase === "idle"; }
  function sendState() {
    var bt = TEAMS[sel.bat], bw = TEAMS[sel.bowl];
    send({type:"state", canBowl:canBowl(), runs:score.runs, wkts:score.wkts, balls:score.balls, last:score.last, done:score.done,
      mode:menuOpen ? "menu" : finalOpen ? "final" : "play", bat:bt.short, batName:bt.name, bowl:bw.short, bowlName:bw.name, overs:sel.overs,
      res:score.result, target:score.target, who:finalOpen ? $("fRes").textContent : "", sub:finalOpen ? $("fSub").textContent : ""});
    $("bowlBtn").disabled = !canBowl();
    $("bowlBtn").textContent = menuOpen ? "START (B)" : score.done ? "NEW MATCH (B)" : "BOWL (B)";
  }

  /* ---------- menu ---------- */
  function saveSel() { try { localStorage.setItem("cricketSel", JSON.stringify(sel)); } catch (e) {} }
  function teamCard(i, which) {
    var t = TEAMS[i], d = document.createElement("div");
    d.className = "tc" + (sel[which] === i ? " on" : "");
    d.innerHTML = '<i style="background:' + t.css + '"></i><b>' + t.short + '</b><span>' + t.name + '</span>';
    d.onclick = function() { pickTeam(which, i); };
    return d;
  }
  function pickTeam(which, i) {
    sel[which] = i;
    if (sel.bat === sel.bowl) { if (which === "bat") sel.bowl = (i + 1) % TEAMS.length; else sel.bat = (i + 1) % TEAMS.length; }
    buildMenu();
  }
  function buildMenu() {
    var a = $("mTeams"), b = $("mOpp"), i;
    while (a.firstChild) a.removeChild(a.firstChild);
    while (b.firstChild) b.removeChild(b.firstChild);
    for (i = 0; i < TEAMS.length; i++) { a.appendChild(teamCard(i, "bat")); b.appendChild(teamCard(i, "bowl")); }
    var opp = TEAMS[sel.bowl], parts = [];
    for (i = 0; i < opp.bowl.length; i++) parts.push(opp.bowl[i].n + " <b>" + CK.BOWL_TYPES[opp.bowl[i].t].label + "</b>");
    $("mAttack").innerHTML = opp.name + " attack: " + parts.join(" &middot; ");
    var o = $("mOvers"); while (o.firstChild) o.removeChild(o.firstChild);
    [2, 5, 10].forEach(function(n) {
      var btn = document.createElement("button"); btn.textContent = n + " overs"; btn.className = n === sel.overs ? "on" : "";
      btn.onclick = function() { sel.overs = n; buildMenu(); }; o.appendChild(btn);
    });
    recolor(); sendState();
  }
  function recolor() {
    var bt = TEAMS[sel.bat], bw = TEAMS[sel.bowl];
    batter.body.color.setHex(bt.c1); batter.legMat.color.setHex(bt.c2); helmet.material.color.setHex(bt.c2);
    for (var i = 0; i < fielders.length; i++) {
      if (CK.FIELDERS[i].name === "keeper") continue;
      fielders[i].body.color.setHex(bw.c1); fielders[i].legMat.color.setHex(bw.c2);
    }
  }
  function menuAction(m) {
    var n = TEAMS.length;
    if (m.a === "menu") showMenu();
    else if (m.a === "start") startMatch();
    else if (!menuOpen) return;
    else if (m.a === "bat+") pickTeam("bat", (sel.bat + 1) % n);
    else if (m.a === "bat-") pickTeam("bat", (sel.bat + n - 1) % n);
    else if (m.a === "opp+") pickTeam("bowl", (sel.bowl + 1) % n);
    else if (m.a === "opp-") pickTeam("bowl", (sel.bowl + n - 1) % n);
    else if (m.a === "overs" && [2, 5, 10].indexOf(m.v) >= 0) { sel.overs = m.v; buildMenu(); }
  }
  function forceIdle() {
    S.phase = "idle"; S.flight = null; S.pending = null; S.judge = null; S.swung = false; shotMotion = null; mapShot = null;
    hideBanner(); placeBall({x:0, y:-5, z:0}, true); $("moveTag").className = "panel";
  }
  function showMenu() {
    forceIdle();
    finalOpen = false; $("final").className = ""; menuOpen = true; $("menu").className = "show"; buildMenu(); sendState();
  }
  function startMatch() {
    forceIdle();
    saveSel(); menuOpen = false; finalOpen = false; $("menu").className = ""; $("final").className = "";
    var bt = TEAMS[sel.bat], bw = TEAMS[sel.bowl];
    score.runs = 0; score.wkts = 0; score.balls = 0; score.last = "-"; score.over = []; score.done = false; score.result = "";
    score.maxBalls = sel.overs * 6;
    score.target = Math.round(sel.overs * CK.rand(6.4, 8.6)) + 1;
    score.bats = bt.bat.map(function(n) { return {n:n, r:0, b:0, out:false, how:""}; });
    score.cur = [0, 1]; score.str = 0; score.next = 2;
    score.bstats = bw.bowl.map(function(x) { return {n:x.n, t:x.t, balls:0, runs:0, w:0}; });
    recolor();
    $("delivery").textContent = "-"; $("speed").textContent = "- km/h"; $("timing").textContent = "-";
    resetStumps(); resetField(); hideBanner(); renderBoard(); sendState();
  }
  function showFinal() {
    var bt = TEAMS[sel.bat], bw = TEAMS[sel.bowl], i;
    var res = score.result;
    $("fWho").textContent = bt.name.toUpperCase() + " v " + bw.name.toUpperCase();
    $("fRes").textContent = res === "win" ? "YOU WIN!" : res === "tie" ? "MATCH TIED" : "YOU LOSE";
    $("fRes").style.color = res === "win" ? "#69f0ae" : res === "tie" ? "#ffd54a" : "#ff5252";
    $("fSub").textContent = bt.short + " " + score.runs + "/" + score.wkts + " (" + ovText(score.balls) + " ov)  \u00B7  target " + score.target +
      (res === "win" ? "  \u00B7  won by " + (10 - score.wkts) + " wickets" : res === "loss" ? "  \u00B7  lost by " + (score.target - 1 - score.runs) + " runs" : "");
    var fb = $("fBat"), fw = $("fBowl");
    fb.innerHTML = ""; fw.innerHTML = "";
    for (i = 0; i < score.bats.length; i++) {
      var b = score.bats[i]; if (!b.b && !b.out && i > score.next - 1) continue;
      fb.innerHTML += "<div><span>" + b.n + (b.out ? " <small style='opacity:.6'>" + b.how + "</small>" : " <small style='opacity:.6'>not out</small>") + "</span><b>" + b.r + " (" + b.b + ")</b></div>";
    }
    for (i = 0; i < score.bstats.length; i++) {
      var w = score.bstats[i]; if (!w.balls) continue;
      fw.innerHTML += "<div><span>" + w.n + " <small style='opacity:.6'>" + CK.BOWL_TYPES[w.t].label + "</small></span><b>" + ovText(w.balls) + " ov  " + w.runs + "/" + w.w + "</b></div>";
    }
    finalOpen = true; $("final").className = "show"; sendState();
  }
  function resetField() {
    for (var i = 0; i < CK.FIELDERS.length; i++) {
      var f = CK.FIELDERS[i], p = fielders[i];
      p.g.position.set(f.x, 0, f.z); p.g.lookAt(0, 0, 9);
      p.legL.rotation.x = p.legR.rotation.x = p.armL.rotation.x = p.armR.rotation.x = 0;
    }
  }
  function bowl() {
    if (!canBowl()) return;
    if (menuOpen || finalOpen) { startMatch(); return; }
    if (score.done) { showMenu(); return; }
    if (score.balls % 6 === 0) score.over = [];
    var cb = score.bstats[curBowlerIdx()];
    S.d = CK.makeDelivery(cb.t);
    S.runup = cb.t === "fast" ? 1.7 : cb.t === "medium" ? 1.4 : 1.0;
    S.runStart = cb.t === "fast" ? -17.5 : cb.t === "medium" ? -15.5 : -13.5;
    S.phase = "runup"; S.t = 0; S.pending = null; S.swung = false; S.judge = null; S.flight = null; S.ft = 0;
    shotMotion = null; mapShot = null;
    resetStumps(); resetField(); hideBanner(); renderBoard(); sendState();
    placeBall({x:0, y:-5, z:0}, true);
    $("delivery").textContent = S.d.kind + " \u00B7 " + S.d.line + " \u00B7 " + S.d.length;
    $("speed").textContent = S.d.kmh + " km/h";
    $("timing").textContent = "-";
    showMove(S.d);
  }

  var tvLatency = 0;
  function latencyOf(v) { return CK.clamp(Number(v) || 0, 0, 0.2); }

  function swingStart(id, phoneLat) {
    if (S.phase !== "flight" || S.swung || S.pending) return;
    var comp = Math.min(0.25, latencyOf(phoneLat) + tvLatency);
    var when = now() - comp;
    var ideal = S.release + S.d.tContact / CK.TIME_SCALE;
    var dt = when + CK.SWING_LEAD - ideal;
    if (dt < -0.36) return;
    S.pending = {id:id, dt:dt, expires:now() + 0.5};
  }

  function startShot(name, peak) {
    var power = CK.clamp((peak - 12) / 32, 0, 1);               // 0 = defensive tap, 1 = full power
    shotMotion = {name:name, t:0, profile:shotProfile(name), power:power, pose:batPoseFor(name)};
    $("shotName").textContent = String(name).toUpperCase();
    $("shotTag").className = "panel show";
  }

  function swingData(m) {
    function num(v, a, b) {
      var n = Number(v);
      return CK.clamp(isFinite(n) ? n : 0, a, b);
    }
    var swing = {peak:num(m.peak, 0, 200), yaw:num(m.yaw, -180, 180), roll:num(m.roll, -180, 180)};
    swingAnim = {t:0, angle:CK.shotAngle(swing.yaw, swing.roll, 0), loft:CK.powerClass(swing.peak) === "six"};
    noise(0.18, 700, 0.15);
    if (!S.pending && !S.swung) swingStart(m.id, (Number(m.lat) || 0) + 0.12);
    if (!S.pending || S.pending.id !== m.id || S.phase !== "flight") return;
    swing.dt = S.pending.dt;
    S.pending = null; S.swung = true;
    var j = CK.strike(S.d, swing);
    S.judge = j;
    $("timing").textContent = j.timing + " (" + (j.dt >= 0 ? "+" : "") + Math.round(j.dt * 1000) + " ms)";
    if (j.result === "miss") { startShot(j.cls === "block" ? "Defensive block" : CK.shotName(j.angle), swing.peak); return; }
    if (j.dragOn) {
      noise(0.07, 2400, 0.8); blastStumps(-0.05); placeBall({x:-0.05, y:0.35, z:CK.STUMP_Z}, false);
      finish({wicket:true, big:"BOWLED!", sub:"Inside edge onto the stumps", last:"Bowled (inside edge)", kind:"bowled"});
      return;
    }
    S.flight = j; S.phase = "hit"; S.ft = 0;
    startShot(j.shot, swing.peak);
    mapShot = {path:j.path, upto:0, color:"#ffd54a"};
    swingAnim.shot = j.shot;
    placeBall(j.path[0], true);
    var hard = j.result === "edge" ? 0.4 : j.cls === "block" ? 0.35 : 1;
    noise(0.09, j.result === "edge" ? 3500 : 1300, hard);
    send({type:"impact", kind:j.result === "edge" ? "edge" : "hit", power:j.cls});
    $("last").textContent = j.shot;
  }

  function finish(r) {
    S.phase = "result"; S.hold = 2.8;
    $("moveTag").className = "panel";
    var bi = curBowlerIdx(), bw = score.bstats[bi], bt = score.bats[score.cur[score.str]];
    var runs = r.wicket ? 0 : (r.runs || 0);
    score.balls++; bt.b++; bw.balls++;
    if (r.wicket) {
      score.wkts++; bw.w++; score.over.push("W"); bt.out = true;
      bt.how = r.kind === "caught" ? "c " + (r.who || "fielder") + " b " + bw.n : "b " + bw.n;
      if (score.wkts < 10 && score.next < score.bats.length) score.cur[score.str] = score.next++;
    } else {
      score.runs += runs; bt.r += runs; bw.runs += runs; score.over.push(runs);
      if (runs % 2 === 1) score.str ^= 1;
    }
    if (score.balls % 6 === 0) score.str ^= 1;
    score.last = r.last;
    var sub = r.sub, end = "";
    if (score.runs >= score.target) { end = "win"; sub = "TARGET CHASED!"; }
    else if (score.wkts >= 10 || score.balls >= score.maxBalls) { end = score.runs === score.target - 1 ? "tie" : "loss"; sub = score.wkts >= 10 ? "ALL OUT for " + score.runs : "OVERS COMPLETE - " + score.runs + "/" + score.wkts; }
    if (end) { score.done = true; score.result = end; S.hold = 4; }
    var color = r.wicket ? "#ff5252" : runs === 6 ? "#ea80fc" : runs === 4 ? "#40c4ff" : "#ffd54a";
    banner(r.big, sub, color);
    renderBoard(); sendState();
    send({type:"impact", kind:r.kind, runs:runs, text:r.big});
    if (runs >= 4 || r.wicket) noise(1.8, 900, 0.35);
  }

  function finishHit() {
    var j = S.flight, o = j.outcome;
    if (mapShot) { mapShot.upto = o.i; mapShot.color = o.type === "caught" ? "#ff5252" : o.type === "boundary" ? (o.runs === 6 ? "#ea80fc" : "#40c4ff") : "#ffd54a"; }
    var who = CK.FIELDERS[o.fielder] ? CK.FIELDERS[o.fielder].name : "";
    if (o.type === "caught") {
      var behind = o.fielder <= 1;
      finish({wicket:true, big:"CAUGHT!", sub:j.shot + " - taken by " + who, last:"Caught " + (behind ? "behind" : "at " + who), kind:"caught", who:who});
    } else if (o.type === "boundary") {
      finish({runs:o.runs, big:o.runs === 6 ? "SIX!" : "FOUR!", sub:j.shot, last:j.shot + ": " + o.runs, kind:o.runs === 6 ? "six" : "four"});
    } else {
      var big = o.runs === 0 ? (o.dropped ? "DROPPED!" : "NO RUN") : o.runs + (o.runs === 1 ? " RUN" : " RUNS");
      finish({runs:o.runs, big:big, sub:j.shot + (o.dropped ? " - put down!" : " - fielded by " + who), last:j.shot + ": " + o.runs, kind:"runs"});
    }
  }

  function passedBat() {
    var d = S.d, j = S.judge;
    if (CK.hitsStumps(d)) {
      blastStumps(CK.deliveryPos(d, d.tStumps).x); noise(0.12, 600, 0.9);
      finish({wicket:true, big:"BOWLED!", sub:d.length + " on " + d.line.toLowerCase() + " stump line", last:"Bowled", kind:"bowled"});
    } else {
      var sub = j ? "Swing and a miss (" + j.timing.toLowerCase() + ")" : "Left alone";
      finish({runs:0, big:j ? "MISSED!" : "DOT BALL", sub:sub, last:j ? "Miss" : "Leave", kind:"miss"});
    }
  }

  function runToward(p, tx, tz, speed, dt, phase) {
    var dx = tx - p.g.position.x, dz = tz - p.g.position.z, dist = Math.sqrt(dx * dx + dz * dz);
    if (dist < 0.15) { p.legL.rotation.x = p.legR.rotation.x = 0; return; }
    var step = Math.min(dist, speed * dt);
    p.g.position.x += dx / dist * step; p.g.position.z += dz / dist * step;
    p.g.rotation.y = Math.atan2(dx, dz);
    p.legL.rotation.x = Math.sin(phase * 14) * 0.9; p.legR.rotation.x = -p.legL.rotation.x;
  }

  var tmp = V3(0, 0, 0);
  function animateBowler() {
    var p = bowler;
    if (S.phase === "runup") {
      var k = Math.min(1, S.t / S.runup);
      p.g.position.set(-0.7, Math.abs(Math.sin(k * 22)) * 0.07 + (k > 0.85 ? Math.sin((k - 0.85) / 0.15 * Math.PI) * 0.25 : 0), S.runStart + (-9.7 - S.runStart) * k);
      p.g.rotation.set(0, 0, 0);
      p.legL.rotation.x = Math.sin(k * 22) * 0.9; p.legR.rotation.x = -p.legL.rotation.x;
      var wind = Math.max(0, (k - 0.7) / 0.3);
      p.armR.rotation.x = wind > 0 ? -wind * Math.PI : -p.legR.rotation.x * 0.6;
      p.armL.rotation.x = wind > 0 ? -Math.PI * (1 - wind) : -p.legL.rotation.x * 0.6;
      p.armR.getWorldPosition(tmp);
      var a = p.armR.rotation.x;
      placeBall({x:tmp.x, y:tmp.y - Math.cos(a) * 0.68, z:tmp.z - Math.sin(a) * 0.68}, true);
    } else if (S.phase === "flight" && S.t < 0.7) {
      p.armR.rotation.x = -Math.PI - Math.min(1, S.t / 0.35) * 2.4;
      p.armL.rotation.x *= 0.9; p.legL.rotation.x *= 0.9; p.legR.rotation.x *= 0.9;
      p.g.position.y = 0; p.g.position.z = Math.min(-8.2, p.g.position.z + 0.04);
    }
  }

  var BATTER_HOME = batter.g.position.clone(), HANDS_HOME = bat.position.clone();
  var DOWN = V3(0, -1, 0);
  var pose = {x:0, z:0, turn:0, lean:0, front:0, back:0, up:0, reach:0, sweep:0, rise:0};

  /* The shot decides everything: stride and front foot, chest turn, lean, and how high the arms go (power). */
  function animateBatter(dt) {
    var want = {x:0, z:0, turn:0, lean:0, front:0, back:0, up:0, reach:0, sweep:0, rise:0};
    if (shotMotion) {
      shotMotion.t += dt;
      var t = shotMotion.t, p = shotMotion.profile, pw = shotMotion.power;
      var into = smooth01(t / 0.16);                            // step into the shot
      var out = 1 - smooth01((t - 0.8) / 0.45);                 // then recover
      var k = into * out;
      var big = 0.7 + 0.5 * pw;                                 // harder shot = longer stride
      var swingK = smooth01((t - 0.08) / 0.34) * out;           // arms rise during the follow-through
      want.x = p.x * k; want.z = p.z * big * k; want.turn = p.turn * k; want.lean = p.lean * (0.6 + 0.6 * pw) * k;
      want.front = p.front * big * k; want.back = p.back * k;
      want.rise = p.up * (0.08 + 0.5 * pw) * swingK;           // arms higher with power
      want.reach = p.reach * (0.5 + pw) * swingK; want.sweep = p.sweep * (0.5 + pw) * swingK;
      if (t > 1.3) { shotMotion = null; $("shotTag").className = "panel"; }
    }
    var ease = Math.min(1, dt * 18);
    for (var key in pose) pose[key] += (want[key] - pose[key]) * ease;

    var drop = 0.85 * (1 - Math.cos(Math.max(Math.abs(pose.front), Math.abs(pose.back))));   // bend the knees so the front foot stays on the ground
    batter.g.position.set(BATTER_HOME.x + pose.x, -drop, BATTER_HOME.z + pose.z);
    batter.g.rotation.set(0, Math.PI / 2 - pose.turn, -pose.lean);
    batter.legR.rotation.set(0, 0, pose.front);                 // front foot
    batter.legL.rotation.set(0, 0, pose.back);                  // back foot
    bat.position.set(HANDS_HOME.x + pose.x + pose.sweep, HANDS_HOME.y - drop + pose.rise, HANDS_HOME.z + pose.z + pose.reach);
    batter.g.updateMatrixWorld(true);
    var arms = [batter.armL, batter.armR];
    for (var ai = 0; ai < arms.length; ai++) {
      var arm = arms[ai];
      var reachV = batter.g.worldToLocal(bat.position.clone()).sub(arm.position);
      var len = reachV.length();
      arm.quaternion.setFromUnitVectors(DOWN, reachV.normalize());
      arm.scale.y = CK.clamp(len / 0.65, 0.6, 1.6);
    }
  }

  function animateBat(dt) {
    var live = now() - lastOri < 0.6;
    if (shotMotion && shotMotion.pose) {
      var st = shotMotion.t, P = shotMotion.pose;
      if (!shotMotion.from) shotMotion.from = bat.quaternion.clone();
      var rest = live ? phoneQ : restQ;
      if (st < 0.1) bat.quaternion.copy(shotMotion.from).slerp(P.contact, smooth01(st / 0.1));
      else if (st < 0.42) bat.quaternion.copy(P.contact).slerp(P.finish, smooth01((st - 0.1) / 0.32));
      else if (st < 0.85) bat.quaternion.copy(P.finish);
      else bat.quaternion.copy(P.finish).slerp(rest, smooth01((st - 0.85) / 0.35));
      animateBatter(dt, live);
      return;
    }
    if (swingAnim) {
      swingAnim.t += dt;
      var k = Math.min(1, swingAnim.t / 0.26), yaw = -swingAnim.angle * Math.PI / 180 * 0.55;
      if (!live) {
        var pitchA = -1.1 + k * (swingAnim.loft ? 3.6 : 2.7);
        bat.quaternion.setFromEuler(new THREE.Euler(pitchA, yaw * k, 0.1, "YXZ"));
      }
      if (swingAnim.t > 0.75) swingAnim = null;
    }
    if (live) bat.quaternion.slerp(phoneQ, Math.min(1, dt * 28));
    else if (!swingAnim) bat.quaternion.slerp(restQ, Math.min(1, dt * 7));
    animateBatter(dt, live);
  }

  var mm = $("minimap").getContext("2d"), MM_SCALE = 100 / 60, trailMM = [];
  function mx(x) { return 110 + x * MM_SCALE; }
  function mz(z) { return 110 + z * MM_SCALE; }          // bowler end at top, batter at bottom
  function drawMiniMap() {
    mm.clearRect(0, 0, 220, 220);
    mm.save(); mm.beginPath(); mm.arc(110, 110, 108, 0, 6.2832); mm.clip();
    mm.fillStyle = "#2e7d32"; mm.fillRect(0, 0, 220, 220);
    mm.strokeStyle = "rgba(255,255,255,.55)"; mm.lineWidth = 2;
    mm.beginPath(); mm.arc(110, 110, BOUNDARY_R(), 0, 6.2832); mm.stroke();
    mm.setLineDash([4, 4]); mm.lineWidth = 1; mm.beginPath(); mm.arc(110, 110, 30 * MM_SCALE, 0, 6.2832); mm.stroke(); mm.setLineDash([]);
    mm.fillStyle = "#c8a46a"; mm.fillRect(mx(-1.5), mz(-10.5), 3 * MM_SCALE, 21 * MM_SCALE);
    if (mapShot && mapShot.path) {
      mm.strokeStyle = mapShot.color; mm.lineWidth = 3; mm.beginPath();
      for (var i = 0; i <= mapShot.upto && i < mapShot.path.length; i += 3) {
        var q = mapShot.path[i]; if (i === 0) mm.moveTo(mx(q.x), mz(q.z)); else mm.lineTo(mx(q.x), mz(q.z));
      }
      mm.stroke();
    }
    for (var fi = 0; fi < fielders.length; fi++) {
      var fp = fielders[fi].g.position;
      mm.fillStyle = CK.FIELDERS[fi].name === "keeper" ? "#26a69a" : "#ff5252";
      mm.beginPath(); mm.arc(mx(fp.x), mz(fp.z), 4, 0, 6.2832); mm.fill();
    }
    var bp = batter.g.position;
    mm.fillStyle = "#fff"; mm.strokeStyle = "#000"; mm.lineWidth = 1.5;
    mm.beginPath(); mm.arc(mx(bp.x), mz(bp.z), 5, 0, 6.2832); mm.fill(); mm.stroke();
    if (ball.position.y > -1) { mm.fillStyle = "#ffeb3b"; mm.beginPath(); mm.arc(mx(ball.position.x), mz(ball.position.z), 3, 0, 6.2832); mm.fill(); }
    mm.restore();
    mm.strokeStyle = "rgba(255,255,255,.8)"; mm.lineWidth = 2; mm.beginPath(); mm.arc(110, 110, 108, 0, 6.2832); mm.stroke();
  }
  function BOUNDARY_R() { return Math.min(106, CK.BOUNDARY * MM_SCALE); }

  var prevTime = now(), stateTimer = 0, bounced = false;
  function frame() {
    requestAnimationFrame(frame);
    var time = now(), step = Math.min(0.25, time - prevTime), dt = Math.min(0.05, step); prevTime = time;
    var camPos = HOME_POS.clone(), camLook = HOME_LOOK.clone();
    S.t += step;
    drawMiniMap();

    if (S.phase === "runup" && S.t >= S.runup) {
      S.phase = "flight"; S.t = 0; S.release = time; bounced = false;
      placeBall(CK.deliveryPos(S.d, 0), true);
    }
    if (S.phase === "flight") {
      var sim = (time - S.release) * CK.TIME_SCALE;
      if (S.pending && time > S.pending.expires) S.pending = null;
      var p = CK.deliveryPos(S.d, Math.min(sim, S.d.tStumps + (S.judge && !CK.hitsStumps(S.d) ? 0.12 : 0)));
      placeBall(p, false);
      if (!bounced && sim >= S.d.t1) {
        bounced = true; noise(0.05, 300, 0.35);
        bounceMark.position.set(CK.deliveryPos(S.d, S.d.t1).x, 0.025, S.d.bounceZ); bounceMark.material.opacity = 0.9;
      }
      var grace = Math.min(0.25, tvLatency + 0.09);
      var deadline = S.release + S.d.tStumps / CK.TIME_SCALE + (S.swung ? 0.06 : grace);
      if (time >= deadline && !S.pending) passedBat();
    } else if (S.phase === "hit") {
      var j = S.flight, o = j.outcome;
      S.ft += step * 1.05;
      var idx = Math.min(o.i, Math.floor(S.ft * 120));
      var hp = j.path[idx];
      placeBall(hp, false);
      if (mapShot) mapShot.upto = idx;
      var target = j.path[o.i];
      if (o.fielder >= 0) {
        var f = fielders[o.fielder], remain = Math.max(0.05, o.t - S.ft);
        var need = Math.sqrt((target.x - f.g.position.x) * (target.x - f.g.position.x) + (target.z - f.g.position.z) * (target.z - f.g.position.z));
        if (S.ft > 0.2) runToward(f, target.x, target.z, Math.min(9, need / remain), dt, time);
        if (o.type === "caught" && remain < 0.35) f.armL.rotation.x = f.armR.rotation.x = -2.7;
      }
      for (var fi2 = 0; fi2 < CK.FIELDERS.length; fi2++) {
        var ff = CK.FIELDERS[fi2];
        var fdist = Math.sqrt((ff.x - target.x) * (ff.x - target.x) + (ff.z - target.z) * (ff.z - target.z));
        if (fi2 !== o.fielder && fdist < 28 && S.ft > 0.45) {
          runToward(fielders[fi2], target.x, target.z, 3.2, dt, time + fi2);
        }
      }
      var out = V3(hp.x, 0, hp.z - CK.CONTACT_Z);
      var far = out.length();
      if (S.ft > 0.15 && far > 3) {
        out.normalize();
        var behind = out.z > 0.5;
        camPos.set(hp.x - out.x * 11, Math.max(5, hp.y * 0.7 + 4.5), behind ? Math.min(30, hp.z + 11) : hp.z - out.z * 11);
        camLook.set(hp.x, Math.max(0.5, hp.y * 0.97), hp.z);
      } else camLook.set(hp.x * 0.5, 0.8, hp.z * 0.5);
      var done = o.type === "fielded" ? S.ft >= Math.max(o.t, (o.i / 120)) : S.ft >= o.i / 120;
      if (done || S.ft > 8) {
        if (o.type !== "boundary" && o.fielder >= 0) { fielders[o.fielder].g.position.set(target.x, 0, target.z); }
        finishHit();
      }
    } else if (S.phase === "result") {
      S.hold -= step;
      if (S.flight) {
        var rp = S.flight.path[S.flight.outcome.i];
        if (S.hold > 1.2) { camPos.copy(camera.position); camLook.set(rp.x, rp.y, rp.z); }
      }
      if (S.hold <= 0) { S.phase = "idle"; S.flight = null; hideBanner(); sendState(); if (score.done) showFinal(); }
    }

    animateBowler();
    animateBat(dt);
    updateStumps(dt);
    var lastBall = score.over.length ? score.over[score.over.length - 1] : null;
    var excited = S.phase === "result" && (lastBall === 4 || lastBall === 6 || lastBall === "W");
    updateCrowd(time, excited);
    bounceMark.material.opacity = Math.max(0, bounceMark.material.opacity - dt * 0.7);
    var camEase = 1 - Math.exp(-dt * 4.5);
    camera.position.lerp(camPos, camEase); look.lerp(camLook, camEase); camera.lookAt(look);
    stateTimer += dt;
    if (stateTimer > 1) { stateTimer = 0; sendState(); }
    renderer.render(scene, camera);
  }

  var ws = null;
  function send(m) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(m)); }
  function setPhone(on) {
    $("pdot").className = on ? "dot on" : "dot";
    $("pstat").textContent = on ? "Phone bat connected" : "Phone not connected";
    $("qr").style.display = (on || !$("qr").firstChild) ? "none" : "block";
  }
  function isFiniteNum(x) { return typeof x === "number" && isFinite(x); }
  function connect() {
    var proto = location.protocol === "https:" ? "wss://" : "ws://";
    ws = new WebSocket(proto + location.host + "/ws/tv");
    ws.onopen = function() { send({type:"ping", t:performance.now()}); sendState(); };
    ws.onmessage = function(e) {
      var m = JSON.parse(e.data);
      if (m.type === "pong") tvLatency = CK.clamp((performance.now() - m.t) / 2000, 0, 0.15);
      else if (m.type === "peers") { setPhone(m.phone); sendState(); }
      else if (m.type === "bowl") bowl();
      else if (m.type === "menu") menuAction(m);
      else if (m.type === "swing_start") swingStart(m.id, m.lat);
      else if (m.type === "swing") swingData(m);
      else if (m.type === "ori") {
        if (m.q && m.q.length === 4 && isFiniteNum(m.q[0]) && isFiniteNum(m.q[1]) && isFiniteNum(m.q[2]) && isFiniteNum(m.q[3])) {
          phoneQ.set(m.q[0], m.q[1], m.q[2], m.q[3]).normalize(); lastOri = now();
        }
      } else if (m.type === "calibrated") {
        banner("READY!", "Bat calibrated");
        setTimeout(function() { if (S.phase === "idle") hideBanner(); }, 1100);
      }
    };
    ws.onclose = function(e) {
      setPhone(false);
      if (e.code === 4000) { $("pstat").textContent = "Opened on another screen. Reload to take over."; return; }
      $("pstat").textContent = "Server offline, reconnecting...";
      setTimeout(connect, 1500);
    };
  }
  setInterval(function() { send({type:"ping", t:performance.now()}); }, 2000);

  var localHosts = ["localhost", "127.0.0.1", "[::1]", "0.0.0.0"];
  var isLocal = false;
  for (var lh = 0; lh < localHosts.length; lh++) {
    if (localHosts[lh] === location.hostname) isLocal = true;
  }
  var batUrl = isLocal ? LAN_URL : location.origin + "/bat";
  $("url").textContent = batUrl;
  var qrScript = document.createElement("script");
  qrScript.src = "https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js";
  qrScript.onload = function() {
    if (window.QRCode) {
      new window.QRCode($("qr"), {text:batUrl, width:132, height:132});
      setPhone($("pdot").className.indexOf("on") !== -1);
    }
  };
  document.head.appendChild(qrScript);
  if (batUrl.indexOf("https:") !== 0) $("warn").textContent = "Phone sensors need HTTPS. Start a tunnel and open this page through its https:// address.";

  $("bowlBtn").onclick = function(e) { if (e && e.target && e.target.blur) e.target.blur(); bowl(); };
  $("resetBtn").onclick = function(e) { if (e && e.target && e.target.blur) e.target.blur(); startMatch(); };
  $("menuBtn").onclick = function(e) { if (e && e.target && e.target.blur) e.target.blur(); showMenu(); };
  $("mStart").onclick = function() { startMatch(); };
  $("fAgain").onclick = function() { startMatch(); };
  $("fMenu").onclick = function() { showMenu(); };
  $("helpBtn").onclick = function(e) {
    if (e && e.target && e.target.blur) e.target.blur();
    $("help").style.display = $("help").style.display === "block" ? "none" : "block";
  };

  var keyId = 0;
  var keyShots = {KeyA:[-95,0], KeyS:[-55,0], KeyD:[0,0], KeyF:[27,0], KeyG:[60,0], Space:[0,0]};
  window.addEventListener("keydown", function(e) {
    if (e.repeat) return;
    if (menuOpen) {
      var n = TEAMS.length;
      if (e.code === "Enter" || e.code === "Space" || e.code === "KeyB") { e.preventDefault(); startMatch(); }
      else if (e.code === "ArrowRight") pickTeam("bat", (sel.bat + 1) % n);
      else if (e.code === "ArrowLeft") pickTeam("bat", (sel.bat + n - 1) % n);
      else if (e.code === "ArrowDown") pickTeam("bowl", (sel.bowl + 1) % n);
      else if (e.code === "ArrowUp") pickTeam("bowl", (sel.bowl + n - 1) % n);
      else if (e.code === "KeyO") { sel.overs = sel.overs === 2 ? 5 : sel.overs === 5 ? 10 : 2; buildMenu(); }
      return;
    }
    if (finalOpen) {
      if (e.code === "Enter" || e.code === "KeyB") startMatch(); else if (e.code === "KeyM") showMenu();
      return;
    }
    if (e.code === "KeyM") showMenu();
    else if (e.code === "KeyB" || e.code === "Enter") { e.preventDefault(); bowl(); }
    else if (e.code === "KeyR") startMatch();
    else if (e.code === "KeyH") $("helpBtn").click();
    else if (keyShots[e.code]) {
      e.preventDefault();
      var id = "k" + (++keyId);
      var peak = e.code === "Space" ? 12 : e.shiftKey ? 43 : CK.rand(19, 36);
      swingStart(id, 0);
      swingData({id:id, peak:peak, yaw:keyShots[e.code][0], roll:0});
    }
  });

  startMatch(); showMenu(); connect(); frame();
  gameStarted = true; $("err").style.display = "none";
});
</script>
</body>
</html>
"""


# ===========================================================================
# PHONE CONTROLLER
# ===========================================================================
BAT_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes">
<title>Motion Cricket - Bat</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent;-webkit-user-select:none;user-select:none}
  body{background:#0b1630;color:#fff;font-family:system-ui,sans-serif;padding:14px 14px calc(24px + env(safe-area-inset-bottom));min-height:100vh;overscroll-behavior:none}
  .card{background:#17244a;border-radius:16px;padding:14px;margin-bottom:12px}
  .status{display:flex;align-items:center;gap:10px;font-weight:700}
  .dot{width:14px;height:14px;border-radius:50%;background:#e53935;flex:none}
  .dot.on{background:#43e06b}.dot.half{background:#ffb300}
  #score{font-size:34px;font-weight:900;color:#ffd54a;text-align:center}
  #result{text-align:center;font-size:20px;font-weight:800;min-height:26px}
  button{display:block;width:100%;border:0;border-radius:16px;font:inherit;font-weight:900;font-size:20px;padding:18px;margin-bottom:12px;background:#2f4486;color:#fff;touch-action:manipulation}
  #calBtn{background:#00a884}
  .mt{font-size:24px;font-weight:900;text-align:center;color:#ffd54a;margin-bottom:6px}
  .selrow{display:flex;align-items:center;gap:10px;margin:12px 0}
  .selmid{flex:1;text-align:center}.selmid small{display:block;font-size:11px;opacity:.7;letter-spacing:1px}.selmid b{display:block;font-size:30px;letter-spacing:2px}
  button.sm{width:64px;margin:0;padding:16px 0;flex:none}
  .ovrow{display:flex;gap:8px}.ovrow button{margin:0;font-size:18px;padding:14px 0}.ovrow button.on{background:#ffd54a;color:#222}
  .alt2{font-size:14px;padding:12px;background:#26345f}
  #bowlBtn{background:#ffd54a;color:#222;font-size:26px;padding:26px}
  button:disabled{opacity:.4}
  .meter{height:18px;background:#0b1630;border-radius:10px;overflow:hidden;margin:8px 0}
  #fill{height:100%;width:0;background:linear-gradient(90deg,#43e06b,#ffd54a,#ff5252)}
  .small{font-size:13px;opacity:.8;line-height:1.5}
  #angles{font-family:ui-monospace,monospace;font-size:13px;margin-top:6px}
  input[type=range]{width:100%;margin-top:6px}
  #pad,.pad{height:150px;border:2px dashed #6d82c4;border-radius:16px;display:flex;align-items:center;justify-content:center;text-align:center;touch-action:none;padding:12px}
  #warn{background:#7a4a00;display:none}
  #flash{position:fixed;inset:0;background:#fff;opacity:0;pointer-events:none;transition:opacity .35s}
  summary{font-weight:800;padding:4px 0}
</style>
</head>
<body>
<div class="card status"><span id="dot" class="dot"></span><span id="stat">Connecting...</span></div>
<div id="warn" class="card small">This page is not secure (HTTP), so the browser blocks motion sensors. Open it through your HTTPS tunnel address. The swipe pad below still works.</div>
<div id="menuCard" class="card" style="display:none">
  <div class="mt">MATCH SETUP</div>
  <div class="small" style="text-align:center">Pick teams here, then start. The TV shows the same menu.</div>
  <div class="selrow"><button class="sm" id="pBatM">&#9664;</button><div class="selmid"><small>YOUR TEAM (BATTING)</small><b id="pBat">-</b><small id="pBatN"></small></div><button class="sm" id="pBatP">&#9654;</button></div>
  <div class="selrow"><button class="sm" id="pOppM">&#9664;</button><div class="selmid"><small>OPPONENT (BOWLING)</small><b id="pOpp">-</b><small id="pOppN"></small></div><button class="sm" id="pOppP">&#9654;</button></div>
  <div class="ovrow"><button data-o="2">2 ov</button><button data-o="5">5 ov</button><button data-o="10">10 ov</button></div>
  <button id="pStart">START MATCH</button>
</div>
<div id="finalCard" class="card" style="display:none">
  <div id="pRes" class="mt"></div><div id="pSub" class="small" style="text-align:center;margin-bottom:12px"></div>
  <button id="pAgain">PLAY AGAIN</button><button id="pMenu">TEAM MENU</button>
</div>
<div id="scoreCard" class="card"><div id="score">0 / 0</div><div id="result">Calibrate to begin</div></div>
<button id="calBtn">CALIBRATE &amp; READY</button>
<button id="bowlBtn" disabled>BOWL NEXT BALL</button>
<button id="menuBtn2" class="alt2">MATCH MENU</button>
<div class="card">
  <div class="small"><b>Grip:</b> hold the phone upright like a bat handle, screen facing you, back of the phone facing the TV. Hold still and tap Calibrate. Hold tight and use a wrist strap if you have one.</div>
  <div class="meter"><div id="fill"></div></div>
  <div class="small" id="swinginfo">Swing power appears here</div>
  <div id="angles">yaw 0&deg; &nbsp; roll 0&deg;<br>&alpha; 0 &nbsp; &beta; 0 &nbsp; &gamma; 0</div>
</div>
<div class="card small">
  <label><input id="flipSwing" type="checkbox"> Bat swings the wrong way (forward / back)</label><br><br>
  <label><input id="flipSide" type="checkbox"> Shots go the wrong side (left / right)</label>
</div>
<div class="card">
  <div class="small">Swing sensitivity: <b id="sensval">1.0x</b> (raise it if big swings only score singles)</div>
  <input id="sens" type="range" min="0.6" max="2" step="0.1" value="1">
</div>
<div class="card">
  <details><summary>No sensors? Swipe pad</summary>
    <div id="pad" class="small">Swipe as the ball arrives.<br>Up = straight, right = off side, left = leg side.<br>Longer and faster = more power. Tap = block.</div>
  </details>
</div>
<div id="flash"></div>

<script>
const $ = id => document.getElementById(id);
const DEG = Math.PI / 180;
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

const qMul = (a, b) => [
  a[3]*b[0] + a[0]*b[3] + a[1]*b[2] - a[2]*b[1],
  a[3]*b[1] - a[0]*b[2] + a[1]*b[3] + a[2]*b[0],
  a[3]*b[2] + a[0]*b[1] - a[1]*b[0] + a[2]*b[3],
  a[3]*b[3] - a[0]*b[0] - a[1]*b[1] - a[2]*b[2]];
const qConj = q => [-q[0], -q[1], -q[2], q[3]];
const qRot = (q, v) => qMul(qMul(q, [v[0], v[1], v[2], 0]), qConj(q)).slice(0, 3);
const dot3 = (a, b) => a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
const wrap = d => ((d + 540) % 360) - 180;
function quatFromEuler(alpha, beta, gamma) {
  const a = alpha * DEG / 2, b = beta * DEG / 2, g = gamma * DEG / 2;
  return qMul(qMul([0, 0, Math.sin(a), Math.cos(a)], [Math.sin(b), 0, 0, Math.cos(b)]), [0, Math.sin(g), 0, Math.cos(g)]);
}

let cur = {alpha:0, beta:0, gamma:0, q:[0,0,0,1]};
let zero = null, ref = null;
let oriSeen = 0, motionSeen = 0, listening = false, calibrating = false;
let latency = 0.03, canBowl = false, tvOn = false;

function relative() {
  if (!zero) return {yaw:0, roll:0, alpha:0, beta:0, gamma:0, q:[0,0,0,1]};
  const f = qRot(cur.q, ref.axis);
  let yaw = 0;
  if (Math.hypot(f[0], f[1]) > 0.2) yaw = wrap(-(Math.atan2(f[1], f[0]) / DEG - ref.heading));
  const up = qRot(cur.q, [0, 1, 0]);
  let roll = Math.atan2(dot3(up, ref.right), dot3(up, ref.up)) / DEG;
  const d = qMul(cur.q, qConj(zero.q));
  const h = ref.heading * DEG, fwd = [Math.cos(h), Math.sin(h), 0], side = [Math.sin(h), -Math.cos(h), 0];
  const q = [dot3(d, side), d[2], -dot3(d, fwd), d[3]];
  if ($("flipSwing").checked) q[0] = -q[0];
  if ($("flipSide").checked) { q[1] = -q[1]; q[2] = -q[2]; yaw = -yaw; roll = -roll; }
  return {yaw, roll, q,
          alpha:wrap(cur.alpha - zero.alpha), beta:wrap(cur.beta - zero.beta), gamma:wrap(cur.gamma - zero.gamma)};
}

function setZero() {
  zero = {alpha:cur.alpha, beta:cur.beta, gamma:cur.gamma, q:cur.q.slice()};
  let axis = [0, 0, -1], f = qRot(zero.q, axis);
  if (Math.hypot(f[0], f[1]) < 0.5) { axis = [0, 1, 0]; f = qRot(zero.q, axis); }
  ref = {axis, heading:Math.atan2(f[1], f[0]) / DEG, right:qRot(zero.q, [1,0,0]), up:qRot(zero.q, [0,1,0])};
}

let audio = null;
function buzz(pattern) { if (navigator.vibrate) navigator.vibrate(pattern); }
function click(freq, vol) {
  if (!audio) return;
  const o = audio.createOscillator(), g = audio.createGain();
  o.type = "square"; o.frequency.value = freq;
  g.gain.setValueAtTime(vol, audio.currentTime); g.gain.exponentialRampToValueAtTime(0.001, audio.currentTime + 0.12);
  o.connect(g).connect(audio.destination); o.start(); o.stop(audio.currentTime + 0.13);
}
function flash(color) {
  const f = $("flash"); f.style.transition = "none"; f.style.background = color; f.style.opacity = 0.75;
  requestAnimationFrame(() => requestAnimationFrame(() => { f.style.transition = "opacity .35s"; f.style.opacity = 0; }));
}

let ws = null;
function send(m) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(m)); }
function status() {
  const open = ws && ws.readyState === 1;
  $("dot").className = "dot " + (open ? (tvOn ? "on" : "half") : "");
  $("stat").textContent = open ? (tvOn ? "Connected to TV (" + Math.round(latency * 2000) + " ms)" : "Server OK, waiting for TV screen") : "Disconnected, reconnecting...";
  $("bowlBtn").disabled = !(open && tvOn && canBowl);
}
let mode = "play", cfg = {};
function applyMode(m) {
  mode = m.mode || "play"; cfg = m;
  $("menuCard").style.display = mode === "menu" ? "block" : "none";
  $("finalCard").style.display = mode === "final" ? "block" : "none";
  $("scoreCard").style.display = mode === "play" ? "block" : "none";
  $("bowlBtn").style.display = mode === "play" ? "block" : "none";
  $("menuBtn2").style.display = mode === "play" ? "block" : "none";
  if (mode === "menu") {
    $("pBat").textContent = m.bat; $("pBatN").textContent = m.batName; $("pOpp").textContent = m.bowl; $("pOppN").textContent = m.bowlName;
    document.querySelectorAll(".ovrow button").forEach(b => b.className = Number(b.dataset.o) === m.overs ? "on" : "");
  } else if (mode === "final") {
    $("pRes").textContent = m.who || ""; $("pSub").textContent = m.sub || "";
    $("pRes").style.color = m.res === "win" ? "#69f0ae" : m.res === "tie" ? "#ffd54a" : "#ff5252";
  }
}
function menuSend(a, v) { buzz(15); send({type:"menu", a:a, v:v}); }
$("pBatM").onclick = () => menuSend("bat-"); $("pBatP").onclick = () => menuSend("bat+");
$("pOppM").onclick = () => menuSend("opp-"); $("pOppP").onclick = () => menuSend("opp+");
document.querySelectorAll(".ovrow button").forEach(b => b.onclick = () => menuSend("overs", Number(b.dataset.o)));
$("pStart").onclick = () => menuSend("start"); $("pAgain").onclick = () => menuSend("start"); $("pMenu").onclick = () => menuSend("menu");
$("menuBtn2").onclick = () => menuSend("menu");
function connect() {
  ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws/phone");
  ws.onopen = () => { send({type:"ping", t:performance.now()}); status(); };
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (m.type === "pong") latency = clamp((performance.now() - m.t) / 2000, 0, 0.2);
    else if (m.type === "peers") tvOn = m.tv;
    else if (m.type === "state") {
      canBowl = m.canBowl; applyMode(m);
      $("score").textContent = m.runs + " / " + m.wkts + "  (" + Math.floor(m.balls / 6) + "." + (m.balls % 6) + ")";
      $("bowlBtn").textContent = "BOWL NEXT BALL";
    } else if (m.type === "impact") impact(m);
    status();
  };
  ws.onclose = e => {
    tvOn = false; status();
    if (e.code === 4000) { $("stat").textContent = "Another phone took over. Reload to take it back."; return; }
    setTimeout(connect, 1500);
  };
}
function impact(m) {
  if (m.kind === "hit") {
    const strong = m.power === "six" || m.power === "four";
    buzz(strong ? 180 : m.power === "block" ? 40 : 90); click(strong ? 190 : 320, 0.5); flash(strong ? "#ffd54a" : "#fff");
    $("result").textContent = "Contact!";
    return;
  }
  if (m.kind === "edge") { buzz([30, 40, 30]); click(900, 0.3); $("result").textContent = "Edged it!"; return; }
  $("result").textContent = String(m.text || "");
  if (m.kind === "bowled" || m.kind === "caught") { buzz([250, 100, 250]); click(90, 0.5); flash("#ff1744"); }
  else if (m.kind === "six" || m.kind === "four") buzz([60, 50, 60, 50, 140]);
}
setInterval(() => send({type:"ping", t:performance.now()}), 2000);

function onOrientation(e) {
  if (e.beta === null && e.gamma === null) return;
  const alpha = e.alpha || 0, beta = e.beta || 0, gamma = e.gamma || 0;
  cur = {alpha, beta, gamma, q:quatFromEuler(alpha, beta, gamma)};
  oriSeen = performance.now();
}

let grav = null, swing = null, armed = true, readyAt = 0, swingSeq = 0;
let lastMotionT = 0;
const session = Math.random().toString(36).slice(2, 7);
const START = 10;

function onMotion(e) {
  let a = e.acceleration;
  if (!a || a.x === null) {
    const g = e.accelerationIncludingGravity;
    if (!g || g.x === null) return;
    if (!grav) grav = {x:g.x, y:g.y, z:g.z};
    for (const k of ["x","y","z"]) grav[k] = grav[k] * 0.92 + g[k] * 0.08;
    a = {x:g.x - grav.x, y:g.y - grav.y, z:g.z - grav.z};
  }
  const t = performance.now();
  lastMotionT = t;
  motionSeen = t;

  const rawX = a.x || 0;
  const rawZ = a.z || 0;

  processAccel(Math.hypot(rawX, a.y || 0, rawZ) * Number($("sens").value), t);
}

function processAccel(mag, t) {
  $("fill").style.width = Math.min(100, mag / 45 * 100) + "%";
  if (!zero) return;
  if (!swing) {
    if (mag < START * 0.6) armed = true;
    if (armed && mag >= START && t >= readyAt) {
      swing = {id:session + (++swingSeq), t0:t, peak:mag, rel:relative()};
      armed = false;
      send({type:"swing_start", id:swing.id, lat:latency});
      setTimeout(() => endSwing(swing && swing.id), 190);
    }
    return;
  }
  if (mag > swing.peak) { swing.peak = mag; swing.rel = relative(); }
  const age = t - swing.t0;
  if (age > 180 || (age > 70 && mag < swing.peak * 0.65)) endSwing(swing.id);
}

function endSwing(id) {
  if (!swing || swing.id !== id) return;
  const s = swing; swing = null; readyAt = performance.now() + 280;
  sendSwing(s.id, s.peak, s.rel.yaw, s.rel.roll);
}
function sendSwing(id, peak, yaw, roll) {
  send({type:"swing", id, peak:+peak.toFixed(1), yaw:+yaw.toFixed(1), roll:+roll.toFixed(1), lat:latency});
  $("swinginfo").textContent = "Last swing: " + peak.toFixed(1) + " m/s², yaw " + Math.round(yaw) + "°, roll " + Math.round(roll) + "°";
}

setInterval(() => {
  const r = relative();
  $("angles").innerHTML = "yaw " + Math.round(r.yaw) + "&deg; &nbsp; roll " + Math.round(r.roll) + "&deg;<br>&alpha; " +
    Math.round(r.alpha) + " &nbsp; &beta; " + Math.round(r.beta) + " &nbsp; &gamma; " + Math.round(r.gamma) 
}, 120);
setInterval(() => {
  if (zero && performance.now() - oriSeen < 500) send({type:"ori", q:r4(relative().q)});
}, 33);
const r4 = q => q.map(v => +v.toFixed(4));

async function enableSensors() {
  if (listening) return;
  const requests = [];
  for (const E of [window.DeviceOrientationEvent, window.DeviceMotionEvent]) {
    if (E && typeof E.requestPermission === "function") requests.push(E.requestPermission());
  }
  const answers = await Promise.all(requests);
  if (answers.some(a => a !== "granted")) throw new Error("Motion permission was denied. Close this tab, reopen it and allow access.");
  addEventListener("deviceorientation", onOrientation);
  addEventListener("devicemotion", onMotion);
  listening = true;
}

$("calBtn").onclick = async () => {
  if (calibrating) return;
  calibrating = true;
  try {
    audio = audio || new (window.AudioContext || window.webkitAudioContext)();
    audio.resume();
    buzz(30);
    await enableSensors();
    if (navigator.wakeLock) navigator.wakeLock.request("screen").catch(() => {});
    $("result").textContent = "Hold still...";
    await new Promise(r => setTimeout(r, 900));
    if (!oriSeen || !motionSeen) throw new Error(window.isSecureContext ? "No sensor data from this device. Use the swipe pad." : "Sensors need HTTPS. Use the tunnel address.");
    setZero(); lastMotionT = 0; swing = null; armed = false; readyAt = performance.now() + 400;
    buzz([80, 60, 80]); click(660, 0.25);
    send({type:"calibrated"});
    $("result").textContent = "Calibrated. Ready!";
    $("calBtn").textContent = "RE-CALIBRATE";
  } catch (err) {
    $("result").textContent = err.message || "Could not start sensors";
  } finally { calibrating = false; }
};

$("bowlBtn").onclick = () => {
  buzz(25); send({type:"bowl"});
  canBowl = false; status(); $("result").textContent = "Here it comes...";
};
$("sens").oninput = () => { $("sensval").textContent = Number($("sens").value).toFixed(1) + "x"; try { localStorage.setItem("sens", $("sens").value); } catch (e) {} };
try { const s = localStorage.getItem("sens"); if (s) { $("sens").value = s; $("sensval").textContent = Number(s).toFixed(1) + "x"; } } catch (e) {}

for (const id of ["flipSwing", "flipSide"]) {
  try { $(id).checked = localStorage.getItem(id) === "1"; } catch (e) {}
  $(id).onchange = () => { try { localStorage.setItem(id, $(id).checked ? "1" : "0"); } catch (e) {} };
}

let touch = null;
$("pad").addEventListener("pointerdown", e => {
  $("pad").setPointerCapture(e.pointerId);
  touch = {x:e.clientX, y:e.clientY, t:performance.now(), id:session + (++swingSeq), started:false};
});
$("pad").addEventListener("pointermove", e => {
  if (touch && !touch.started && Math.hypot(e.clientX - touch.x, e.clientY - touch.y) > 12) {
    touch.started = true; send({type:"swing_start", id:touch.id, lat:latency});
  }
});
$("pad").addEventListener("pointerup", e => {
  if (!touch) return;
  const dx = e.clientX - touch.x, dy = e.clientY - touch.y, dist = Math.hypot(dx, dy);
  const speed = dist / Math.max(60, performance.now() - touch.t);
  if (!touch.started) send({type:"swing_start", id:touch.id, lat:latency});
  const yaw = dist < 12 ? 0 : Math.atan2(dx, -dy) / DEG * 0.7;
  const peak = dist < 12 ? 12 : clamp(13 + speed * 14 + dist * 0.04, 13, 48);
  sendSwing(touch.id, peak, clamp(yaw, -100, 80), 0);
  touch = null;
});
$("pad").addEventListener("pointercancel", () => { touch = null; });

if (!window.isSecureContext) $("warn").style.display = "block";
connect(); status();
</script>
</body>
</html>
"""


# ===========================================================================
# ROUTES
# ===========================================================================
@app.get("/", response_class=HTMLResponse)
async def tv_page():
    lan_url = f"{CONFIG['scheme']}://{lan_ip()}:{CONFIG['port']}/bat"
    return HTMLResponse(TV_HTML.replace("__LAN_URL__", json.dumps(lan_url)),
                        headers={"Cache-Control": "no-store"})


@app.get("/bat", response_class=HTMLResponse)
async def bat_page():
    return HTMLResponse(BAT_HTML, headers={"Cache-Control": "no-store"})


@app.websocket("/ws/tv")
async def ws_tv(ws: WebSocket):
    await hub.serve(ws, "tv")


@app.websocket("/ws/phone")
async def ws_phone(ws: WebSocket):
    await hub.serve(ws, "phone")


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description="Motion Cricket server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--cert", help="TLS certificate file (enables HTTPS)")
    parser.add_argument("--key", help="TLS private key file")
    args = parser.parse_args()
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key must be used together")

    CONFIG["port"] = args.port
    CONFIG["scheme"] = "https" if args.cert else "http"
    scheme = CONFIG["scheme"]
    print("\n  MOTION CRICKET")
    print(f"  TV screen : {scheme}://localhost:{args.port}/")
    print(f"  Phone bat : {scheme}://{lan_ip()}:{args.port}/bat")
    if not args.cert:
        print("  Phone sensors need HTTPS. In another terminal run:")
        print(f"      cloudflared tunnel --url http://localhost:{args.port}")
        print("  then open the https:// address it prints on your PC.\n")

    uvicorn.run(app, host=args.host, port=args.port, ssl_certfile=args.cert,
                ssl_keyfile=args.key, log_level="warning", ws_max_size=65536)


if __name__ == "__main__":
    main()