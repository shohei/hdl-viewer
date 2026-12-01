"""Schematic editor model: components + wires drawn on the canvas <-> IR.

A *component* is a plain dict stored in Streamlit session state:
    {"kind": "IN" | "OUT" | <cell type> | "INST", "name": str, ...options}
A *wire* is (src_node, src_pin, dst_node, dst_pin).
"""
from __future__ import annotations

from .ir import (ARITH, COMPARE, GATES, REDUCE, SYMBOL, Cell, Module, Port,
                 collapse_buffers, infer_widths, topo_levels)

PALETTE = {
    "Ports": ["IN", "OUT"],
    "Logic gates": ["AND", "OR", "XOR", "NAND", "NOR", "XNOR", "NOT", "BUF"],
    "Reduction": ["RAND", "ROR", "RXOR"],
    "Arithmetic": ["ADD", "SUB", "MUL", "SHL", "SHR"],
    "Comparison": ["EQ", "NE", "LT", "LE", "GT", "GE"],
    "Wiring": ["MUX", "CONST", "CONCAT", "SLICE"],
    "Sequential": ["DFF"],
    "Hierarchy": ["INST"],
}
KIND_LABEL = {
    "IN": "Input port", "OUT": "Output port", "AND": "AND gate", "OR": "OR gate",
    "XOR": "XOR gate", "NAND": "NAND gate", "NOR": "NOR gate", "XNOR": "XNOR gate",
    "NOT": "Inverter (NOT)", "BUF": "Buffer", "RAND": "Reduction AND", "ROR": "Reduction OR",
    "RXOR": "Reduction XOR", "ADD": "Adder (+)", "SUB": "Subtractor (−)", "MUL": "Multiplier (×)",
    "SHL": "Shift left (<<)", "SHR": "Shift right (>>)", "EQ": "Equal (==)", "NE": "Not equal (!=)",
    "LT": "Less than (<)", "LE": "Less or equal (<=)", "GT": "Greater than (>)",
    "GE": "Greater or equal (>=)", "MUX": "2:1 Multiplexer", "CONST": "Constant",
    "CONCAT": "Concatenation { }", "SLICE": "Bit slice [m:l]", "DFF": "D flip-flop (register)",
    "INST": "Submodule instance",
}
PREFIX = {"IN": "in", "OUT": "out", "INST": "u", "DFF": "r", "CONST": "k", "MUX": "mux"}


def default_name(kind: str, existing: set[str]) -> str:
    base = PREFIX.get(kind, kind.lower())
    k = 1
    while f"{base}{k}" in existing:
        k += 1
    return f"{base}{k}"


def in_pins(c: dict) -> list[str]:
    k = c["kind"]
    if k == "IN" or k == "CONST":
        return []
    if k == "OUT":
        return ["in"]
    if k in GATES:
        return [f"A{i}" for i in range(int(c.get("n_inputs", 2)))]
    if k == "CONCAT":
        return [f"I{i}" for i in range(int(c.get("n_inputs", 2)))]
    if k in ("NOT", "BUF", "SLICE") or k in REDUCE:
        return ["A"]
    if k == "MUX":
        return ["S", "A", "B"]
    if k in ARITH or k in COMPARE:
        return ["A", "B"]
    if k == "DFF":
        pins = ["D", "CLK"]
        if c.get("enable"):
            pins.append("EN")
        if c.get("reset", "none") != "none":
            pins.append("RST")
        return pins
    if k == "INST":
        return [p.strip() for p in c.get("inputs", "").split(",") if p.strip()]
    return []


def out_pins(c: dict) -> list[str]:
    k = c["kind"]
    if k == "IN":
        return ["out"]
    if k == "OUT":
        return []
    if k == "DFF":
        return ["Q"]
    if k == "INST":
        return [p.strip() for p in c.get("outputs", "").split(",") if p.strip()]
    return ["Y"]


PIN_HINT = {("MUX", "A"): "A (sel=0)", ("MUX", "B"): "B (sel=1)", ("MUX", "S"): "S (select)",
            ("DFF", "CLK"): "CLK", ("DFF", "D"): "D", ("DFF", "EN"): "EN", ("DFF", "RST"): "RST"}

ORDERED_KINDS = {"MUX", "DFF", "INST", "SUB", "SHL", "SHR", "LT", "LE", "GT", "GE", "CONCAT"}


def pin_matters(c: dict) -> bool:
    """True if the user should care which input pin a wire lands on."""
    return c["kind"] in ORDERED_KINDS


