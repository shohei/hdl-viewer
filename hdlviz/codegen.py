"""IR -> Verilog / VHDL code generators.

Auto-generated nets (names starting with "_") with a single reader are
inlined into expressions so the generated code stays readable.
"""
from __future__ import annotations

import re

from .ir import ARITH, COMPARE, GATES, REDUCE, Cell, Module

VERILOG_KW = set("""always and assign automatic begin buf case casex casez cell config default
defparam design disable edge else end endcase endconfig endfunction endgenerate endmodule
endprimitive endspecify endtable endtask event for force forever fork function generate genvar
if initial inout input integer join localparam macromodule module nand negedge nor not or output
parameter posedge primitive real reg release repeat signed specify supply0 supply1 table task
time tri wait wand while wire wor xnor xor logic bit byte int""".split())

VHDL_KW = set("""abs access after alias all and architecture array assert attribute begin block
body buffer bus case component configuration constant disconnect downto else elsif end entity
exit file for function generate generic group guarded if impure in inertial inout is label library
linkage literal loop map mod nand new next nor not null of on open or others out package port
postponed procedure process pure range record register reject rem report return rol ror select
severity signal shared sla sll sra srl subtype then to transport type unaffected units until use
variable wait when while with xnor xor context force parameter release default""".split())


class _Base:
    keywords: set[str] = set()

    def __init__(self, m: Module):
        self.m = m
        self.drivers = m.drivers()
        self.fan = m.fanout()
        self.sinks = m.sinks()
        self.names: dict[str, str] = {}
        used = {n.lower() for n in m.nets if not n.startswith("_")} | {p.name.lower() for p in m.ports}
        for net in list(m.nets) + [p.name for p in m.ports]:
            self.names[net] = self._legal(net, used)

    def _legal(self, name: str, used: set[str]) -> str:
        if not name.startswith("_") and self._ok(name):
            return name
        base = re.sub(r"\W", "_", name.lstrip("_"))
        base = re.sub(r"_+", "_", base).strip("_") or "n"
        if not base[0].isalpha():
            base = "n" + base
        if base.lower() in self.keywords:
            base += "_s"
        cand, k = base, 1
        while cand.lower() in used:
            k += 1
            cand = f"{base}_{k}"
        used.add(cand.lower())
        return cand

    def _ok(self, name: str) -> bool:
        return name.lower() not in self.keywords and re.fullmatch(r"[A-Za-z][A-Za-z0-9_$]*", name) is not None

    def n(self, net: str) -> str:
        return self.names.get(net, net)

    def w(self, net: str) -> int:
        return self.m.width(net)

    def out(self, c: Cell) -> str:
        return next(iter(c.outputs.values()))

    def inlinable(self, net: str) -> bool:
        d = self.drivers.get(net)
        if not net.startswith("_") or d is None:
            return False
        c = d[0]
        if c.type in ("DFF", "INST") or c.type in self.never_inline:
            return False
        if c.type == "CONST":
            return all(self._pin_accepts_expr(sc, sp, net) for sc, sp in self.sinks.get(net, []))
        if self.fan.get(net, 0) != 1:
            return False
        return all(self._pin_accepts_expr(sc, sp, net) for sc, sp in self.sinks.get(net, []))

    never_inline: set[str] = set()

    def _pin_accepts_expr(self, cell: Cell, pin: str, net: str) -> bool:
        if cell.type in ("SLICE", "INDEX") and pin == "A":
            return False
        if cell.type == "DFF" and pin in ("CLK", "RST"):
            return False
        if cell.type == "INST":
            d = self.drivers.get(net)
            return d is not None and d[0].type in ("SLICE", "CONST")
        return True


