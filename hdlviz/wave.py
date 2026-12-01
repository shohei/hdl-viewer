"""Timing chart (digital waveform) rendered as SVG."""
from __future__ import annotations

import html
from dataclasses import dataclass

COLORS = {"clock": "#C62828", "input": "#1D4ED8", "output": "#15803D", "reg": "#B45309",
          "wire": "#7C3AED"}
FILLS = {"clock": "#FDECEC", "input": "#DBEAFE", "output": "#DCFCE7", "reg": "#FEF3C7",
         "wire": "#EDE9FE"}
GRID = "#E4E4E7"
TEXT = "#27272A"
MUTED = "#71717A"


@dataclass
class Signal:
    name: str
    width: int
    values: list[int]
    kind: str = "input"  # clock | input | output | reg | wire


def fmt(v: int, width: int, radix: str) -> str:
    if radix == "bin":
        return format(v, f"0{width}b")
    if radix == "dec":
        return str(v)
    return format(v, f"0{(width + 3) // 4}X")


def _e(s) -> str:
    return html.escape(str(s))


def render_svg(signals: list[Signal], radix: str = "hex", step_w: int | None = None,
               sub: int = 1) -> str:
    """Waveforms; `sub` value slots make one numbered step (2 = half clock periods)."""
    n = max((len(s.values) for s in signals), default=0)
    if not signals or n == 0:
        return "<svg xmlns='http://www.w3.org/2000/svg' width='10' height='10'></svg>"
    label_w = max(90, 16 + 7 * max(len(s.name) + (len(f"[{s.width - 1}:0]") if s.width > 1 else 0)
                                   for s in signals))
    if step_w is None:
        widest = max((len(fmt((1 << s.width) - 1, s.width, radix)) for s in signals if s.width > 1),
                     default=1)
        need = max(30, 12 + 7 * widest) / sub           # room for the widest bus value
        step_w = int(max(need, min(80 / sub, (980 - label_w) / n)))  # fill ~1000 px if short
    row_h, pad_top, amp = 30, 26, 9
    width = label_w + n * step_w + 16
    gaps = sum(1 for a, b in zip(signals, signals[1:]) if a.kind != b.kind)
    height = pad_top + len(signals) * row_h + gaps * 8 + 10
    x0 = label_w
    # The waveform area (<g id='wave'>) stores time-axis coordinates so a viewer can rescale it
    # (zoom_view.zoomable_waveform); the names column (<g id='names'>) is drawn on top.
    out = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' "
           f"viewBox='0 0 {width} {height}' font-family='Source Sans Pro, Helvetica, sans-serif' "
           f"font-size='12' data-x0='{x0}' data-step='{step_w}' data-sub='{sub}' data-n='{n}'>",
           f"<defs><clipPath id='wclip'><rect x='{x0 - 4}' y='0' width='100000' height='{height}'/>"
           f"</clipPath></defs>",
           f"<rect id='bg' width='{width}' height='{height}' rx='10' fill='white'/>",
           "<g id='wave' clip-path='url(#wclip)'>"]
    names = []
    # time grid
    steps = (n + sub - 1) // sub
    grid = "#F5C2C2" if sub > 1 else GRID       # with a clock, grid lines mark rising edges
    for i in range(steps + 1):
        x = x0 + i * sub * step_w
        out.append(f"<line x1='{x}' y1='{pad_top - 6}' x2='{x}' y2='{height - 8}' stroke='{grid}' "
                   f"stroke-dasharray='3,3'/>")
        if i < steps:
            hide = "" if steps <= 40 or i % 5 == 0 else " visibility='hidden'"
            out.append(f"<text class='tick' x='{x + sub * step_w / 2}' y='{pad_top - 10}' "
                       f"fill='{MUTED}' font-size='10' text-anchor='middle'{hide}>{i}</text>")
    y = pad_top
    prev_kind = None
    for s in signals:
        if prev_kind is not None and s.kind != prev_kind:
            names.append(f"<line class='sep' x1='8' y1='{y + 3}' x2='{width - 8}' y2='{y + 3}' "
                         f"stroke='#D4D4D8'/>")
            y += 8
        prev_kind = s.kind
        mid = y + row_h / 2
        hi, lo = mid - amp, mid + amp
        col, fill = COLORS.get(s.kind, TEXT), FILLS.get(s.kind, "#F4F4F5")
        rng = f"<tspan fill='{MUTED}' font-size='10'> [{s.width - 1}:0]</tspan>" if s.width > 1 else ""
        names.append(f"<text x='12' y='{mid + 4}' fill='{TEXT}' font-weight='600'>"
                     f"{_e(s.name)}{rng}</text>")
        vals = s.values
        if s.width == 1:
            pts = []
            area = [f"{x0},{lo}"]
            for i, v in enumerate(vals):
                yy = hi if v else lo
                xa, xb = x0 + i * step_w, x0 + (i + 1) * step_w
                pts += [f"{xa},{yy}", f"{xb},{yy}"]
                area += [f"{xa},{yy}", f"{xb},{yy}"]
            area.append(f"{x0 + len(vals) * step_w},{lo}")
            out.append(f"<polygon points='{' '.join(area)}' fill='{fill}' opacity='0.7'/>")
            out.append(f"<polyline points='{' '.join(pts)}' fill='none' stroke='{col}' "
                       f"stroke-width='2' stroke-linejoin='miter'/>")
        else:
            i = 0
            while i < len(vals):
                j = i
                while j + 1 < len(vals) and vals[j + 1] == vals[i]:
                    j += 1
                xa, xb = x0 + i * step_w, x0 + (j + 1) * step_w
                k = min(4, (xb - xa) / 3)
                poly = (f"{xa},{mid} {xa + k},{hi} {xb - k},{hi} {xb},{mid} {xb - k},{lo} "
                        f"{xa + k},{lo}")
                label = fmt(vals[i], s.width, radix)
                out.append(f"<polygon class='bus' data-hex='{xa} {xb} {mid} {hi} {lo}' "
                           f"points='{poly}' fill='{fill}' stroke='{col}' stroke-width='1.4'>"
                           f"<title>{_e(s.name)} = {_e(label)}</title></polygon>")
                need = 7 * len(label) + 6
                hide = "" if need <= xb - xa else " visibility='hidden'"
                out.append(f"<text class='val' data-w='{xb - xa}' data-need='{need}' "
                           f"x='{(xa + xb) / 2}' y='{mid + 4}' fill='{TEXT}' text-anchor='middle' "
                           f"font-family='Source Code Pro, monospace' font-size='11'{hide}>"
                           f"{_e(label)}</text>")
                i = j + 1
        y += row_h
    out.append("</g>")
    out.append(f"<g id='names'><rect id='namesbg' x='0' y='0' width='{x0 - 4}' height='{height}' "
               f"rx='10' fill='white'/>" + "".join(names) + "</g>")
    out.append("</svg>")
    return "".join(out)