def node_markdown(c: dict) -> str:
    k = c["kind"]
    name = c["name"]
    if k == "IN":
        w = int(c.get("width", 1))
        return f"▶ **{name}**" + (f" [{w - 1}:0]" if w > 1 else "")
    if k == "OUT":
        w = int(c.get("width", 1))
        return f"**{name}** ▶" + (f" [{w - 1}:0]" if w > 1 else "")
    if k == "CONST":
        return f"**{int(c.get('width', 1))}'d{int(c.get('value', 0))}**"
    if k == "SLICE":
        return f"**[{c.get('msb', 0)}:{c.get('lsb', 0)}]**  \n`{name}`"
    if k == "INST":
        return f"**{c.get('module', 'sub')}**  \n`{name}`"
    if k == "DFF":
        extra = []
        if c.get("enable"):
            extra.append("EN")
        if c.get("reset", "none") != "none":
            extra.append(f"{c['reset']} RST")
        return "**DFF**" + (f" ({', '.join(extra)})" if extra else "") + f"  \n`{name}`"
    sym = SYMBOL.get(k, k)
    return f"**{k}** {sym}  \n`{name}`"


def to_module(name: str, comps: dict[str, dict], wires: list[tuple]) -> Module:
    """Build an IR module from canvas components and wires."""
    m = Module(name or "top")
    for nid, c in comps.items():
        if c["kind"] in ("IN", "OUT"):
            direction = "input" if c["kind"] == "IN" else "output"
            m.ports.append(Port(c["name"], direction, int(c.get("width", 1))))

    def net_of(nid: str, pin: str) -> str:
        c = comps[nid]
        if c["kind"] == "IN":
            return c["name"]
        if c.get("net"):
            return c["net"]
        if c["kind"] == "INST":
            return f"_{c['name']}_{pin}"
        return f"_{c['name']}"

    cells: dict[str, Cell] = {}
    for nid, c in comps.items():
        k = c["kind"]
        if k in ("IN", "OUT"):
            continue
        params: dict = {}
        if k == "CONST":
            params = {"value": int(c.get("value", 0)), "width": int(c.get("width", 1))}
        elif k == "SLICE":
            params = {"msb": int(c.get("msb", 0)), "lsb": int(c.get("lsb", 0))}
        elif k == "DFF":
            params = {"edge": c.get("edge", "pos")}
            if c.get("reset", "none") != "none":
                params.update(reset=c["reset"], rst_active=int(c.get("rst_active", 1)),
                              rst_value=int(c.get("rst_value", 0)))
        elif k == "INST":
            params = {"module": c.get("module", "submodule"), "parameters": {},
                      "pin_order": in_pins(c) + out_pins(c)}
            for kv in str(c.get("parameters", "")).split(","):
                if "=" in kv:
                    a, b = kv.split("=", 1)
                    params["parameters"][a.strip()] = b.strip()
        outs = {p: net_of(nid, p) for p in out_pins(c)}
        if int(c.get("out_width", 0) or 0) > 0 and k not in ("INST", "CONST"):
            for net in outs.values():
                m.nets[net] = int(c["out_width"])
        for pin, w in (c.get("pin_widths") or {}).items():
            if pin in outs:
                m.nets[outs[pin]] = int(w)
        cell = Cell(c["name"], "INST" if k == "INST" else k, {}, outs, params)
        cells[nid] = cell
        m.cells.append(cell)

    seen_dst: dict[tuple, str] = {}
    for src, spin, dst, dpin in wires:
        if src not in comps or dst not in comps:
            continue
        if not spin or not dpin:
            m.warnings.append(f"Wire into '{comps[dst]['name']}' has no pin assigned.")
            continue
        net = net_of(src, spin)
        key = (dst, dpin)
        if key in seen_dst:
            m.warnings.append(f"Pin {dpin} of '{comps[dst]['name']}' has several drivers; "
                              f"using '{net}'.")
        seen_dst[key] = net
        dc = comps[dst]
        if dc["kind"] == "OUT":
            m.cells.append(Cell(f"_out_{dc['name']}", "BUF", {"A": net}, {"Y": dc["name"]}))
        else:
            cells[dst].inputs[dpin] = net

    # sanity checks
    for nid, c in comps.items():
        if c["kind"] in ("IN", "OUT"):
            continue
        missing = [p for p in in_pins(c) if p not in cells[nid].inputs]
        if missing and c["kind"] != "INST":
            m.warnings.append(f"'{c['name']}' ({c['kind']}): unconnected input(s) {', '.join(missing)}.")
        if c["kind"] == "DFF" and "CLK" not in cells[nid].inputs:
            cells[nid].inputs["CLK"] = "_noclk"
    names = [c["name"] for c in comps.values()]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        m.warnings.append(f"Duplicate component name(s): {', '.join(sorted(dup))}.")
    infer_widths(m)
    collapse_buffers(m)
    infer_widths(m)
    return m