# ======================================================================= Verilog
class VerilogGen(_Base):
    keywords = VERILOG_KW

    def const(self, v: int, w: int) -> str:
        if w == 1:
            return f"1'b{v & 1}"
        if w >= 8 and w % 4 == 0:
            return f"{w}'h{v:0{w // 4}X}"
        if w <= 8:
            return f"{w}'b{v:0{w}b}"
        return f"{w}'d{v}"

    def e(self, net: str, top: bool = False) -> str:
        if not self.inlinable(net):
            return self.n(net)
        c = self.drivers[net][0]
        s, compound = self.cell_expr(c)
        return f"({s})" if compound and not top else s

    def cell_expr(self, c: Cell) -> tuple[str, bool]:
        t = c.type
        ins = c.inputs
        a = lambda p: self.e(ins[p])  # noqa: E731
        ordered = [ins[k] for k in sorted(ins, key=lambda k: int(k[1:]) if k[1:].isdigit() else 0)]
        if t in GATES:
            op = {"AND": "&", "NAND": "&", "OR": "|", "NOR": "|", "XOR": "^", "XNOR": "^"}[t]
            s = f" {op} ".join(self.e(n) for n in ordered)
            return (f"~({s})", True) if t in ("NAND", "NOR", "XNOR") else (s, True)
        if t == "NOT":
            return f"~{a('A')}", True
        if t == "BUF":
            return self.e(ins["A"], top=False), False
        if t in REDUCE:
            return {"RAND": "&", "ROR": "|", "RXOR": "^"}[t] + a("A"), True
        if t in ARITH or t in COMPARE:
            op = {"ADD": "+", "SUB": "-", "MUL": "*", "DIV": "/", "MOD": "%", "SHL": "<<",
                  "SHR": ">>", "EQ": "==", "NE": "!=", "LT": "<", "LE": "<=", "GT": ">",
                  "GE": ">="}[t]
            return f"{a('A')} {op} {a('B')}", True
        if t == "MUX":
            return f"{a('S')} ? {a('B')} : {a('A')}", True
        if t == "CONST":
            return self.const(c.params["value"], int(c.params["width"])), False
        if t == "CONCAT":
            return "{" + ", ".join(self.e(n) for n in ordered) + "}", False
        if t == "SLICE":
            msb, lsb = c.params["msb"], c.params["lsb"]
            base = self.n(ins["A"])
            return (f"{base}[{msb}]" if msb == lsb else f"{base}[{msb}:{lsb}]"), False
        if t == "INDEX":
            return f"{self.n(ins['A'])}[{self.e(ins['I'], top=True)}]", False
        raise ValueError(f"cannot generate Verilog for {t}")

    @staticmethod
    def rng(w: int) -> str:
        return f"[{w - 1}:0] " if w > 1 else ""

    def generate(self) -> str:
        m = self.m
        regs = {self.out(c) for c in m.cells if c.type == "DFF"}
        lines: list[str] = []
        head = f"module {m.name}"
        if m.params:
            head += " #(\n" + ",\n".join(f"    parameter {k} = {v}" for k, v in m.params.items()) + "\n)"
        ports = []
        for p in m.ports:
            kind = "reg" if p.name in regs else "wire"
            ports.append(f"    {p.direction} {kind} {self.rng(p.width)}{self.n(p.name)}")
        lines.append(head + " (\n" + ",\n".join(ports) + "\n);" if ports else head + ";")
        portnames = {p.name for p in m.ports}

        decls, body = [], []
        for net, w in m.nets.items():
            if net in portnames or self.inlinable(net):
                continue
            if net not in self.drivers and net not in self.sinks:
                continue
            kind = "reg" if net in regs else "wire"
            decls.append(f"    {kind} {self.rng(w)}{self.n(net)};")
        for c in m.cells:
            if c.type == "INST":
                body.append(self.instance(c))
            elif c.type == "DFF":
                body.append(self.dff(c))
            else:
                net = self.out(c)
                if self.inlinable(net):
                    continue
                s, _ = self.cell_expr(c)
                body.append(f"    assign {self.n(net)} = {s};")
        undriven = [p.name for p in m.ports if p.direction == "output" and p.name not in self.drivers]
        if decls:
            lines.append("")
            lines += decls
        if body:
            lines.append("")
            lines += body
        if undriven:
            lines.append("")
            lines.append(f"    // WARNING: undriven output(s): {', '.join(undriven)}")
        lines.append("")
        lines.append("endmodule")
        return "\n".join(lines) + "\n"

    def dff(self, c: Cell) -> str:
        p = c.params
        q = self.n(self.out(c))
        w = self.w(self.out(c))
        clk = self.n(c.inputs["CLK"])
        edge = "posedge" if p.get("edge", "pos") == "pos" else "negedge"
        d = self.e(c.inputs["D"], top=True) if "D" in c.inputs else q
        en = c.inputs.get("EN")
        rst = c.inputs.get("RST")
        upd = f"{q} <= {d};"
        if en:
            upd = f"if ({self.e(en, top=True)}) {upd}"
        if rst:
            active = int(p.get("rst_active", 1))
            rn = self.n(rst)
            cond = rn if active else f"!{rn}"
            rv = self.const(int(p.get("rst_value", 0)), w)
            if p.get("reset", "async") == "async":
                sens = f"{edge} {clk} or {'posedge' if active else 'negedge'} {rn}"
            else:
                sens = f"{edge} {clk}"
            return (f"    always @({sens}) begin\n"
                    f"        if ({cond}) {q} <= {rv};\n"
                    f"        else {upd}\n"
                    f"    end")
        return f"    always @({edge} {clk}) begin\n        {upd}\n    end"

    def instance(self, c: Cell) -> str:
        mod = c.params.get("module", "submodule")
        params = c.params.get("parameters") or {}
        s = f"    {mod}"
        if params:
            if all(k.startswith("#") for k in params):
                s += " #(" + ", ".join(params.values()) + ")"
            else:
                s += " #(" + ", ".join(f".{k}({v})" for k, v in params.items()) + ")"
        order = c.params.get("pin_order") or list(c.inputs) + list(c.outputs)
        pins = {**c.inputs, **c.outputs}
        conns = [f"        .{pin}({self.e(pins[pin], top=True)})" for pin in order if pin in pins]
        conns += [f"        .{pin}({self.e(net, top=True)})" for pin, net in pins.items() if pin not in order]
        name = c.name if self._ok(c.name) else self._legal(c.name, set())
        return s + f" {name} (\n" + ",\n".join(conns) + "\n    );"


