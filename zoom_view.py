"""Zoomable / pannable Graphviz view (rendered in the browser with Graphviz-WASM)."""
from __future__ import annotations

import json

import streamlit.components.v1 as components

GRAPHVIZ_JS = "https://cdn.jsdelivr.net/npm/@hpcc-js/wasm-graphviz@1.32.0/dist/index.js"

_HTML = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  html, body { margin: 0; height: 100%; font-family: "Source Sans Pro", Helvetica, sans-serif; }
  #box { position: relative; height: calc(100% - 2px); background: #fff; border-radius: 10px;
         overflow: hidden; cursor: grab; touch-action: none; user-select: none; }
  #box.drag { cursor: grabbing; }
  #view { width: 100%; height: 100%; }
  #view svg { width: 100%; height: 100%; display: block; }
  #tools { position: absolute; right: 10px; top: 10px; display: flex; gap: 4px; align-items: center; }
  #tools button { font: 600 14px/1 inherit; min-width: 30px; height: 28px; border-radius: 6px;
                  border: 1px solid #D4D4D8; background: rgba(255,255,255,.92); color: #27272A;
                  cursor: pointer; padding: 0 8px; }
  #tools button:hover { border-color: #FF4B4B; color: #FF4B4B; }
  #pct { font-size: 12px; color: #71717A; min-width: 40px; text-align: right; padding: 4px 6px;
         border-radius: 6px; background: rgba(255,255,255,.92); }
  #hint { position: absolute; left: 12px; bottom: 8px; font-size: 11px; color: #A1A1AA; }
  #msg { padding: 16px; color: #B91C1C; font-size: 14px; }
</style></head>
<body>
<div id="box">
  <div id="view"></div>
  <div id="tools">
    <span id="pct"></span>
    <button id="zin" title="Zoom in">+</button>
    <button id="zout" title="Zoom out">&minus;</button>
    <button id="fit" title="Fit to view (double-click)">Fit</button>
  </div>
  <div id="hint">Ctrl/⌘ + wheel or pinch: zoom · Drag: pan · Double-click: fit</div>