def from_module(m: Module) -> tuple[dict[str, dict], list[tuple], dict[str, tuple[float, float]]]:
    """Convert an IR module into canvas components, wires and positions."""
    comps: dict[str, dict] = {}
    pos: dict[str, tuple[float, float]] = {}
    wires: list[tuple] = []
    k = 0

    def nid() -> str:
        nonlocal k
        k += 1
        return f"n{k}"

    port_node: dict[str, str] = {}
    for p in m.ports:
        i = nid()
        comps[i] = {"kind": "IN" if p.direction != "output" else "OUT", "name": p.name, "width": p.width}
        port_node[p.name] = i

    levels = topo_levels(m)
    cell_node: dict[str, str] = {}
    used_names = {p.name for p in m.ports}
    drivers = m.drivers()
    for c in m.cells:
        i = nid()
        cell_node[c.name] = i
        name = c.name.lstrip("_") or "c"
        base, j = name, 1
        while name in used_names:
            j += 1
            name = f"{base}_{j}"
        used_names.add(name)
        comp: dict = {"kind": c.type, "name": name}
        if c.type in GATES or c.type == "CONCAT":
            comp["n_inputs"] = len(c.inputs)
        elif c.type == "CONST":
            comp.update(value=c.params["value"], width=c.params["width"])
        elif c.type == "SLICE":
            comp.update(msb=c.params["msb"], lsb=c.params["lsb"])
        elif c.type == "DFF":
            comp.update(edge=c.params.get("edge", "pos"), enable="EN" in c.inputs,
                        reset=c.params.get("reset", "none") if "RST" in c.inputs else "none",
                        rst_active=c.params.get("rst_active", 1), rst_value=c.params.get("rst_value", 0))
        elif c.type == "INST":
            order = c.params.get("pin_order") or []
            ins = [p for p in order if p in c.inputs] + [p for p in c.inputs if p not in order]
            outs = [p for p in order if p in c.outputs] + [p for p in c.outputs if p not in order]
            comp.update(module=c.params.get("module", "sub"), inputs=", ".join(ins),
                        outputs=", ".join(outs),
                        parameters=", ".join(f"{a}={b}" for a, b in
                                             (c.params.get("parameters") or {}).items()))
        for net in c.outputs.values():
            if not net.startswith("_") and m.port(net) is None:
                comp["net"] = net
        if c.type == "INST":
            comp["pin_widths"] = {p: m.width(n) for p, n in c.outputs.items()}
        elif c.type != "CONST" and c.outputs:
            comp["out_width"] = m.width(next(iter(c.outputs.values())))
        comps[i] = comp

    for c in m.cells:
        for pin, net in c.inputs.items():
            src = _source(m, net, drivers, port_node, cell_node)
            if src:
                wires.append((src[0], src[1], cell_node[c.name], pin))
    for p in m.ports:
        if p.direction == "output" and p.name in drivers:
            dc, dp = drivers[p.name]
            wires.append((cell_node[dc.name], dp, port_node[p.name], "in"))

    maxlvl = max(levels.values(), default=0)
    col: dict[int, int] = {}
    for c in m.cells:
        lv = levels.get(c.name, 0) + 1
        row = col.get(lv, 0)
        col[lv] = row + 1
        pos[cell_node[c.name]] = (lv * 230.0, row * 110.0 + 20)
    ri = ro = 0
    for p in m.ports:
        if p.direction == "output":
            pos[port_node[p.name]] = ((maxlvl + 2) * 230.0, ro * 90.0 + 20)
            ro += 1
        else:
            pos[port_node[p.name]] = (0.0, ri * 90.0 + 20)
            ri += 1
    return comps, wires, pos


def _source(m, net, drivers, port_node, cell_node):
    p = m.port(net)
    if p is not None and p.direction != "output":
        return port_node[net], "out"
    d = drivers.get(net)
    if d is None:
        return None
    return cell_node[d[0].name], d[1]
