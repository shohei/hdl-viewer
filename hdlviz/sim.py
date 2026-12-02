"""Zero-delay simulation of combinational modules (used for the timing chart)."""
from __future__ import annotations

import itertools
import random

from .ir import Cell, Module, Port, topo_levels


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


# ---------------------------------------------------------------- hierarchy
def flatten(m: Module, modules: dict[str, Module], prefix: str = "") -> Module:
    """Copy of `m` with every submodule instance inlined (nets named 'inst.net')."""
    flat = Module(m.name, [Port(p.name, p.direction, p.width) for p in m.ports], dict(m.nets),
                  [], dict(m.params), list(m.warnings))
    for p in m.ports:
        flat.nets.setdefault(p.name, p.width)
    for c in m.cells:
        if c.type != "INST":
            flat.cells.append(Cell(c.name, c.type, dict(c.inputs), dict(c.outputs), dict(c.params)))
            continue
        sub = flatten(modules[c.params["module"]], modules)
        rename: dict[str, str] = {}
        for p in sub.ports:
            if p.direction == "input" and p.name in c.inputs:
                rename[p.name] = c.inputs[p.name]
            elif p.direction != "input" and p.name in c.outputs:
                rename[p.name] = c.outputs[p.name]
        def nm(net: str, _r=rename, _i=c.name) -> str:
            return _r.get(net, f"{_i}.{net}")
        for net, w in sub.nets.items():
            flat.nets.setdefault(nm(net), w)
        for p in sub.ports:  # unconnected input pins read 0
            if p.direction == "input" and p.name not in c.inputs:
                flat.cells.append(Cell(f"{c.name}.{p.name}_tie", "CONST", {},
                                       {"Y": nm(p.name)}, {"value": 0, "width": p.width}))
        for sc in sub.cells:
            flat.cells.append(Cell(f"{c.name}.{sc.name}", sc.type,
                                   {k: nm(v) for k, v in sc.inputs.items()},
                                   {k: nm(v) for k, v in sc.outputs.items()}, dict(sc.params)))
    return flat


# ---------------------------------------------------------------- sequential
def sequential_issue(m: Module, modules: dict[str, Module]) -> str | None:
    """None if `m` can be simulated cycle by cycle with a single clock input."""
    for c in m.cells:
        if c.type == "INST" and c.params.get("module") not in modules:
            return f"submodule '{c.params.get('module')}' is not defined in this source"
    try:
        f = flatten(m, modules)
    except RecursionError:
        return "recursive instantiation"
    if any("latch" in w.lower() for w in f.warnings):
        return "it infers a latch"
    clocks = {c.inputs.get("CLK") for c in f.cells if c.type == "DFF"}
    if None in clocks or any(n and n.startswith("_noclk") for n in clocks):
        return "a register has no clock"
    ins = {p.name for p in m.ports if p.direction == "input"}
    if not clocks <= ins:
        return "a register is clocked by internal logic (gated or derived clock)"
    if len(clocks) > 1:
        return "it uses more than one clock (" + ", ".join(sorted(clocks)) + ")"
    return None


def clock_port(m: Module, modules: dict[str, Module]) -> str | None:
    f = flatten(m, modules)
    return next((c.inputs["CLK"] for c in f.cells if c.type == "DFF"), None)


def reset_ports(m: Module, modules: dict[str, Module]) -> dict[str, int]:
    """Input ports used as resets -> active level (from register resets, else by name)."""
    f = flatten(m, modules)
    ins = {p.name: p for p in m.ports if p.direction == "input"}
    found = {c.inputs["RST"]: int(c.params.get("rst_active", 1))
             for c in f.cells if c.type == "DFF" and c.inputs.get("RST") in ins}
    for name, p in ins.items():
        low = name.lower()
        if name not in found and p.width == 1 and any(k in low for k in ("rst", "reset", "clr")):
            active_low = low.endswith(("n", "_b", "_l")) or low.startswith("n")  # rst_n, nrst
            found[name] = 0 if active_low else 1
    return found


