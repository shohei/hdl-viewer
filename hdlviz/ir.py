"""Language-neutral netlist IR shared by the Verilog/VHDL front-ends,
the schematic renderer and the code generators.

Nets are plain strings.  Names starting with "_" are auto-generated
(internal) nets that code generators may inline into expressions.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# ---------------------------------------------------------------- cell kinds
GATES = {"AND", "OR", "XOR", "NAND", "NOR", "XNOR"}          # A0..An-1 -> Y
UNARY = {"NOT", "BUF"}                                         # A -> Y
REDUCE = {"RAND", "ROR", "RXOR"}                               # A -> Y (1 bit)
ARITH = {"ADD", "SUB", "MUL", "DIV", "MOD", "SHL", "SHR"}      # A, B -> Y
COMPARE = {"EQ", "NE", "LT", "LE", "GT", "GE"}                 # A, B -> Y (1 bit)
OTHER = {"MUX", "CONST", "CONCAT", "SLICE", "INDEX", "DFF", "INST"}
ALL_TYPES = GATES | UNARY | REDUCE | ARITH | COMPARE | OTHER

COMMUTATIVE = GATES | {"ADD", "MUL", "EQ", "NE"}

SYMBOL = {  # IEC 60617 style symbols used in the schematic
    "AND": "&", "NAND": "&", "OR": "≥1", "NOR": "≥1", "XOR": "=1", "XNOR": "=1",
    "NOT": "1", "BUF": "1", "RAND": "&", "ROR": "≥1", "RXOR": "=1",
    "ADD": "+", "SUB": "−", "MUL": "×", "DIV": "÷", "MOD": "mod",
    "SHL": "<<", "SHR": ">>", "EQ": "=", "NE": "≠", "LT": "<", "LE": "≤",
    "GT": ">", "GE": "≥", "MUX": "MUX", "CONCAT": "{ }", "SLICE": "[ ]",
    "INDEX": "[i]", "DFF": "DFF",
}
INVERTED_OUTPUT = {"NAND", "NOR", "XNOR", "NOT"}


@dataclass
class Port:
    name: str
    direction: str  # input | output | inout
    width: int = 1


@dataclass
class Cell:
    name: str
    type: str
    inputs: dict[str, str] = field(default_factory=dict)   # pin -> net
    outputs: dict[str, str] = field(default_factory=dict)  # pin -> net
    params: dict = field(default_factory=dict)


@dataclass
class Module:
    name: str
    ports: list[Port] = field(default_factory=list)
    nets: dict[str, int] = field(default_factory=dict)      # net -> width
    cells: list[Cell] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)   # HDL parameters/generics (text)
    warnings: list[str] = field(default_factory=list)

    # ------------------------------------------------------------ helpers
    def port(self, name: str) -> Port | None:
        return next((p for p in self.ports if p.name == name), None)

    def width(self, net: str) -> int:
        return self.nets.get(net, 1)

    def drivers(self) -> dict[str, tuple[Cell, str]]:
        d: dict[str, tuple[Cell, str]] = {}
        for c in self.cells:
            for pin, net in c.outputs.items():
                d[net] = (c, pin)
        return d

    def sinks(self) -> dict[str, list[tuple[Cell, str]]]:
        s: dict[str, list[tuple[Cell, str]]] = {}
        for c in self.cells:
            for pin, net in c.inputs.items():
                s.setdefault(net, []).append((c, pin))
        return s

    def fanout(self) -> dict[str, int]:
        f: dict[str, int] = {}
        for c in self.cells:
            for net in c.inputs.values():
                f[net] = f.get(net, 0) + 1
        for p in self.ports:
            if p.direction != "input":
                f[p.name] = f.get(p.name, 0) + 1
        return f


# ------------------------------------------------------------------ widths
def output_width(ctype: str, in_widths: list[int], params: dict) -> int:
    if ctype in REDUCE or ctype in COMPARE or ctype == "INDEX":
        return 1
    if ctype == "CONST":
        return int(params.get("width", 1))
    if ctype == "CONCAT":
        return sum(in_widths) or 1
    if ctype == "SLICE":
        return abs(int(params["msb"]) - int(params["lsb"])) + 1
    if ctype == "MUX":
        return max(in_widths[1:] or [1])
    if ctype == "SHL" or ctype == "SHR":
        return in_widths[0] if in_widths else 1
    if ctype == "MUL":
        return sum(in_widths[:2]) if len(in_widths) >= 2 else 1
    return max(in_widths or [1])


def infer_widths(m: Module) -> None:
    """Fill in widths of nets that have no explicit width (e.g. drawn schematics).

    Widths only grow: forward from cell rules, and backward from buffers/registers
    that drive a wider (fixed) net, so a drawn `adder -> DFF -> 4-bit port` becomes 4 bits.
    """
    for p in m.ports:
        m.nets[p.name] = p.width
    fixed = set(m.nets)
    cur: dict[str, int] = {}

    def w(n: str) -> int:
        return m.nets[n] if n in fixed else cur.get(n, 1)

    def grow(n: str, v: int) -> bool:
        if n in fixed or v <= cur.get(n, 0):
            return False
        cur[n] = v
        return True

    for _ in range(2 * len(m.cells) + 4):
        changed = False
        for c in m.cells:
            if c.type == "INST":
                continue
            if c.type == "MUX":
                ws = [w(c.inputs[p]) for p in ("S", "A", "B") if p in c.inputs]
                if "S" not in c.inputs:
                    ws = [1] + ws
            else:
                ws = [w(n) for _, n in sorted(c.inputs.items())]
            out = next(iter(c.outputs.values()), None)
            if out is None:
                continue
            if c.type == "DFF":
                rule = max(w(c.inputs.get("D", out)), w(out))
            else:
                rule = output_width(c.type, ws, c.params)
            changed |= grow(out, rule)
            # backward: a buffer / register / same-width op feeding a wider net
            if c.type in ("BUF", "DFF") or c.type in ("ADD", "SUB", "MUL", "MUX") \
                    or c.type in GATES or c.type == "NOT":
                pins = {"BUF": ["A"], "DFF": ["D"], "NOT": ["A"], "MUX": ["A", "B"]}.get(
                    c.type, list(c.inputs) if c.type != "MUL" else [])
                for p in pins:
                    if p in c.inputs and w(c.inputs[p]) < w(out):
                        changed |= grow(c.inputs[p], w(out))
        if not changed:
            break
    for n, v in cur.items():
        m.nets[n] = v
    for c in m.cells:
        for n in list(c.inputs.values()) + list(c.outputs.values()):
            m.nets.setdefault(n, 1)


def collapse_buffers(m: Module) -> None:
    """Remove BUF cells whose input is an internal single-fanout net:
    the driver then drives the BUF's output net directly."""
    while True:
        drivers = m.drivers()
        fan = m.fanout()
        victim = None
        for c in m.cells:
            if c.type != "BUF":
                continue
            src, dst = c.inputs.get("A"), c.outputs.get("Y")
            if not src or not dst or not src.startswith("_") or fan.get(src, 0) != 1:
                continue
            if src in drivers:
                victim = (c, src, dst)
                break
        if not victim:
            return
        c, src, dst = victim
        m.cells.remove(c)
        drv, pin = drivers[src]
        drv.outputs[pin] = dst
        m.nets.pop(src, None)


def topo_levels(m: Module) -> dict[str, int]:
    """Longest-path level of each cell (inputs at level 0, DFFs break loops)."""
    drivers = m.drivers()
    level: dict[str, int] = {}

    def lv(cell: Cell, stack: set) -> int:
        if cell.name in level:
            return level[cell.name]
        if cell.name in stack:
            return 0
        stack.add(cell.name)
        best = 0
        for pin, net in cell.inputs.items():
            d = drivers.get(net)
            if d is None:
                continue
            dc = d[0]
            if dc.type == "DFF" and cell.type == "DFF":
                continue
            best = max(best, lv(dc, stack) + 1)
        stack.discard(cell.name)
        level[cell.name] = best
        return best

    for c in m.cells:
        lv(c, set())
    return level


def prune(m: Module) -> None:
    """Remove cells that only drive unused internal nets."""
    while True:
        fan = m.fanout()
        dead = [c for c in m.cells if c.type not in ("INST",) and c.outputs
                and all(n.startswith("_") and fan.get(n, 0) == 0 for n in c.outputs.values())]
        if not dead:
            break
        for c in dead:
            m.cells.remove(c)
            for n in c.outputs.values():
                m.nets.pop(n, None)