# ======================================================================= VHDL
class VHDLGen(_Base):
    keywords = VHDL_KW
    never_inline = COMPARE | {"MUX"}

    def _ok(self, name: str) -> bool:
        return (name.lower() not in self.keywords and "__" not in name and not name.endswith("_")
                and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name) is not None)

    def _pin_accepts_expr(self, cell, pin, net):
        if not super()._pin_accepts_expr(cell, pin, net):
            return False
        # narrowing a multi-bit expression to one bit needs a signal name
        exp = self.expected_width(cell, pin)
        return not (exp == 1 and self.w(net) > 1)

    def expected_width(self, c: Cell, pin: str) -> int | None:
        t = c.type
        ow = self.w(self.out(c)) if c.outputs else None
        if t in GATES or t in ("NOT", "BUF"):
            return ow
        if t == "MUX":
            return 1 if pin == "S" else ow
        if t == "DFF":
            return ow if pin == "D" else 1
        if t in ARITH and ow == 1:
            return 1
        return None

    @staticmethod
    def typ(w: int) -> str:
        return "std_logic" if w == 1 else f"std_logic_vector({w - 1} downto 0)"

    @staticmethod
    def const(v: int, w: int) -> str:
        if w == 1:
            return f"'{v & 1}'"
        if w % 4 == 0 and w >= 8:
            return f'x"{v:0{w // 4}X}"'
        return f'"{v:0{w}b}"'

    def const_of(self, net: str):
        d = self.drivers.get(net)
        if d and d[0].type == "CONST":
            return d[0].params["value"]
        return None

    def e(self, net: str, top: bool = False) -> str:
        if not self.inlinable(net):
            return self.n(net)
        c = self.drivers[net][0]
        s, compound = self.cell_expr(c)
        return f"({s})" if compound and not top else s

    def fit(self, net: str, W: int) -> str:
        """Expression for `net` resized to W bits (std_logic if W == 1)."""
        w = self.w(net)
        cv = self.const_of(net)
        if cv is not None and self.inlinable(net) and w != W:
            return self.const(cv, W)
        s = self.e(net)
        if w == W:
            return s
        if w == 1:
            return f"(std_logic_vector(to_unsigned(0, {W - 1})) & {s})"
        if W == 1:
            return f"{s}(0)"
        return f"std_logic_vector(resize(unsigned({s}), {W}))"

    def u(self, net: str, W: int) -> str:
        """`net` as an unsigned of width W."""
        cv = self.const_of(net)
        if cv is not None and self.inlinable(net):
            return f"to_unsigned({cv}, {W})"
        s = self.e(net)
        w = self.w(net)
        if w == 1:  # zero-extend a std_logic by concatenation
            base = f"unsigned(std_logic_vector(to_unsigned(0, {max(W - 1, 1)})) & {s})"
            return base if W == max(W - 1, 1) + 1 else f"resize({base}, {W})"
        base = f"unsigned({s})"
        return base if w == W else f"resize({base}, {W})"

    def cell_expr(self, c: Cell) -> tuple[str, bool]:
        t = c.type
        ins = c.inputs
        W = self.w(self.out(c)) if c.outputs else 1
        ordered = [ins[k] for k in sorted(ins, key=lambda k: int(k[1:]) if k[1:].isdigit() else 0)]
        if t in GATES:
            op = {"AND": "and", "NAND": "and", "OR": "or", "NOR": "or", "XOR": "xor", "XNOR": "xor"}[t]
            s = f" {op} ".join(self.fit(n, W) for n in ordered)
            return (f"not ({s})", True) if t in ("NAND", "NOR", "XNOR") else (s, True)
        if t == "NOT":
            return f"not {self.fit(ins['A'], W)}", True
        if t == "BUF":
            return self.fit(ins["A"], W), False
        if t in REDUCE:
            a = ins["A"]
            if self.w(a) == 1:
                return self.e(a), False
            op = {"RAND": "and", "ROR": "or", "RXOR": "xor"}[t]
            return f"{op} {self.e(a)}", True
        if t in ARITH:
            a, b = ins["A"], ins["B"]
            if W == 1 and t in ("ADD", "SUB", "MUL"):
                op = "and" if t == "MUL" else "xor"
                return f"{self.fit(a, 1)} {op} {self.fit(b, 1)}", True
            if t in ("SHL", "SHR"):
                fn = "shift_left" if t == "SHL" else "shift_right"
                cv = self.const_of(b)
                amt = str(cv) if cv is not None and self.inlinable(b) else \
                    f"to_integer({self.u(b, max(1, self.w(b)))})"
                return f"std_logic_vector({fn}({self.u(a, W)}, {amt}))", False
            op = {"ADD": "+", "SUB": "-", "MUL": "*", "DIV": "/", "MOD": "mod"}[t]
            if t == "MUL":
                return f"std_logic_vector(resize({self.u(a, self.w(a))} * {self.u(b, self.w(b))}, {W}))", False
            return f"std_logic_vector({self.u(a, W)} {op} {self.u(b, W)})", False
        if t == "CONST":
            return self.const(c.params["value"], int(c.params["width"])), False
        if t == "CONCAT":
            return " & ".join(self.e(n) for n in ordered), True
        if t == "SLICE":
            msb, lsb = c.params["msb"], c.params["lsb"]
            base = self.n(ins["A"])
            return (f"{base}({msb})" if msb == lsb else f"{base}({msb} downto {lsb})"), False
        if t == "INDEX":
            return f"{self.n(ins['A'])}(to_integer({self.u(ins['I'], self.w(ins['I']))}))", False
        raise ValueError(f"cannot generate VHDL for {t}")

    def statement(self, c: Cell) -> str:
        t = c.type
        y = self.n(self.out(c))
        if t == "MUX":
            W = self.w(self.out(c))
            s = self.e(c.inputs["S"])
            return f"    {y} <= {self.fit(c.inputs['B'], W)} when {s} = '1' else {self.fit(c.inputs['A'], W)};"
        if t in COMPARE:
            a, b = c.inputs["A"], c.inputs["B"]
            wa, wb = self.w(a), self.w(b)
            op = {"EQ": "=", "NE": "/=", "LT": "<", "LE": "<=", "GT": ">", "GE": ">="}[t]
            if wa == wb == 1 and t in ("EQ", "NE"):
                cond = f"{self.e(a)} {op} {self.e(b)}"
            else:
                W = max(wa, wb)
                cond = f"{self.u(a, W)} {op} {self.u(b, W)}"
            return f"    {y} <= '1' when {cond} else '0';"
        s, _ = self.cell_expr(c)
        return f"    {y} <= {s};"

    def generate(self) -> str:
        m = self.m
        L = ["-- VHDL-2008", "library ieee;", "use ieee.std_logic_1164.all;", "use ieee.numeric_std.all;", "",
             f"entity {self.ename(m.name)} is"]
        if m.params:
            L.append("    generic (")
            L.append(";\n".join(f"        {k} : integer := {v}" for k, v in m.params.items()))
            L.append("    );")
        if m.ports:
            L.append("    port (")
            dirs = {"input": "in", "output": "out", "inout": "inout"}
            L.append(";\n".join(f"        {self.n(p.name)} : {dirs[p.direction]} {self.typ(p.width)}"
                                for p in m.ports))
            L.append("    );")
        L.append(f"end entity {self.ename(m.name)};")
        L.append("")
        L.append(f"architecture rtl of {self.ename(m.name)} is")
        portnames = {p.name for p in m.ports}
        for net, w in m.nets.items():
            if net in portnames or self.inlinable(net):
                continue
            if net not in self.drivers and net not in self.sinks:
                continue
            L.append(f"    signal {self.n(net)} : {self.typ(w)};")
        L.append("begin")
        body = []
        for c in m.cells:
            if c.type == "INST":
                body.append(self.instance(c))
            elif c.type == "DFF":
                body.append(self.dff(c))
            elif not self.inlinable(self.out(c)):
                body.append(self.statement(c))
        undriven = [p.name for p in m.ports if p.direction == "output" and p.name not in self.drivers]
        if undriven:
            body.append(f"    -- WARNING: undriven output(s): {', '.join(undriven)}")
        L += body
        L.append("end architecture rtl;")
        return "\n".join(L) + "\n"

    def ename(self, name: str) -> str:
        return name if self._ok(name) else self._legal(name, set())

    def dff(self, c: Cell) -> str:
        p = c.params
        qn = self.out(c)
        q = self.n(qn)
        W = self.w(qn)
        clk = self.n(c.inputs["CLK"])
        edge = "rising_edge" if p.get("edge", "pos") == "pos" else "falling_edge"
        d = self.fit(c.inputs["D"], W) if "D" in c.inputs else q
        en = c.inputs.get("EN")
        rst = c.inputs.get("RST")
        upd = [f"{q} <= {d};"]
        if en:
            upd = [f"if {self.e(en)} = '1' then", f"    {q} <= {d};", "end if;"]
        ind = lambda lines, k: [" " * k + x for x in lines]  # noqa: E731
        if rst:
            rn = self.n(rst)
            active = int(p.get("rst_active", 1))
            rv = self.const(int(p.get("rst_value", 0)), W)
            if p.get("reset", "async") == "async":
                body = [f"if {rn} = '{active}' then", f"    {q} <= {rv};",
                        f"elsif {edge}({clk}) then", *ind(upd, 4), "end if;"]
                sens = f"{clk}, {rn}"
            else:
                body = [f"if {edge}({clk}) then", f"    if {rn} = '{active}' then", f"        {q} <= {rv};",
                        "    else", *ind(upd, 8), "    end if;", "end if;"]
                sens = clk
        else:
            body = [f"if {edge}({clk}) then", *ind(upd, 4), "end if;"]
            sens = clk
        lines = [f"    process ({sens})", "    begin", *ind(body, 8), "    end process;"]
        return "\n".join(lines)

    def instance(self, c: Cell) -> str:
        mod = c.params.get("module", "submodule")
        params = c.params.get("parameters") or {}
        name = c.name if self._ok(c.name) else self._legal(c.name, set())
        s = f"    {name}: entity work.{self.ename(mod)}"
        if params:
            if all(k.startswith("#") for k in params):
                s += "\n        generic map (" + ", ".join(params.values()) + ")"
            else:
                s += "\n        generic map (" + ", ".join(f"{k} => {v}" for k, v in params.items()) + ")"
        order = c.params.get("pin_order") or list(c.inputs) + list(c.outputs)
        pins = {**c.inputs, **c.outputs}
        names = [p for p in order if p in pins] + [p for p in pins if p not in order]
        conns = [f"            {pin} => {self.e(pins[pin], top=True)}" for pin in names]
        return s + "\n        port map (\n" + ",\n".join(conns) + "\n        );"


def to_verilog(modules) -> str:
    if isinstance(modules, Module):
        modules = [modules]
    return "\n".join(VerilogGen(m).generate() for m in modules)


def to_vhdl(modules) -> str:
    if isinstance(modules, Module):
        modules = [modules]
    return "\n".join(VHDLGen(m).generate() for m in modules)