</div>
<script type="module">
const DOT = __DOT__;
const ORTHO = __ORTHO__, TB = __TB__;
const box = document.getElementById("box"), view = document.getElementById("view");
let svg, vb0, vb;
try {
  const { Graphviz } = await import("__GVJS__");
  const gv = await Graphviz.load();
  view.innerHTML = gv.layout(DOT, "svg", "dot");
} catch (e) {
  view.innerHTML = "<div id='msg'>Could not render the schematic: " +
    String(e && e.message || e).replace(/</g, "&lt;") + "</div>";
}
svg = view.querySelector("svg");
if (svg) decorateGates(svg);
if (svg && ORTHO) orthogonalize(svg, TB);
if (svg) {
  const b = svg.viewBox.baseVal;
  vb0 = { x: b.x, y: b.y, w: b.width, h: b.height };
  svg.removeAttribute("width"); svg.removeAttribute("height");
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
  fit();
}
// Redraw every wire with horizontal and vertical segments only.  Graphviz's own route (laid out
// with splines=polyline) is kept as a guide: each leg between two of its vertices becomes
// "along the rank axis -> across in the gap between node columns -> along again".  Vertical runs
// in the same gap get separate tracks; branches of one net (same source pin) share a track, and
// T-junctions get a dot.
function orthogonalize(svg, tb) {
  const NS = "http://www.w3.org/2000/svg";
  // (u, v): u runs along the ranks (x for left->right, y for top->bottom), v across them
  const toUV = (x, y) => tb ? { u: y, v: x } : { u: x, v: y };
  const toXY = (p) => tb ? [p.v, p.u] : [p.u, p.v];
  const near = (a, b) => Math.abs(a - b) < 0.6;

  // node columns along u, and the gaps between them
  const spans = [], boxes = [];
  for (const g of svg.querySelectorAll("g.node")) {
    const b = g.getBBox();
    if (!(b.width > 0 && b.height > 0)) continue;
    spans.push(tb ? [b.y, b.y + b.height] : [b.x, b.x + b.width]);
    boxes.push(tb ? { u0: b.y, u1: b.y + b.height, v0: b.x, v1: b.x + b.width }
                  : { u0: b.x, u1: b.x + b.width, v0: b.y, v1: b.y + b.height });
  }
  spans.sort((a, b) => a[0] - b[0]);
  const cols = [];
  for (const [lo, hi] of spans) {
    const c = cols[cols.length - 1];
    if (c && lo < c[1] - 1) c[1] = Math.max(c[1], hi); else cols.push([lo, hi]);
  }
  const gaps = [];
  for (let i = 0; i + 1 < cols.length; i++) gaps.push({ lo: cols[i][1], hi: cols[i + 1][0], req: [] });

  // read Graphviz's routes
  const edges = [];
  for (const g of svg.querySelectorAll("g.edge")) {
    const path = g.querySelector("path");
    if (!path) continue;
    const n = (path.getAttribute("d").match(/-?[0-9]*\.?[0-9]+(e-?[0-9]+)?/g) || []).map(Number);
    const pts = [];
    for (let i = 0; i + 1 < n.length; i += 2) pts.push(toUV(n[i], n[i + 1]));
    if (pts.length < 2) continue;
    const verts = [pts[0]];
    for (let i = 3; i < pts.length; i += 3) verts.push(pts[i]);   // bezier joints
    if (pts.length % 3 !== 1) verts.push(pts[pts.length - 1]);
    const vs = verts.filter((p, i) => i === 0 || !(near(p.u, verts[i - 1].u) && near(p.v, verts[i - 1].v)));
    const net = Math.round(vs[0].u) + "," + Math.round(vs[0].v);
    edges.push({ g, path, vs, net, legs: [] });
  }

  // feedback wires (target before source along u): out to the right, round the parts in between
  // on a lane of their own above or below them, and into the target from the left
  let nBack = 0;
  for (const e of edges) {
    const a = e.vs[0], b = e.vs[e.vs.length - 1];
    if (!(b.u < a.u - 1)) continue;
    const k = nBack++;
    const within = boxes.filter(x => x.u1 > b.u - 1 && x.u0 < a.u + 1);
    const top = Math.min(a.v, b.v, ...within.map(x => x.v0)) - 12 - 7 * k;
    const bot = Math.max(a.v, b.v, ...within.map(x => x.v1)) + 12 + 7 * k;
    const lane = Math.abs(a.v - top) + Math.abs(b.v - top) <= Math.abs(a.v - bot) + Math.abs(b.v - bot)
      ? top : bot;
    const out = a.u + 8 + 5 * k, back = b.u - 8 - 5 * k;
    e.vs = [a, { u: out, v: a.v }, { u: out, v: lane }, { u: back, v: lane }, { u: back, v: b.v }, b];
    e.fixed = true;
  }

  // decide where each leg crosses over
  for (const e of edges) {
    if (e.fixed) { e.legs = e.vs.slice(1).map((b, i) => ({ a: e.vs[i], b, u: null })); continue; }
    for (let i = 0; i + 1 < e.vs.length; i++) {
      const a = e.vs[i], b = e.vs[i + 1];
      const leg = { a, b, u: null };
      e.legs.push(leg);
      if (near(a.v, b.v)) continue;                       // already straight
      const lo = Math.min(a.u, b.u), hi = Math.max(a.u, b.u);
      const inside = gaps.filter(g => g.lo >= lo - 1 && g.hi <= hi + 1);
      const gap = inside.length ? (b.u >= a.u ? inside[inside.length - 1] : inside[0]) : null;
      if (gap) gap.req.push({ leg, net: e.net, v1: a.v, v2: b.v });
      else leg.u = (a.u + b.u) / 2;
    }
  }
  // one track per net in each gap, spread evenly
  for (const g of gaps) {
    const byNet = new Map();
    for (const r of g.req) {
      if (!byNet.has(r.net)) byNet.set(r.net, { legs: [], start: r.v1, lo: Infinity });
      const t = byNet.get(r.net);
      t.legs.push(r.leg);
      t.lo = Math.min(t.lo, r.v1, r.v2);
    }
    const tracks = [...byNet.values()].sort((a, b) => a.start - b.start || a.lo - b.lo);
    const margin = Math.min(8, (g.hi - g.lo) / 4);
    const step = (g.hi - g.lo - 2 * margin) / (tracks.length + 1);
    tracks.forEach((t, k) => { for (const leg of t.legs) leg.u = g.lo + margin + step * (k + 1); });
  }

  // build the new paths
  const netSegs = new Map();
  for (const e of edges) {
    const P = [e.vs[0]];
    for (const leg of e.legs) {
      if (leg.u !== null) P.push({ u: leg.u, v: leg.a.v }, { u: leg.u, v: leg.b.v });
      P.push(leg.b);
    }
    const Q = [];                                         // drop duplicate / collinear points
    for (const p of P) {
      if (Q.length && near(Q[Q.length - 1].u, p.u) && near(Q[Q.length - 1].v, p.v)) continue;
      if (Q.length >= 2) {
        const a = Q[Q.length - 2], b = Q[Q.length - 1];
        if ((near(a.u, b.u) && near(b.u, p.u)) || (near(a.v, b.v) && near(b.v, p.v))) Q.pop();
      }
      Q.push(p);
    }
    const XY = Q.map(toXY);
    e.path.setAttribute("d", "M" + XY.map(p => p[0].toFixed(2) + "," + p[1].toFixed(2)).join(" L"));
    e.path.setAttribute("stroke-linejoin", "miter");
    if (!netSegs.has(e.net)) netSegs.set(e.net, { segs: [], color: e.path.getAttribute("stroke"),
                                                 width: +(e.path.getAttribute("stroke-width") || 1) });
    const segs = netSegs.get(e.net).segs;
    let best = null;
    for (let i = 0; i + 1 < XY.length; i++) {
      segs.push([XY[i], XY[i + 1]]);
      const along = tb ? Math.abs(XY[i + 1][1] - XY[i][1]) : Math.abs(XY[i + 1][0] - XY[i][0]);
      if (!best || along > best.len) best = { len: along, a: XY[i], b: XY[i + 1] };
    }
    // move the net label (xlabel) onto the longest straight run
    for (const t of e.g.querySelectorAll("text")) {
      if (!best) break;
      const mx = (best.a[0] + best.b[0]) / 2, my = (best.a[1] + best.b[1]) / 2;
      t.setAttribute("x", tb ? mx + 4 : mx);
      t.setAttribute("y", tb ? my + 3 : my - 4);
      t.setAttribute("text-anchor", tb ? "start" : "middle");
    }
  }

  // junction dots where three or more wire directions of one net meet
  const graph = svg.querySelector("g.graph") || svg;
  for (const { segs, color, width } of netSegs.values()) {
    const pts = new Map();
    for (const [a, b] of segs) for (const p of [a, b]) pts.set(p[0].toFixed(1) + "," + p[1].toFixed(1), p);
    for (const p of pts.values()) {
      const dirs = new Set();
      for (const [a, b] of segs) {
        const horiz = near(a[1], b[1]);
        const onLine = horiz ? near(p[1], a[1]) : near(p[0], a[0]);
        if (!onLine) continue;
        const k = horiz ? 0 : 1, lo = Math.min(a[k], b[k]), hi = Math.max(a[k], b[k]), c = p[k];
        if (c < lo - 0.6 || c > hi + 0.6) continue;
        if (c > lo + 0.6) dirs.add(horiz ? "W" : "N");
        if (c < hi - 0.6) dirs.add(horiz ? "E" : "S");
      }
      if (dirs.size >= 3) {
        const dot = document.createElementNS(NS, "circle");
        dot.setAttribute("cx", p[0]); dot.setAttribute("cy", p[1]);
        dot.setAttribute("r", Math.max(2.4, width * 1.3)); dot.setAttribute("fill", color || "#3F3F46");
        graph.appendChild(dot);
      }
    }
  }
}

