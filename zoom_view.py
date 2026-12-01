"""Zoomable / pannable Graphviz view (rendered in the browser with Graphviz-WASM)."""
from __future__ import annotations

import json

import streamlit.components.v1 as components

GRAPHVIZ_JS = "https://cdn.jsdelivr.net/npm/@hpcc-js/wasm-graphviz@1.32.0/dist/index.js"

_HTML = """<!DOCTYPE html>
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
  <div id="hint">Wheel: zoom · Drag: pan · Double-click: fit</div>
</div>
<script type="module">
const DOT = __DOT__;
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
if (svg) {
  const b = svg.viewBox.baseVal;
  vb0 = { x: b.x, y: b.y, w: b.width, h: b.height };
  svg.removeAttribute("width"); svg.removeAttribute("height");
  svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
  fit();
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


def zoomable_graphviz(dot: str, height: int = 460) -> None:
    """Show a Graphviz DOT graph with mouse-wheel zoom, drag-to-pan and fit."""
    data = json.dumps(dot).replace("</", "<\\/")  # keep "</TD>" etc. from closing the <script>
    html = _HTML.replace("__GVJS__", GRAPHVIZ_JS).replace("__DOT__", data)
    components.html(html, height=height + 2)
