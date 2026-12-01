"""IR -> Graphviz DOT schematic (IEC 60617 style rectangular symbols)."""
from __future__ import annotations

import html

from .ir import ARITH, COMPARE, GATES, INVERTED_OUTPUT, REDUCE, SYMBOL, Cell, Module

FILL = {
    "gate": "#FFF4E0", "arith": "#E3F0FF", "cmp": "#E8F6F3", "mux": "#FDECEF",
    "dff": "#E7F5E1", "inst": "#EEE8FA", "wire": "#F4F4F5",
}
STROKE = "#3F3F46"
CLOCK = "#C62828"
BUS = "#1D4ED8"


def _family(t: str) -> str:
    if t in GATES or t in ("NOT", "BUF") or t in REDUCE:
        return "gate"
    if t in ARITH:
        return "arith"
    if t in COMPARE:
        return "cmp"
    if t == "MUX":
        return "mux"
    if t == "DFF":
        return "dff"
    if t == "INST":
        return "inst"
    return "wire"


def _q(s: str) -> str:
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _e(s) -> str:
    return html.escape(str(s))


def _rng(w: int) -> str:
    return f" [{w - 1}:0]" if w > 1 else ""


def _sort_pins(pins):
    def key(p):
        order = {"S": -1, "D": 0, "EN": 1, "RST": 2, "CLK": 3}
        if p in order:
            return (order[p], 0)
        if p[1:].isdigit():
            return (5, int(p[1:]))
        return (4, 0)
    return sorted(pins, key=key)


SHAPED = GATES | {"NOT", "BUF"}  # drawn with distinctive (ANSI) shapes when gate_style="ansi"
PIN_W = 12                       # width reserved for each input/output lead


