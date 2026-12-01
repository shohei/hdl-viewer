"""Zero-delay simulation of combinational modules (used for the timing chart)."""
from __future__ import annotations

import itertools
import random

from .ir import Module, topo_levels


def _mask(w: int) -> int:
    return (1 << w) - 1


def combinational_issue(m: Module, modules: dict[str, Module], _seen=None) -> str | None:
    """None if `m` (and every submodule it instantiates) is purely combinational."""
    seen = _seen or set()
    if m.name in seen:
        return f"recursive instantiation of '{m.name}'"
    seen = seen | {m.name}
    if any(c.type == "DFF" for c in m.cells):
        return f"'{m.name}' contains registers"
    if any("latch" in w.lower() for w in m.warnings):
        return f"'{m.name}' infers a latch"
    for c in m.cells:
        if c.type == "INST":
            sub = modules.get(c.params.get("module", ""))
            if sub is None:
                return f"submodule '{c.params.get('module')}' is not defined in this source"
            why = combinational_issue(sub, modules, seen)
            if why:
                return why
    return None


class CombSim:
    """Evaluates a combinational module for given input values (all nets, unsigned)."""

    def __init__(self, m: Module, modules: dict[str, Module]):
        self.m = m
        self.modules = modules
        lv = topo_levels(m)
        self.order = sorted(m.cells, key=lambda c: lv.get(c.name, 0))
        self.subs: dict[str, CombSim] = {}

    def _sub(self, name: str) -> "CombSim":
        if name not in self.subs:
            self.subs[name] = CombSim(self.modules[name], self.modules)
        return self.subs[name]

    def _cell(self, c, val: dict) -> dict:
        m = self.m
        t = c.type
        get = lambda p: val.get(c.inputs[p], 0) if p in c.inputs else 0  # noqa: E731
        if t == "INST":
            sub = self._sub(c.params["module"])
            res = sub.run({p: get(p) for p in c.inputs})
            return {net: res.get(p, 0) & _mask(m.width(net)) for p, net in c.outputs.items()}
        out = next(iter(c.outputs.values()))
        W = m.width(out)
        ordered = [c.inputs[k] for k in sorted(
            c.inputs, key=lambda k: int(k[1:]) if k[1:].isdigit() else 0)]
        if t in ("AND", "OR", "XOR", "NAND", "NOR", "XNOR"):
            r = _mask(W) if t in ("AND", "NAND") else 0
            for n in ordered:
                v = val.get(n, 0)
                r = r & v if t in ("AND", "NAND") else (r | v if t in ("OR", "NOR") else r ^ v)
            r = ~r if t in ("NAND", "NOR", "XNOR") else r
        elif t == "NOT":
            r = ~get("A")
        elif t == "BUF":
            r = get("A")
        elif t == "RAND":
            r = int(get("A") == _mask(m.width(c.inputs["A"])))
        elif t == "ROR":
            r = int(get("A") != 0)
        elif t == "RXOR":
            r = bin(get("A")).count("1") & 1
        elif t == "MUX":
            r = get("B") if get("S") & 1 else get("A")
        elif t == "CONST":
            r = c.params["value"]
        elif t == "CONCAT":
            r = 0
            for n in ordered:
                r = (r << m.width(n)) | (val.get(n, 0) & _mask(m.width(n)))
        elif t == "SLICE":
            lo, hi = sorted((c.params["msb"], c.params["lsb"]))
            r = (get("A") >> lo) & _mask(hi - lo + 1)
        elif t == "INDEX":
            r = (get("A") >> get("I")) & 1
        else:
            a, b = get("A"), get("B")
            r = {"ADD": lambda: a + b, "SUB": lambda: a - b, "MUL": lambda: a * b,
                 "DIV": lambda: a // b if b else 0, "MOD": lambda: a % b if b else 0,
                 "SHL": lambda: a << b if b < 64 else 0, "SHR": lambda: a >> b,
                 "EQ": lambda: int(a == b), "NE": lambda: int(a != b), "LT": lambda: int(a < b),
                 "LE": lambda: int(a <= b), "GT": lambda: int(a > b),
                 "GE": lambda: int(a >= b)}.get(t, lambda: 0)()
        return {out: r & _mask(W)}

    def run(self, inputs: dict[str, int]) -> dict[str, int]:
        """Value of every net for one input vector."""
        val = {p.name: inputs.get(p.name, 0) & _mask(p.width)
               for p in self.m.ports if p.direction == "input"}
        for _ in range(len(self.order) + 1):     # one pass suffices unless there are loops
            changed = False
            for c in self.order:
                for net, v in self._cell(c, val).items():
                    if val.get(net) != v:
                        val[net] = v
                        changed = True
            if not changed:
                break
        return val


def input_bits(m: Module) -> int:
    return sum(p.width for p in m.ports if p.direction == "input")


def exhaustive_vectors(m: Module) -> list[dict[str, int]]:
    ins = [p for p in m.ports if p.direction == "input"]
    if not ins:
        return [{}]
    return [dict(zip((p.name for p in ins), vals))
            for vals in itertools.product(*(range(1 << p.width) for p in ins))]


def random_vectors(m: Module, n: int, seed: int = 0) -> list[dict[str, int]]:
    rnd = random.Random(seed)
    ins = [p for p in m.ports if p.direction == "input"]
    return [{p.name: rnd.getrandbits(p.width) for p in ins} for _ in range(n)]


def simulate(m: Module, modules: dict[str, Module], vectors) -> list[dict[str, int]]:
    sim = CombSim(m, modules)
    return [sim.run(v) for v in vectors]
