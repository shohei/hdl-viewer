"""Netlist IR -> Vivado HLS C++.

The design is turned into a cycle-accurate C++ model that Vivado HLS can synthesize:

* the hierarchy is flattened into one top function named after the module;
* the clock port disappears (it becomes `ap_clk`): one call of the function = one clock cycle;
* registers become `static ap_uint<N>` variables initialised with their reset value; all next
  values are computed first and committed together at the end of the call;
* input ports are value arguments, output ports are pointer arguments (`ap_none`), and
  `#pragma HLS INTERFACE ap_ctrl_none port=return` removes the block handshake, so the RTL
  that Vivado HLS generates keeps the original port names;
* modules that came from HLS (ports `ap_clk`, `ap_rst`, `ap_start`/`ap_done`/…, `x_ap_vld`) get
  their original interface pragmas back.
"""
from __future__ import annotations

from .codegen import _Base
from .ir import ARITH, COMPARE, GATES, REDUCE, Cell, Module, topo_levels
from .sim import flatten

CPP_KW = set("""alignas alignof and and_eq asm auto bitand bitor bool break case catch char char16_t
char32_t class compl const constexpr const_cast continue decltype default delete do double
dynamic_cast else enum explicit export extern false float for friend goto if inline int long
mutable namespace new noexcept not not_eq nullptr operator or or_eq private protected public
register reinterpret_cast return short signed sizeof static static_assert static_cast struct
switch template this thread_local throw true try typedef typeid typename union unsigned using
virtual void volatile wchar_t while xor xor_eq main ap_uint ap_int std hls""".split())

HS_PORTS = ("ap_start", "ap_done", "ap_idle", "ap_ready")


def _t(w: int) -> str:
    return f"ap_uint<{w}>"