class Renderer:
    def __init__(self, m: Module, rankdir="LR", splines="spline", show_names=True,
                 show_widths=True, highlight: set[str] | None = None, gate_style: str = "iec"):
        self.m = m
        # "ansi": gates get a placeholder box that the browser viewer replaces with the
        # distinctive gate outline (see zoom_view.py). Only for left-to-right layouts.
        self.ansi = gate_style == "ansi" and rankdir == "LR"
        self.rankdir = rankdir
        self.splines = splines
        self.show_names = show_names
        self.show_widths = show_widths
        self.highlight = highlight or set()
        self.drivers = m.drivers()
        self.ports = {p.name: p for p in m.ports}
        self.clock_nets = {c.inputs.get("CLK") for c in m.cells if c.type == "DFF"}

    # -- node ids
    @staticmethod
    def cid(c: Cell) -> str:
        return "c_" + c.name

    @staticmethod
    def pid(name: str) -> str:
        return "p_" + name

    def source(self, net: str, seen=None):
        """(node, port, net-name-for-label) of whatever drives `net`."""
        seen = seen or set()
        if net in self.ports and self.ports[net].direction != "output":
            return self.pid(net), None
        d = self.drivers.get(net)
        if d is None:
            if net in self.ports:  # output port read back but undriven
                return None, None
            return "u_" + net, None
        c, pin = d
        if c.type == "BUF" and net not in seen:
            seen.add(net)
            return self.source(c.inputs["A"], seen)
        return self.cid(c), "o_" + pin

    # -- cell labels
    def gate_label(self, c: Cell) -> str:
        """Invisible pin cells around one filled body cell; the viewer redraws the body."""
        t = c.type
        ins = _sort_pins(list(c.inputs))
        rows = max(len(ins), 1)
        row_h = 16 if rows > 2 else 18
        h = max(row_h * rows, 30 if t not in ("NOT", "BUF") else 26)
        w = 30 if t in ("NOT", "BUF") else max(38, round(h * 0.9))
        row = h // rows
        fill = "#FFE066" if c.name in self.highlight else FILL["gate"]
        out_pin = next(iter(c.outputs))
        cells = []
        for i in range(rows):
            pin = f' PORT="i_{_e(ins[i])}"' if i < len(ins) else ""
            mid = ""
            if i == 0:
                mid = (f'<TD ROWSPAN="{rows}" BGCOLOR="{fill}" WIDTH="{w}" HEIGHT="{row * rows}">'
                       f'</TD><TD ROWSPAN="{rows}" PORT="o_{_e(out_pin)}" WIDTH="{PIN_W}"></TD>')
            cells.append(f'<TR><TD{pin} WIDTH="{PIN_W}" HEIGHT="{row}" FIXEDSIZE="TRUE"></TD>{mid}</TR>')
        return ('<<TABLE BORDER="0" CELLBORDER="0" CELLSPACING="0" CELLPADDING="0">'
                + "".join(cells) + "</TABLE>>")

    def cell_label(self, c: Cell) -> str:
        t = c.type
        fam = _family(t)
        fill = FILL[fam]
        if c.name in self.highlight:
            fill = "#FFE066"
        ins = _sort_pins(list(c.inputs))
        outs = list(c.outputs)
        if t == "INST":
            order = c.params.get("pin_order") or []
            ins = [p for p in order if p in c.inputs] + [p for p in c.inputs if p not in order]
            outs = [p for p in order if p in c.outputs] + [p for p in c.outputs if p not in order]
        show_pins = t in ("MUX", "DFF", "INST", "SUB", "DIV", "MOD", "SHL", "SHR", "LT", "LE",
                          "GT", "GE", "INDEX", "CONCAT")
        title = SYMBOL.get(t, t)
        sub = ""
        if t == "INST":
            title = c.params.get("module", "?")
            sub = c.name
        elif t == "DFF":
            title = "DFF"
            p = c.params
            bits = []
            if "RST" in c.inputs:
                bits.append(("async" if p.get("reset", "async") == "async" else "sync") +
                            f" rst={p.get('rst_value', 0)}")
            sub = ", ".join(bits)
        elif t == "SLICE":
            msb, lsb = c.params["msb"], c.params["lsb"]
            title = f"[{msb}]" if msb == lsb else f"[{msb}:{lsb}]"
        elif t in REDUCE:
            sub = "reduce"
        rows = max(len(ins), len(outs), 1)
        pin_w = "14" if not show_pins else "20"

        def in_cell(i):
            if i >= len(ins):
                return f'<TD WIDTH="{pin_w}"></TD>'
            p = ins[i]
            label = p
            if t == "DFF" and p == "CLK":
                label = "▷" + ("" if c.params.get("edge", "pos") == "pos" else "○")
            elif t == "MUX" and p in ("A", "B"):
                label = "0" if p == "A" else "1"
            elif t == "CONCAT":
                label = ""
            elif t in ("SUB", "DIV", "MOD", "SHL", "SHR", "LT", "LE", "GT", "GE"):
                label = p.lower()
            txt = _e(label) if show_pins else ""
            inner = f'<FONT POINT-SIZE="9" COLOR="#52525B">{txt}</FONT>' if txt else ""
            return f'<TD PORT="i_{_e(p)}" ALIGN="LEFT" WIDTH="{pin_w}">{inner}</TD>'

        def out_cell(i):
            if i >= len(outs):
                return f'<TD WIDTH="{pin_w}"></TD>'
            p = outs[i]
            txt = _e(p) if t in ("DFF", "INST") else ""
            bubble = "○" if t in INVERTED_OUTPUT else ""
            inner = f'<FONT POINT-SIZE="9" COLOR="#52525B">{txt}</FONT>' if txt else ""
            return f'<TD PORT="o_{_e(p)}" ALIGN="RIGHT" WIDTH="{pin_w}">{inner}{bubble}</TD>'

        center = f'<B>{_e(title)}</B>'
        if sub:
            center += f'<BR/><FONT POINT-SIZE="8" COLOR="#71717A">{_e(sub)}</FONT>'
        min_h = max(18 * rows, 34)
        width = "46" if fam == "gate" else "60"
        rows_html = []
        for i in range(rows):
            mid = ""
            if i == 0:
                mid = (f'<TD ROWSPAN="{rows}" WIDTH="{width}" HEIGHT="{min_h}" '
                       f'CELLPADDING="4">{center}</TD>')
            rows_html.append(f"<TR>{in_cell(i)}{mid}{out_cell(i)}</TR>")
        # Pin cells sit inside the bordered box so wires end exactly on the symbol outline.
        return (f'<<TABLE BORDER="1" COLOR="{STROKE}" BGCOLOR="{fill}" CELLBORDER="0" '
                'CELLSPACING="0" CELLPADDING="1">'
                + "".join(rows_html) + "</TABLE>>")

    # -- graph
    def dot(self) -> str:
        m = self.m
        g = [f"digraph {_q(m.name)} {{",
             f'  graph [rankdir={self.rankdir}, splines={self.splines}, nodesep=0.35, ranksep=0.6, '
             f'bgcolor="white", fontname="Helvetica", pad=0.3];',
             '  node [fontname="Helvetica", fontsize=11];',
             f'  edge [arrowhead=none, color="{STROKE}", fontname="Helvetica", fontsize=9, fontcolor="#52525B"];']
        tail = ":e" if self.rankdir == "LR" else ":s"
        head = ":w" if self.rankdir == "LR" else ":n"
        # ports
        ins = [p for p in m.ports if p.direction != "output"]
        outs = [p for p in m.ports if p.direction == "output"]
        for p in ins:
            shape = "cds" if p.direction == "input" else "hexagon"
            g.append(f'  {_q(self.pid(p.name))} [shape={shape}, style=filled, fillcolor="#DBEAFE", '
                     f'color="#1E40AF", label={_q(p.name + _rng(p.width))}];')
        for p in outs:
            g.append(f'  {_q(self.pid(p.name))} [shape=cds, style=filled, fillcolor="#DCFCE7", '
                     f'color="#166534", label={_q(p.name + _rng(p.width))}];')
        if ins:
            g.append("  { rank=source; " + " ".join(_q(self.pid(p.name)) for p in ins) + " }")
        if outs:
            g.append("  { rank=sink; " + " ".join(_q(self.pid(p.name)) for p in outs) + " }")
        # cells
        undriven = set()
        for c in m.cells:
            if c.type == "BUF":
                continue
            if c.type == "CONST":
                w = int(c.params["width"])
                v = c.params["value"]
                txt = f"{w}'d{v}" if w > 1 else f"1'b{v}"
                g.append(f'  {_q(self.cid(c))} [shape=plaintext, fontsize=9, fontcolor="#7C3AED", '
                         f'label={_q(txt)}, margin=0, height=0.2];')
                continue
            if self.ansi and c.type in SHAPED:
                rows = max(len(c.inputs), 1)
                gid = f"hdlgate~{c.type}~{rows}~{PIN_W}~{c.name}"
                g.append(f"  {_q(self.cid(c))} [shape=plain, id={_q(gid)}, "
                         f"tooltip={_q(c.name + ' (' + c.type + ')')}, label={self.gate_label(c)}];")
                continue
            g.append(f"  {_q(self.cid(c))} [shape=plain, label={self.cell_label(c)}];")
        # edges
        def edge(net, dst_node, dst_port, src_net_for_label=None):
            src, sport = self.source(net)
            if src is None:
                return
            if src.startswith("u_"):
                undriven.add(net)
            a = _q(src) + (f":{_q(sport)}" if sport else "") + tail
            b = _q(dst_node) + (f":{_q(dst_port)}" if dst_port else "") + head
            attrs = []
            w = m.width(net)
            label = ""
            if self.show_names:
                names = [n for n in (net, src_net_for_label) if n and not n.startswith("_")
                         and n not in self.ports]
                if names:
                    label = names[0]
            if self.show_widths and w > 1:
                label = (label + " " if label else "") + f"/{w}"
            if label:
                attrs.append(f"xlabel={_q(label)}")
            if w > 1:
                attrs.append(f'penwidth=2.2, color="{BUS}"')
            if net in self.clock_nets:
                attrs.append(f'color="{CLOCK}", style=dashed')
            g.append(f"  {a} -> {b}" + (f" [{', '.join(attrs)}]" if attrs else "") + ";")

        for c in m.cells:
            if c.type == "BUF":
                continue
            for pin, net in c.inputs.items():
                edge(net, self.cid(c), "i_" + pin)
        for p in outs:
            if p.name in self.drivers:
                d = self.drivers[p.name][0]
                if d.type == "BUF":
                    edge(d.inputs["A"], self.pid(p.name), None, d.inputs["A"])
                else:
                    edge(p.name, self.pid(p.name), None)
        for net in sorted(undriven):
            g.append(f'  {_q("u_" + net)} [shape=plaintext, fontcolor="#B91C1C", '
                     f'label={_q(net + " ?")}];')
        g.append("}")
        return "\n".join(g)


def to_dot(m: Module, **kw) -> str:
    return Renderer(m, **kw).dot()