def seq_random_vectors(m: Module, modules: dict[str, Module], n: int, seed: int = 0):
    """Random inputs per clock cycle; resets active for the first cycle, then released."""
    rnd = random.Random(seed)
    clk = clock_port(m, modules)
    rst = reset_ports(m, modules)
    ins = [p for p in m.ports if p.direction == "input" and p.name != clk]
    out = []
    for i in range(n):
        v = {}
        for p in ins:
            low = p.name.lower()
            if p.name in rst:
                v[p.name] = rst[p.name] if i < 1 else 1 - rst[p.name]
            elif p.width == 1 and (low.startswith("en") or low.endswith(("_en", "enable", "_start"))
                                   or low == "ap_start"):
                v[p.name] = int(rnd.random() < 0.85)
            elif p.width == 1 and ("load" in low or low.startswith("ld")):
                v[p.name] = int(rnd.random() < 0.15)
            else:
                v[p.name] = rnd.getrandbits(p.width)
        out.append(v)
    return out


def simulate_sequential(m: Module, modules: dict[str, Module], vectors) -> list[dict[str, int]]:
    """Cycle simulation in half-clock steps.

    Step 2i is the high phase right after rising edge i, step 2i+1 the low phase after the
    falling edge. Input vector i is applied at the falling edge of cycle i (step 2i+1; vector 0
    also covers step 0), so it is sampled by the rising edge that starts cycle i+1.
    Registers start at 0. Asynchronous resets act immediately.
    """
    f = flatten(m, modules)
    clk = clock_port(m, modules)
    sim = CombSim(f, {})
    dffs = [c for c in f.cells if c.type == "DFF"]
    state = {next(iter(c.outputs.values())): 0 for c in dffs}
    comb_cells = [c for c in sim.order if c.type != "DFF"]
    sim.order = comb_cells
    trace = []
    prev = None

    def settle(inputs):
        val = {p.name: inputs.get(p.name, 0) & _mask(p.width)
               for p in f.ports if p.direction == "input"}
        for _ in range(3):
            val.update(state)
            for _ in range(len(comb_cells) + 1):
                changed = False
                for c in comb_cells:
                    for net, v in sim._cell(c, val).items():
                        if val.get(net) != v:
                            val[net] = v
                            changed = True
                if not changed:
                    break
            hit = False
            for c in dffs:  # asynchronous reset overrides the clock
                p = c.params
                if "RST" in c.inputs and p.get("reset", "async") == "async" and \
                        (val.get(c.inputs["RST"], 0) & 1) == int(p.get("rst_active", 1)):
                    q = next(iter(c.outputs.values()))
                    rv = p.get("rst_value", 0) & _mask(f.width(q))
                    if state[q] != rv:
                        state[q] = rv
                        hit = True
            if not hit:
                break
        return val

    def edge(kind, before):
        nxt = {}
        for c in dffs:
            if c.params.get("edge", "pos") != kind:
                continue
            q = next(iter(c.outputs.values()))
            p = c.params
            v = state[q]
            if "RST" in c.inputs and (before.get(c.inputs["RST"], 0) & 1) == int(p.get("rst_active", 1)):
                v = p.get("rst_value", 0)
            elif "EN" not in c.inputs or before.get(c.inputs["EN"], 0) & 1:
                v = before.get(c.inputs["D"], 0)
            nxt[q] = v & _mask(f.width(q))
        state.update(nxt)

    for h in range(2 * len(vectors)):
        if prev is not None:
            edge("pos" if h % 2 == 0 else "neg", prev)
        vec = dict(vectors[max(0, (h - 1) // 2)])
        if clk:
            vec[clk] = 1 if h % 2 == 0 else 0
        prev = settle(vec)
        trace.append(prev)
    return trace