class HLSGen(_Base):
    keywords = CPP_KW

    def __init__(self, m: Module, notes: list[str]):
        self.notes = notes
        self.regs = [c for c in m.cells if c.type == "DFF"]
        super().__init__(m)
        used = {v.lower() for v in self.names.values()} | {m.name.lower()}
        self.alias: dict[str, str] = {}   # output port net -> local variable name

        def local(net, suffix):
            base = self.names[net] + suffix
            name = self._legal(base, used) if base.lower() in used or not self._ok(base) else base
            used.add(name.lower())
            return name
        reg_q = {self.out(c) for c in self.regs}
        for p in m.ports:
            if p.direction == "input":
                continue
            if p.name in reg_q:
                self.alias[p.name] = local(p.name, "_reg")
            elif self.sinks.get(p.name):
                self.alias[p.name] = local(p.name, "_w")

    def _ok(self, name: str) -> bool:
        import re
        return name.lower() not in self.keywords and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) is not None

    def n(self, net: str) -> str:
        if net in getattr(self, "alias", {}):
            return self.alias[net]
        return self.names.get(net, net)

    def _pin_accepts_expr(self, cell: Cell, pin: str, net: str) -> bool:
        return not ((cell.type in ("SLICE", "INDEX") and pin == "A") or cell.type in REDUCE)

    def inlinable(self, net: str) -> bool:
        d = self.drivers.get(net)
        if d is not None and d[0].type in ("CONST", "SLICE") and net not in getattr(self, "alias", {}) \
                and not any(p.name == net for p in self.m.ports):
            return all(self._pin_accepts_expr(sc, sp, net) for sc, sp in self.sinks.get(net, []))
        return super().inlinable(net)

    # ------------------------------------------------------------ expressions
    # cell_expr() returns (text, kind):  "exact" = already an ap_uint<W>,
    # "fits" = value fits in W bits but the C++ type differs (bool, bit/range reference),
    # "wide" = may have more than W bits (must be truncated by a cast).
    def const(self, v: int, w: int) -> str:
        return f"{_t(w)}({self.lit(v)})"

    @staticmethod
    def lit(v: int) -> str:
        if v < 10:
            return str(v)
        if v < 1 << 31:
            return f"0x{v:X}"
        if v < 1 << 64:
            return f"0x{v:X}ULL"
        raise ValueError("constant wider than 64 bits")

    def raw(self, net: str) -> tuple[str, str]:
        if not self.inlinable(net):
            return self.n(net), "exact"
        return self.cell_expr(self.drivers[net][0])

    @staticmethod
    def paren(s: str) -> str:
        """Parenthesise `s` unless it is already a single operand."""
        depth = 0
        for ch in s:
            if ch in "(<[":
                depth += 1
            elif ch in ")>]":
                depth -= 1
            elif ch == " " and depth == 0:
                return f"({s})"
        return s

    def e(self, net: str) -> str:
        """`net` as an ap_uint<width(net)> operand."""
        return self.ew(net, self.w(net))

    def ew(self, net: str, W: int) -> str:
        """`net` as an ap_uint<W> operand (zero-extended or truncated)."""
        s, kind = self.raw(net)
        w = self.w(net)
        if kind == "wide":
            s = f"{_t(w)}({s})"
            kind = "exact"
        if kind == "exact" and w == W:
            return self.paren(s)
        if kind == "fits" and W >= w:
            return f"{_t(W)}({s})"
        return f"{_t(W)}({s})" if w <= W else f"{_t(W)}({_t(w)}({s}))"

    def cond(self, net: str) -> str:
        """`net` (1 bit) as a condition."""
        d = self.drivers.get(net)
        if d is not None and d[0].type == "NOT" and self.inlinable(net) and self.w(d[0].inputs["A"]) == 1:
            return "!" + self.cond(d[0].inputs["A"])
        s, kind = self.raw(net)
        return self.paren(s) if kind != "wide" else f"{_t(1)}({s})"

    def num(self, net: str, W: int | None = None) -> str:
        """Operand for arithmetic / comparison: a plain literal for constants."""
        d = self.drivers.get(net)
        if d is not None and d[0].type == "CONST" and self.inlinable(net):
            v = d[0].params["value"] & ((1 << self.w(net)) - 1)
            if v < 1 << 64:
                if W is not None:
                    v &= (1 << W) - 1
                return self.lit(v)
        return self.e(net) if W is None else self.ew(net, W)

    def cell_expr(self, c: Cell) -> tuple[str, str]:
        t = c.type
        ins = c.inputs
        W = self.w(self.out(c))
        ordered = [ins[k] for k in sorted(ins, key=lambda k: int(k[1:]) if k[1:].isdigit() else 0)]
        w = self.w
        if t in GATES:
            op = {"AND": "&", "NAND": "&", "OR": "|", "NOR": "|", "XOR": "^", "XNOR": "^"}[t]
            s = f" {op} ".join(self.ew(n, W) for n in ordered)
            return (f"~({s})", "wide") if t in ("NAND", "NOR", "XNOR") else (s, "exact")
        if t == "NOT":
            return f"~{self.ew(ins['A'], W)}", "wide"
        if t == "BUF":
            return self.ew(ins["A"], W), "exact"
        if t in REDUCE:
            fn = {"RAND": "and_reduce", "ROR": "or_reduce", "RXOR": "xor_reduce"}[t]
            return f"{self.n(ins['A'])}.{fn}()", "fits"
        if t in COMPARE:
            op = {"EQ": "==", "NE": "!=", "LT": "<", "LE": "<=", "GT": ">", "GE": ">="}[t]
            return f"{self.num(ins['A'])} {op} {self.num(ins['B'])}", "fits"
        if t in ARITH:
            a, b = ins["A"], ins["B"]
            if t == "SHL":
                return f"{self.ew(a, W)} << {self.num(b)}", "wide"
            if t == "SHR":
                return f"{self.e(a)} >> {self.num(b)}", "fits" if w(a) <= W else "wide"
            op = {"ADD": "+", "SUB": "-", "MUL": "*", "DIV": "/", "MOD": "%"}[t]
            if t in ("ADD", "SUB", "MUL"):   # only the low W bits matter: compute in W bits
                return f"{self.ew(a, W)} {op} {self.num(b, W)}", "wide"
            return f"{self.e(a)} {op} {self.num(b)}", "wide"
        if t == "MUX":
            return f"{self.cond(ins['S'])} ? {self.ew(ins['B'], W)} : {self.ew(ins['A'], W)}", "exact"
        if t == "CONST":
            return self.const(c.params["value"] & ((1 << W) - 1), W), "exact"
        if t == "CONCAT":
            first = self.drivers.get(ordered[0])
            if len(ordered) == 2 and first and first[0].type == "CONST" and first[0].params["value"] == 0 \
                    and self.inlinable(ordered[0]):     # zero extension
                return self.ew(ordered[1], W), "exact"
            return "(" + ", ".join(self.e(n) for n in ordered) + ")", "exact"
        if t == "SLICE":
            msb, lsb = c.params["msb"], c.params["lsb"]
            base = self.n(ins["A"])
            if msb == lsb:
                return f"{base}[{msb}]", "fits"
            return f"{base}.range({max(msb, lsb)}, {min(msb, lsb)})", "fits"
        if t == "INDEX":
            return f"{self.n(ins['A'])}[{self.e(ins['I'])}]", "fits"
        raise ValueError(f"cannot generate HLS C++ for {t}")

    # ------------------------------------------------------------ function
    def generate(self, clock: str | None, reset_implicit: str | None, hs: bool,
                 vld: dict[str, str]) -> str:
        m = self.m
        ports = [p for p in m.ports if p.name not in (clock, reset_implicit)
                 and not (hs and p.name in HS_PORTS) and p.name not in vld.values()]
        ret = next((p for p in ports if p.name == "ap_return" and p.direction == "output"), None)
        args = []
        for p in ports:
            if p is ret:
                continue
            if p.direction == "input":
                args.append(f"{_t(p.width)} {self.names[p.name]}")
            else:
                args.append(f"{_t(p.width)} *{self.names[p.name]}")
        rtype = _t(ret.width) if ret else "void"
        L = ['#include "ap_int.h"', ""]
        for note in self.notes:
            L.append(f"// NOTE: {note}")
        if self.notes:
            L.append("")
        fname = m.name if self._ok(m.name) else self._legal(m.name, set(self.names.values()))
        sig = f"{rtype} {fname}("
        if len(", ".join(args)) + len(sig) > 90:
            L.append(sig + ("\n" + " " * len(sig)).join(a + "," for a in args).rstrip(",") + ") {")
        else:
            L.append(sig + ", ".join(args) + ") {")
        L.append(f"#pragma HLS INTERFACE {'ap_ctrl_hs' if hs else 'ap_ctrl_none'} port=return")
        for p in ports:
            if p is ret:
                continue
            proto = "ap_vld" if p.name in vld else "ap_none"
            L.append(f"#pragma HLS INTERFACE {proto} port={self.names[p.name]}")
        if self.regs:
            L.append("#pragma HLS PIPELINE II=1")
        body: list[str] = []
        if self.regs:
            body.append("// registers (one call = one clock cycle)")
            for c in self.regs:
                q = self.out(c)
                init = int(c.params.get("rst_value", 0)) if "RST" in c.inputs or reset_implicit else 0
                body.append(f"static {_t(self.w(q))} {self.n(q)} = {self.lit(init & ((1 << self.w(q)) - 1))};")
        # combinational logic in topological order
        lv = topo_levels(m)
        comb = sorted((c for c in m.cells if c.type != "DFF"), key=lambda c: lv.get(c.name, 0))
        outs = {p.name: p for p in m.ports if p.direction != "input"}
        out_sinks = {p for p in outs if self.sinks.get(p)}
        stmts, out_stmts = [], []
        for c in comb:
            net = self.out(c)
            if self.inlinable(net):
                continue
            s, _ = self.cell_expr(c)
            if net in outs and net not in out_sinks:
                if net == (ret.name if ret else None):
                    out_stmts.append(("ret", s, net))
                elif outs[net] in ports:
                    out_stmts.append(("ptr", s, net))
                continue
            stmts.append(f"{_t(self.w(net))} {self.n(net)} = {s};")
            if net in outs and outs[net] in ports:
                out_stmts.append(("ret" if ret and net == ret.name else "ptr", self.n(net), net))
        if stmts:
            body += ["", "// combinational logic"] + stmts
        # outputs driven directly by registers or inputs
        for p in ports:
            if p.direction == "input" or p is ret:
                continue
            if any(o[2] == p.name for o in out_stmts):
                continue
            d = self.drivers.get(p.name)
            if d is None:
                out_stmts.append(("ptr", f"{_t(p.width)}(0)", p.name))
                self.notes.append(f"output '{p.name}' is not driven")
            elif d[0].type == "DFF":
                out_stmts.append(("ptr", self.n(p.name), p.name))
        ret_stmt = None
        if any(k != "ret" for k, _, _ in out_stmts):
            body += ["", "// outputs"]
        if out_stmts:
            for kind, s, net in out_stmts:
                if kind == "ret":
                    ret_stmt = s
                else:
                    body.append(f"*{self.names[net]} = {s};")
        if self.regs:
            body.append("")
            body.append("// next state, committed together (all registers clock at the same edge)")
            nxt = []
            for c in self.regs:
                q = self.out(c)
                W = self.w(q)
                qn = self.n(q)
                d = self.ew(c.inputs["D"], W) if "D" in c.inputs else qn
                expr = d
                if "EN" in c.inputs and c.inputs["EN"] != hs_start(hs):
                    expr = f"{self.cond(c.inputs['EN'])} ? {d} : {qn}"
                if "RST" in c.inputs and c.inputs["RST"] != reset_implicit:
                    active = int(c.params.get("rst_active", 1))
                    rv = self.const(int(c.params.get("rst_value", 0)) & ((1 << W) - 1), W)
                    rst = self.cond(c.inputs["RST"])
                    expr = f"{rst if active else '!' + rst} ? {rv} : {self.paren(expr)}"
                nxt.append((qn, f"{_t(W)} {qn}_next = {expr};"))
            body += [s for _, s in nxt]
            body += [f"{qn} = {qn}_next;" for qn, _ in nxt]
        if ret is not None:
            body += ["", f"return {ret_stmt if ret_stmt is not None else _t(ret.width) + '(0)'};"]
        while body and not body[0]:
            body.pop(0)
        L += ["    " + s if s else "" for s in body]
        L.append("}")
        return "\n".join(L) + "\n"