// Replace the placeholder box of every gate (node id "hdlgate~TYPE~rows~pinWidth~name") with the
// distinctive-shape symbol plus short leads from the wire ends to the body.
function decorateGates(svg) {
  const NS = "http://www.w3.org/2000/svg";
  const STROKE = "#3F3F46";
  for (const g of svg.querySelectorAll('g[id^="hdlgate~"]')) {
    const [, type, rowsS, pwS] = g.id.split("~");
    const rows = +rowsS, pw = +pwS;
    const poly = g.querySelector("polygon");
    if (!poly) continue;
    const pts = poly.getAttribute("points").trim().split(/ +/).map(p => p.split(",").map(Number));
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y = Math.min(...ys), y1 = Math.max(...ys);
    const h = y1 - y, ym = y + h / 2;
    const inv = /^(NAND|NOR|XNOR|NOT)$/.test(type);
    const r = 3.5;                                   // inversion bubble radius
    const xe = inv ? x1 - 2 * r : x1;                // right end of the body
    const base = type.replace(/^N(?=AND|OR)/, "").replace(/^XN/, "X");
    let bx = x0;                                     // left edge of the body proper
    if (base === "XOR") bx = x0 + 6;
    const w = xe - bx, d = Math.min(w * 0.18, 8);
    let body;
    if (base === "AND") {
      body = `M${bx},${y} H${bx + w * 0.42} A${w * 0.58},${h / 2} 0 0 1 ${bx + w * 0.42},${y1} H${bx} Z`;
    } else if (base === "OR" || base === "XOR") {
      body = `M${bx},${y} Q${bx + w * 0.62},${y} ${xe},${ym} Q${bx + w * 0.62},${y1} ${bx},${y1} ` +
             `Q${bx + 2 * d},${ym} ${bx},${y} Z`;
    } else {                                         // NOT / BUF: triangle
      body = `M${bx},${y} L${xe},${ym} L${bx},${y1} Z`;
    }
    const parent = poly.parentNode;
    const add = (tag, attrs) => {
      const el = document.createElementNS(NS, tag);
      for (const k in attrs) el.setAttribute(k, attrs[k]);
      parent.appendChild(el);
      return el;
    };
    // leads: from each wire end to the body outline
    const curved = base === "OR" || base === "XOR";
    for (let i = 0; i < rows; i++) {
      const t = (i + 0.5) / rows, yi = y + h * t;
      const edge = curved ? x0 + 4 * d * t * (1 - t) : x0;
      add("line", { x1: x0 - pw, y1: yi, x2: edge + 0.5, y2: yi, stroke: STROKE, "stroke-width": 1 });
    }
    add("line", { x1: x1, y1: ym, x2: x1 + pw, y2: ym, stroke: STROKE, "stroke-width": 1 });
    add("path", { d: body, fill: poly.getAttribute("fill") || "#FFF4E0", stroke: STROKE,
                  "stroke-width": 1.4, "stroke-linejoin": "round" });
    if (base === "XOR") {
      add("path", { d: `M${x0},${y} Q${x0 + 2 * d},${ym} ${x0},${y1}`, fill: "none", stroke: STROKE,
                    "stroke-width": 1.4 });
    }
    if (inv) add("circle", { cx: x1 - r, cy: ym, r: r, fill: "#fff", stroke: STROKE, "stroke-width": 1.4 });
    poly.remove();
  }
}