def hs_start(hs: bool) -> str | None:
    return "ap_start" if hs else None


def _substitute(m: Module, net: str, value: int) -> None:
    """Drive `net` (a former input port) by a constant."""
    m.ports = [p for p in m.ports if p.name != net]
    m.cells.append(Cell(f"_{net}_tie", "CONST", {}, {"Y": net}, {"value": value, "width": 1}))


def to_hls(top: Module, modules: list[Module] | dict[str, Module] | None = None) -> str:
    """Vivado HLS C++ for `top` (submodule instances are flattened)."""
    mods = modules if isinstance(modules, dict) else {x.name: x for x in (modules or [top])}
    mods.setdefault(top.name, top)
    notes: list[str] = []
    missing = [c.params.get("module") for c in top.cells
               if c.type == "INST" and c.params.get("module") not in mods]
    if missing:
        raise ValueError(f"submodule(s) not defined in this source: {', '.join(map(str, missing))}")
    m = flatten(top, mods)
    if any(c.type == "INST" for c in top.cells):
        notes.append("the submodule hierarchy was flattened into one function")
    inputs = {p.name for p in m.ports if p.direction == "input"}
    outputs = {p.name for p in m.ports if p.direction == "output"}
    dffs = [c for c in m.cells if c.type == "DFF"]

    # ---- clock: one clock input becomes ap_clk
    clocks = sorted({c.inputs.get("CLK") for c in dffs if c.inputs.get("CLK")})
    clock = None
    if clocks:
        clock = clocks[0]
        if len(clocks) > 1 or clock not in inputs:
            notes.append("several / derived clocks: every register is modelled on one clock (ap_clk)")
        if any(c.params.get("edge", "pos") == "neg" for c in dffs):
            notes.append("falling-edge registers are modelled on the rising edge of ap_clk")
        if any(n == clock for c in m.cells if c.type != "DFF" for n in c.inputs.values()):
            notes.append(f"the clock '{clock}' is also used as data; it reads as 0 here")
            m.cells.append(Cell("_clk_tie", "CONST", {}, {"Y": clock}, {"value": 0, "width": 1}))
        if clock in inputs:
            m.ports = [p for p in m.ports if p.name != clock]

    # ---- ap_rst used only as the synchronous reset of every register -> implicit
    reset_implicit = None
    if "ap_rst" in inputs and dffs and all(
            c.inputs.get("RST") == "ap_rst" and c.params.get("reset") == "sync"
            and int(c.params.get("rst_active", 1)) == 1 for c in dffs) and not any(
            "ap_rst" in c.inputs.values() for c in m.cells if c.type != "DFF"):
        reset_implicit = "ap_rst"
    elif any(c.params.get("reset") == "async" and "RST" in c.inputs for c in dffs):
        notes.append("asynchronous resets are modelled as synchronous (sampled at the clock edge)")

    # ---- ap_ctrl_hs handshake of an HLS-generated module
    hs = all(p in inputs if p == "ap_start" else p in outputs for p in HS_PORTS)
    if hs:
        _substitute(m, "ap_start", 1)  # inside the function body the call itself is the start
    vld = {}
    for p in list(m.ports):
        if p.direction == "output" and p.name.endswith("_ap_vld") and p.name[:-7] in outputs:
            vld[p.name[:-7]] = p.name
    gen = HLSGen(m, notes)
    return gen.generate(clock, reset_implicit, hs, vld)