function apply() {
  svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.w} ${vb.h}`);
  document.getElementById("pct").textContent = Math.round(100 * vb0.w / vb.w) + "%";
}
function fit() { vb = { ...vb0 }; apply(); }
function toSvg(cx, cy) {
  const p = svg.createSVGPoint(); p.x = cx; p.y = cy;
  return p.matrixTransform(svg.getScreenCTM().inverse());
}
function zoomAt(cx, cy, f) {
  const p = toSvg(cx, cy);
  const w = Math.min(vb0.w * 2, Math.max(vb0.w / 40, vb.w / f));
  const k = w / vb.w;
  vb = { x: p.x - (p.x - vb.x) * k, y: p.y - (p.y - vb.y) * k, w: w, h: vb.h * k };
  apply();
}
function zoomCenter(f) { const r = box.getBoundingClientRect(); zoomAt(r.left + r.width / 2, r.top + r.height / 2, f); }
if (svg) {
  box.addEventListener("wheel", (e) => {
    if (!(e.ctrlKey || e.metaKey)) return;      // plain wheel scrolls the page
    e.preventDefault();
    zoomAt(e.clientX, e.clientY, Math.exp(-e.deltaY * (e.deltaMode === 1 ? 0.05 : 0.0018)));
  }, { passive: false });
  let drag = null;
  box.addEventListener("pointerdown", (e) => {
    if (e.target.closest("#tools")) return;
    drag = { x: e.clientX, y: e.clientY }; box.classList.add("drag"); box.setPointerCapture(e.pointerId);
  });
  box.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const s = svg.getScreenCTM().a;
    vb.x -= (e.clientX - drag.x) / s; vb.y -= (e.clientY - drag.y) / s;
    drag = { x: e.clientX, y: e.clientY }; apply();
  });
  const end = () => { drag = null; box.classList.remove("drag"); };
  box.addEventListener("pointerup", end); box.addEventListener("pointercancel", end);
  box.addEventListener("dblclick", (e) => { if (!e.target.closest("#tools")) fit(); });
  document.getElementById("zin").onclick = () => zoomCenter(1.35);
  document.getElementById("zout").onclick = () => zoomCenter(1 / 1.35);
  document.getElementById("fit").onclick = fit;
}
</script></body></html>"""


def zoomable_graphviz(dot: str, height: int = 460, orthogonal: bool = False,
                      rankdir: str = "LR") -> None:
    """Show a Graphviz DOT graph with mouse-wheel zoom, drag-to-pan and fit.

    orthogonal=True redraws the edges with right-angle segments only; lay the graph out with
    splines=polyline for the best guide route.
    """
    data = json.dumps(dot).replace("</", "<\\/")  # keep "</TD>" etc. from closing the <script>
    html = (_HTML.replace("__GVJS__", GRAPHVIZ_JS).replace("__DOT__", data)
            .replace("__ORTHO__", "true" if orthogonal else "false")
            .replace("__TB__", "true" if rankdir == "TB" else "false"))
    components.html(html, height=height + 2)


_WAVE_HTML = r"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
  html, body { margin: 0; font-family: "Source Sans Pro", Helvetica, sans-serif; }
  #bar { display: flex; justify-content: flex-end; align-items: center; gap: 4px; height: 32px; }
  #bar button { font: 600 14px/1 inherit; min-width: 30px; height: 26px; border-radius: 6px;
                border: 1px solid #D4D4D8; background: #fff; color: #27272A; cursor: pointer;
                padding: 0 8px; }
  #bar button:hover { border-color: #FF4B4B; color: #FF4B4B; }
  #pct { font-size: 12px; color: #A1A1AA; margin-right: 6px; }
  #hint { font-size: 11px; color: #A1A1AA; margin-right: auto; }
  #box { cursor: grab; touch-action: none; user-select: none; border-radius: 10px; overflow: hidden; }
  #box.drag { cursor: grabbing; }
  #box svg { display: block; }
</style></head>
<body>
<div id="bar">
  <span id="hint">Ctrl/⌘ + wheel or pinch: zoom time axis · Drag / Shift + wheel: scroll · Double-click: fit</span>
  <span id="pct"></span>
  <button id="zin" title="Zoom in">+</button>
  <button id="zout" title="Zoom out">&minus;</button>
  <button id="fit" title="Show all steps">Fit</button>
  <button id="one" title="Default size">1:1</button>
</div>
<div id="box">__SVG__</div>
<script>
(function () {
  "use strict";
  const box = document.getElementById("box");
  const svg = box.querySelector("svg");
  const x0 = +svg.dataset.x0, step = +svg.dataset.step, sub = +svg.dataset.sub, n = +svg.dataset.n;
  const content = n * step;                       // waveform length at 1:1, in px
  svg.removeAttribute("viewBox");
  svg.setAttribute("width", "100%");
  const wave = svg.querySelector("#wave");
  const num = (el, a) => parseFloat(el.getAttribute(a));
  // remember the 1:1 geometry of everything that moves
  const lines = [...wave.querySelectorAll("line")].map(el => ({ el, x1: num(el, "x1"), x2: num(el, "x2") }));
  const polys = [...wave.querySelectorAll("polyline, polygon:not(.bus)")].map(el => ({
    el, pts: el.getAttribute("points").trim().split(/ +/).map(p => p.split(",").map(Number)) }));
  const hexes = [...wave.querySelectorAll("polygon.bus")].map(el => ({ el, h: el.dataset.hex.split(" ").map(Number) }));
  const texts = [...wave.querySelectorAll("text")].map(el => ({
    el, x: num(el, "x"), w: +(el.dataset.w || 0), need: +(el.dataset.need || 0), tick: el.classList.contains("tick") }));
  const seps = [...svg.querySelectorAll("#names line.sep")];
  const bg = svg.querySelector("#bg");
  let k = 1, off = 0, touched = false;   // until the user zooms, keep the initial fit

  const view = () => box.clientWidth;
  const fitK = () => Math.max(0.02, (view() - x0 - 16) / content);
  const X = (x) => x0 + (x - x0) * k + off;
  function clamp() {
    const minOff = Math.min(0, view() - 16 - x0 - content * k);
    off = Math.max(minOff, Math.min(0, off));
  }
  function draw() {
    clamp();
    const W = view();
    bg.setAttribute("width", W);
    for (const s of seps) s.setAttribute("x2", W - 8);
    for (const l of lines) { l.el.setAttribute("x1", X(l.x1)); l.el.setAttribute("x2", X(l.x2)); }
    for (const p of polys) p.el.setAttribute("points", p.pts.map(([x, y]) => X(x) + "," + y).join(" "));
    for (const { el, h } of hexes) {
      const [xa0, xb0, mid, hi, lo] = h, xa = X(xa0), xb = X(xb0), s = Math.min(4, (xb - xa) / 3);
      el.setAttribute("points", `${xa},${mid} ${xa + s},${hi} ${xb - s},${hi} ${xb},${mid} ${xb - s},${lo} ${xa + s},${lo}`);
    }
    const stepPx = step * sub * k;
    const every = Math.max(1, Math.ceil(22 / stepPx));          // thin out cycle numbers
    const nice = [1, 2, 5, 10, 20, 50, 100, 200, 500].find(m => m >= every) || every;
    texts.forEach((t, i) => {
      t.el.setAttribute("x", X(t.x));
      let show = true;
      if (t.tick) show = (+t.el.textContent) % nice === 0;
      else if (t.w) show = t.w * k >= t.need;
      t.el.setAttribute("visibility", show ? "visible" : "hidden");
    });
    document.getElementById("pct").textContent = Math.round(k * 100) + "%";
  }
  function zoomAt(cx, f) {
    touched = true;
    const r = box.getBoundingClientRect();
    const px = Math.max(x0, cx - r.left);                       // keep this time point still
    const t = (px - x0 - off) / k;
    k = Math.min(40, Math.max(Math.min(fitK(), 1) * 0.5, k * f));
    off = px - x0 - t * k;
    draw();
  }
  box.addEventListener("wheel", (e) => {
    const unit = e.deltaMode === 1 ? 16 : 1;
    if (e.ctrlKey || e.metaKey) {                 // zoom (a trackpad pinch arrives as ctrl+wheel)
      e.preventDefault();
      zoomAt(e.clientX, Math.exp(-e.deltaY * unit * 0.0018));
    } else if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {   // scroll along time
      e.preventDefault();
      touched = true; off -= (e.shiftKey ? e.deltaY : e.deltaX) * unit; draw();
    }                                             // plain vertical wheel scrolls the page
  }, { passive: false });
  let drag = null;
  box.addEventListener("pointerdown", (e) => {
    drag = e.clientX; box.classList.add("drag"); box.setPointerCapture(e.pointerId);
  });
  box.addEventListener("pointermove", (e) => {
    if (drag === null) return;
    touched = true; off += e.clientX - drag; drag = e.clientX; draw();
  });
  const end = () => { drag = null; box.classList.remove("drag"); };
  box.addEventListener("pointerup", end); box.addEventListener("pointercancel", end);
  box.addEventListener("dblclick", () => { k = fitK(); off = 0; draw(); });
  const mid = () => box.getBoundingClientRect().left + (x0 + view()) / 2;
  document.getElementById("zin").onclick = () => zoomAt(mid(), 1.5);
  document.getElementById("zout").onclick = () => zoomAt(mid(), 1 / 1.5);
  document.getElementById("fit").onclick = () => { k = fitK(); off = 0; draw(); };
  document.getElementById("one").onclick = () => { k = 1; off = 0; draw(); };
  const initial = () => { if (!touched) { k = Math.min(1, fitK()); off = 0; } draw(); };
  new ResizeObserver(initial).observe(box);                      // the frame gets its width late
  initial();
})();
</script></body></html>"""


def zoomable_waveform(svg: str, height: int) -> None:
    """Show a timing chart from hdlviz.wave.render_svg with time-axis zoom and scrolling."""
    components.html(_WAVE_HTML.replace("__SVG__", svg), height=height + 36)
