"""A pragmatic synthesizable-subset VHDL parser (VHDL-93 / 2008)."""
from __future__ import annotations

import re

from .builder import Builder, HDLError, eval_const
from .ir import Cell, Module, Port

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<bstr>[bBoOxX]"[0-9a-fA-F_]*")
  | (?P<num>\d+\#[0-9a-fA-F_]+\# | \d[\d_]*(?:\.\d+)?(?:[eE]\d+)?)
  | (?P<str>"[^"]*")
  | (?P<id>[A-Za-z][\w]*)
  | (?P<op><=|=>|:=|/=|>=|\*\*|<>|[^\s])
""", re.X)

SIMPLE_TYPES = {"std_logic", "std_ulogic", "bit", "boolean"}
VECTOR_TYPES = {"std_logic_vector", "std_ulogic_vector", "unsigned", "signed", "bit_vector"}
PASS_FUNCS = {"unsigned", "signed", "std_logic_vector", "std_ulogic_vector", "to_integer",
              "std_logic", "to_stdlogicvector", "to_bitvector", "conv_std_logic_vector"}
LOGICAL = {"and": "AND", "or": "OR", "xor": "XOR", "nand": "NAND", "nor": "NOR", "xnor": "XNOR"}
RELATIONAL = {"=": "EQ", "/=": "NE", "<": "LT", "<=": "LE", ">": "GT", ">=": "GE"}
SHIFT = {"sll": "SHL", "srl": "SHR", "sla": "SHL", "sra": "SHR"}
ADDING = {"+": "ADD", "-": "SUB"}
RESERVED = {"else", "when", "then", "return", "and", "or", "xor", "nand", "nor", "xnor",
            "not", "mod", "rem", "sll", "srl", "sla", "sra", "is", "select", "report",
            "severity", "after", "transport", "inertial", "reject", "until", "abs", "of"}
MULT = {"*": "MUL", "/": "DIV", "mod": "MOD", "rem": "MOD"}


class Tokens:
    def __init__(self, src: str):
        src = re.sub(r"--[^\n]*", "", src)
        src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
        self.toks: list[tuple[str, str, int]] = []
        line = 1
        prev = ("op", "")
        pos = 0
        while pos < len(src):
            # character literal 'x' (but not attribute tick after a name or ')')
            if src[pos] == "'" and pos + 2 < len(src) and src[pos + 2] == "'" and \
                    not ((prev[0] == "id" and prev[1] not in RESERVED) or prev[1] == ")"):
                self.toks.append(("char", src[pos:pos + 3], line))
                prev = ("char", src[pos:pos + 3])
                pos += 3
                continue
            m = TOKEN_RE.match(src, pos)
            kind, val = m.lastgroup, m.group()
            if kind != "ws":
                if kind == "id":
                    val = val.lower()
                self.toks.append((kind, val, line))
                prev = (kind, val)
            line += val.count("\n")
            pos = m.end()
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.toks[j][1] if j < len(self.toks) else ""

    def kind(self, k=0):
        j = self.i + k
        return self.toks[j][0] if j < len(self.toks) else "eof"

    def line(self):
        return self.toks[min(self.i, len(self.toks) - 1)][2] if self.toks else 0

    def next(self):
        v = self.peek()
        self.i += 1
        return v

    def accept(self, *vs):
        if self.peek() in vs:
            self.i += 1
            return True
        return False

    def expect(self, v):
        if self.peek() != v:
            raise HDLError(f"line {self.line()}: expected '{v}' but found '{self.peek() or 'end of file'}'")
        self.i += 1

    def ident(self):
        if self.kind() != "id":
            raise HDLError(f"line {self.line()}: expected identifier but found '{self.peek()}'")
        return self.next()

    def skip_to(self, *stops):
        depth = 0
        while self.peek():
            v = self.peek()
            if depth <= 0 and v in stops:
                return
            if v == "(":
                depth += 1
            elif v == ")":
                depth -= 1
            self.i += 1

    def eof(self):
        return self.i >= len(self.toks)


def bitstring(tok: str):
    if tok[0] == '"':
        base, digits = "b", tok[1:-1]
    else:
        base, digits = tok[0].lower(), tok[2:-1]
    digits = digits.replace("_", "")
    bits = {"b": 1, "o": 3, "x": 4}[base]
    clean = re.sub(r"[^0-9a-fA-F]", "0", digits)
    return int(clean or "0", {"b": 2, "o": 8, "x": 16}[base]), max(1, len(digits) * bits)


class VHDLParser:
    def __init__(self, src: str):
        self.t = Tokens(src)
        self.entities: dict[str, Module] = {}
        self.order: list[str] = []
        self.components: dict[str, dict[str, str]] = {}  # name -> {pin: dir}
        self.pending: list[tuple[Module, Cell, list, dict]] = []
        self.types: dict[str, int] = {}

    def parse(self) -> list[Module]:
        t = self.t
        while not t.eof():
            kw = t.peek()
            if kw in ("library", "use", "context"):
                t.skip_to(";")
                t.accept(";")
            elif kw == "entity":
                t.next()
                self.entity()
            elif kw == "architecture":
                t.next()
                self.architecture()
            elif kw in ("package", "configuration"):
                self.skip_unit()
            else:
                t.next()
        self.resolve_instances()
        mods = [self.entities[n] for n in self.order]
        if not mods:
            raise HDLError("No 'entity' found in the VHDL source.")
        return mods

    def skip_unit(self):
        t = self.t
        kw = t.next()
        if t.accept("body"):
            pass
        t.ident()
        depth = 0
        while not t.eof():
            v = t.next()
            if v in ("function", "procedure", "process", "component", "record", "protected"):
                # only count bodies: '... is ... end'
                pass
            if v == "end":
                nxt = t.peek()
                if nxt in (kw, "package") or nxt == ";" or t.kind() == "id" and t.peek(1) == ";" and depth == 0:
                    if nxt in (kw, "package"):
                        t.next()
                        if t.peek() == "body":
                            t.next()
                    if t.kind() == "id":
                        t.next()
                    t.accept(";")
                    if nxt in (kw, "package") or depth == 0:
                        return
                    depth -= 1

    # ------------------------------------------------------------ entity
    def entity(self):
        t = self.t
        name = t.ident()
        t.expect("is")
        m = Module(name)
        self.m = m
        self.params: dict[str, int] = {}
        b = Builder(m, self.params)
        m._builder = b  # type: ignore[attr-defined]
        m._params = self.params  # type: ignore[attr-defined]
        while not t.accept("end"):
            if t.accept("generic"):
                t.expect("(")
                self.interface_list(generic=True)
                t.expect(";")
            elif t.accept("port"):
                t.expect("(")
                self.interface_list(generic=False)
                t.expect(";")
            elif t.eof():
                raise HDLError("missing 'end entity'")
            else:
                t.skip_to(";")
                t.accept(";")
        t.accept("entity")
        if t.kind() == "id":
            t.next()
        t.expect(";")
        self.entities[name] = m
        self.order.append(name)

    def interface_list(self, generic):
        t = self.t
        while True:
            t.accept("signal", "constant")
            names = [t.ident()]
            while t.accept(","):
                names.append(t.ident())
            t.expect(":")
            direction = "input"
            if t.peek() in ("in", "out", "inout", "buffer"):
                d = t.next()
                direction = {"in": "input", "out": "output", "buffer": "output"}.get(d, "inout")
            width = self.subtype()
            default = None
            if t.accept(":="):
                default = self.expr()
            for n in names:
                if generic:
                    try:
                        self.params[n] = eval_const(default, self.params) if default else 0
                    except HDLError:
                        self.params[n] = 0
                    self.m.params[n] = str(self.params[n])
                else:
                    self.m.ports.append(Port(n, direction, width))
                    self.m.nets[n] = width
            if t.accept(")"):
                return
            t.expect(";")
            if t.accept(")"):
                return

    def subtype(self) -> int:
        """Parse a subtype indication and return its bit width."""
        t = self.t
        name = t.ident()
        if t.peek() == "." :  # e.g. ieee.std_logic_1164.std_logic
            while t.accept("."):
                name = t.ident()
        width = 1
        if name in VECTOR_TYPES:
            if t.accept("("):
                width = self.range_width()
                t.expect(")")
        elif name in ("integer", "natural", "positive"):
            width = 32
            if t.accept("range"):
                lo = eval_const(self.simple_expr(), self.params)
                t.next()  # to / downto
                hi = eval_const(self.simple_expr(), self.params)
                width = max(1, max(abs(lo), abs(hi)).bit_length())
        elif name in self.types:
            width = self.types[name]
        elif name not in SIMPLE_TYPES:
            self.warn(f"Unknown type '{name}' treated as 1 bit.")
        return width

    def range_width(self) -> int:
        t = self.t
        a = eval_const(self.simple_expr(), self.params)
        t.next()  # downto / to
        b = eval_const(self.simple_expr(), self.params)
        return abs(a - b) + 1

    def warn(self, msg):
        if msg not in self.m.warnings:
            self.m.warnings.append(msg)

    # ------------------------------------------------------------ architecture
    def architecture(self):
        t = self.t
        t.ident()
        t.expect("of")
        ent = t.ident()
        t.expect("is")
        if ent not in self.entities:
            raise HDLError(f"architecture refers to unknown entity '{ent}'")
        self.m = self.entities[ent]
        self.params = self.m._params  # type: ignore[attr-defined]
        self.b: Builder = self.m._builder  # type: ignore[attr-defined]
        self.types = {}
        # declarations
        while not t.accept("begin"):
            if t.eof():
                raise HDLError("missing 'begin' in architecture")
            self.declaration()
        while not (t.peek() == "end" and t.peek(1) in ("architecture", ";") or
                   t.peek() == "end" and t.kind(1) == "id" and t.peek(2) == ";"):
            if t.eof():
                raise HDLError("missing 'end architecture'")
            self.concurrent()
        t.expect("end")
        t.accept("architecture")
        if t.kind() == "id":
            t.next()
        t.expect(";")

    def declaration(self):
        t = self.t
        kw = t.peek()
        if kw == "signal":
            t.next()
            names = [t.ident()]
            while t.accept(","):
                names.append(t.ident())
            t.expect(":")
            w = self.subtype()
            if t.accept(":="):
                self.expr()
            t.expect(";")
            for n in names:
                self.b.declare(n, w)
        elif kw == "constant":
            t.next()
            names = [t.ident()]
            while t.accept(","):
                names.append(t.ident())
            t.expect(":")
            self.subtype()
            t.expect(":=")
            e = self.expr()
            t.expect(";")
            for n in names:
                try:
                    self.params[n] = eval_const(e, self.params)
                except HDLError:
                    self.warn(f"Constant '{n}' could not be evaluated.")
        elif kw == "component":
            t.next()
            name = t.ident()
            t.accept("is")
            pins: dict[str, str] = {}
            order: list[str] = []
            saved = (self.m, self.params)
            tmp = Module(name)
            self.m = tmp
            self.params = dict(self.params)
            while not t.accept("end"):
                if t.accept("generic"):
                    t.expect("(")
                    self.interface_list(generic=True)
                    t.expect(";")
                elif t.accept("port"):
                    t.expect("(")
                    self.interface_list(generic=False)
                    t.expect(";")
                else:
                    t.next()
            t.accept("component")
            if t.kind() == "id":
                t.next()
            t.expect(";")
            self.m, self.params = saved
            for p in tmp.ports:
                pins[p.name] = p.direction
                order.append(p.name)
            self.components[name] = pins
        elif kw in ("subtype", "type"):
            t.next()
            name = t.ident()
            t.expect("is")
            if kw == "subtype":
                self.types[name] = self.subtype()
            elif t.peek() == "(":  # enumeration: literals become constants 0, 1, 2, ...
                t.next()
                lits = [t.ident()]
                while t.accept(","):
                    lits.append(t.ident())
                t.expect(")")
                self.types[name] = max(1, (len(lits) - 1).bit_length())
                for i, lit in enumerate(lits):
                    self.params[lit] = i
            t.skip_to(";")
            t.accept(";")
        elif kw in ("function", "procedure"):
            t.next()
            name = t.ident()
            self.warn(f"{kw.capitalize()} '{name}' is not supported and was skipped.")
            t.skip_to(";", "is")
            if t.accept("is"):
                depth = 1
                while depth and not t.eof():
                    v = t.next()
                    if v == "begin":
                        pass
                    if v == "end":
                        nxt = t.peek()
                        if nxt in ("if", "case", "loop", "process"):
                            t.next()
                            continue
                        depth -= 1
                t.skip_to(";")
            t.accept(";")
        else:
            t.skip_to(";")
            t.accept(";")

    # ------------------------------------------------------------ concurrent
    def concurrent(self):
        t = self.t
        label = None
        if t.kind() == "id" and t.peek(1) == ":":
            label = t.next()
            t.next()
        kw = t.peek()
        if kw == "process" or (kw == "postponed" and t.peek(1) == "process"):
            t.accept("postponed")
            t.next()
            self.process()
        elif kw == "with":
            t.next()
            self.selected_assign()
        elif kw in ("entity", "component") or (label and t.kind() == "id" and t.peek(1) in ("port", "generic")):
            self.instance(label)
        elif kw == "assert":
            t.skip_to(";")
            t.accept(";")
        elif kw in ("for", "if") and label:
            self.warn(f"Generate statement '{label}' is not supported and was skipped.")
            depth = 0
            while not t.eof():
                v = t.next()
                if v == "generate":
                    depth += 1
                elif v == "end" and t.peek() == "generate":
                    t.next()
                    depth -= 1
                    if depth <= 0:
                        if t.kind() == "id":
                            t.next()
                        t.accept(";")
                        return
        elif kw == "block":
            raise HDLError(f"line {t.line()}: block statements are not supported")
        else:
            self.conditional_assign()

    def conditional_assign(self):
        t = self.t
        lhs = self.target()
        t.expect("<=")
        t.accept("guarded")
        value = self.waveform()
        if t.accept("when"):
            cond = self.expr()
            t.expect("else")
            branches = [(cond, value)]
            while True:
                v = self.waveform()
                if t.accept("when"):
                    c = self.expr()
                    branches.append((c, v))
                    if not t.accept("else"):
                        break
                else:
                    branches.append((None, v))
                    break
            stmt = None
            for cond, v in reversed(branches):
                asg = ("asg", lhs, v, True)
                stmt = asg if cond is None else ("if", cond, asg, stmt)
            t.expect(";")
            self.b.comb_block(stmt)
            return
        t.expect(";")
        self.b.comb_block(("asg", lhs, value, True))

    def waveform(self):
        e = self.expr()
        if self.t.accept("after"):
            self.expr()
            self.t.accept("ns", "ps", "us", "ms", "fs", "sec")
        return e

    def selected_assign(self):
        t = self.t
        sel = self.expr()
        t.expect("select")
        lhs = self.target()
        t.expect("<=")
        items = []
        while True:
            v = self.waveform()
            t.expect("when")
            labels = self.choices()
            items.append((labels, ("asg", lhs, v, True)))
            if not t.accept(","):
                break
        t.expect(";")
        self.b.comb_block(("case", sel, items))

    def choices(self):
        t = self.t
        if t.accept("others"):
            return None
        labels = [self.simple_expr()]
        while t.accept("|"):
            labels.append(self.simple_expr())
        return labels

    def instance(self, label):
        t = self.t
        if t.accept("entity"):
            name = t.ident()
            while t.accept("."):
                name = t.ident()
            if t.accept("("):
                t.ident()
                t.expect(")")
        else:
            t.accept("component")
            name = t.ident()
        params = {}
        named: dict[str, str] = {}
        positional: list = []
        if t.accept("generic"):
            t.expect("map")
            t.expect("(")
            k = 0
            while not t.accept(")"):
                if t.kind() == "id" and t.peek(1) == "=>":
                    pname = t.next()
                    t.next()
                else:
                    pname = f"#{k}"
                    k += 1
                start = t.i
                t.skip_to(",", ")")
                params[pname] = " ".join(x[1] for x in t.toks[start:t.i])
                t.accept(",")
        if t.accept("port"):
            t.expect("map")
            t.expect("(")
            while not t.accept(")"):
                if t.kind() == "id" and t.peek(1) == "=>":
                    pin = t.next()
                    t.next()
                    if t.accept("open"):
                        pass
                    else:
                        named[pin] = self.b.synth(self.expr())
                else:
                    positional.append(None if t.accept("open") else self.b.synth(self.expr()))
                t.accept(",")
        t.expect(";")
        cell = Cell(label or f"u_{name}", "INST", {}, {}, {"module": name, "parameters": params})
        self.m.cells.append(cell)
        self.pending.append((self.m, cell, positional, named))

    def resolve_instances(self):
        for m, cell, positional, named in self.pending:
            name = cell.params["module"]
            sub = self.entities.get(name)
            if sub:
                dirs = {p.name: p.direction for p in sub.ports}
                order = [p.name for p in sub.ports]
            elif name in self.components:
                dirs = self.components[name]
                order = list(dirs)
            else:
                dirs, order = {}, []
            pins = dict(named)
            for k, net in enumerate(positional):
                if net is None:
                    continue
                pins[order[k] if k < len(order) else f"p{k}"] = net
            drivers = m.drivers()
            ins = {p.name for p in m.ports if p.direction == "input"}
            for pin, net in pins.items():
                d = dirs.get(pin)
                if d is None:
                    d = "input" if (net in drivers or net in ins or net.startswith("_")) else "output"
                (cell.inputs if d == "input" else cell.outputs)[pin] = net
            if not dirs:
                m.warnings.append(f"Entity '{name}' is not defined in this file; pin directions of "
                                  f"'{cell.name}' were guessed.")
            cell.params["pin_order"] = order or list(pins)

    # ------------------------------------------------------------ process
    def process(self):
        t = self.t
        sens = []
        if t.accept("("):
            while not t.accept(")"):
                v = t.next()
                if v != ",":
                    sens.append(v)
        t.accept("is")
        while not t.accept("begin"):
            if t.peek() == "variable":
                t.next()
                names = [t.ident()]
                while t.accept(","):
                    names.append(t.ident())
                t.expect(":")
                w = self.subtype()
                if t.accept(":="):
                    self.expr()
                for n in names:
                    self.b.declare(n, w)
                t.expect(";")
            else:
                self.declaration()
        body = self.seq_until({"end"})
        t.expect("end")
        t.expect("process")
        if t.kind() == "id":
            t.next()
        t.expect(";")
        self.process_body(("block", body))

    def process_body(self, body):
        inner = body
        while inner[0] == "block" and len(inner[1]) == 1:
            inner = inner[1][0]
        # wait until rising_edge(clk);  -> handled as clock if pattern
        if inner[0] == "if":
            edge = self.clock_cond(inner[1])
            if edge and inner[3] is None:
                self.b.seq_block(inner[2], edge[0], edge[1])
                return
            if inner[3] is not None and inner[3][0] == "if":
                edge2 = self.clock_cond(inner[3][1])
                rst = self.reset_cond(inner[1])
                if edge2 and rst and inner[3][3] is None:
                    self.b.seq_block(inner[3][2], edge2[0], edge2[1], rst=rst[0],
                                     rst_active=rst[1], rst_stmt=inner[2])
                    return
        if self.contains_edge(body):
            self.warn("Clocked process with an unsupported structure was treated as combinational.")
        self.b.comb_block(body)

    def contains_edge(self, e):
        if isinstance(e, tuple):
            if e and e[0] == "edge":
                return True
            return any(self.contains_edge(x) for x in e[1:])
        if isinstance(e, list):
            return any(self.contains_edge(x) for x in e)
        return False

    @staticmethod
    def clock_cond(c):
        if c[0] == "edge":
            return c[1], c[2]
        return None

    @staticmethod
    def reset_cond(c):
        if c[0] == "id":
            return c[1], 1
        if c[0] == "un" and c[1] in ("NOT", "LNOT") and c[2][0] == "id":
            return c[2][1], 0
        if c[0] == "bin" and c[1] in ("EQ", "NE") and c[2][0] == "id" and c[3][0] == "const":
            v = c[3][1] & 1
            return c[2][1], v if c[1] == "EQ" else 1 - v
        return None

    def seq_until(self, stops):
        stmts = []
        while self.t.peek() not in stops:
            if self.t.eof():
                raise HDLError("unexpected end of file inside a process")
            stmts.append(self.sequential())
        return stmts

    def sequential(self):
        t = self.t
        if t.kind() == "id" and t.peek(1) == ":":
            t.next()
            t.next()
        kw = t.peek()
        if kw == "if":
            t.next()
            cond = self.expr()
            t.expect("then")
            then = ("block", self.seq_until({"elsif", "else", "end"}))
            if t.accept("elsif"):
                t.i -= 1
                t.toks[t.i] = (t.toks[t.i][0], "if", t.toks[t.i][2])
                other = self.sequential_elsif()
                return ("if", cond, then, other)
            other = None
            if t.accept("else"):
                other = ("block", self.seq_until({"end"}))
            t.expect("end")
            t.expect("if")
            if t.kind() == "id":
                t.next()
            t.expect(";")
            return ("if", cond, then, other)
        if kw == "case":
            t.next()
            sel = self.expr()
            t.expect("is")
            items = []
            while t.accept("when"):
                labels = self.choices()
                t.expect("=>")
                items.append((labels, ("block", self.seq_until({"when", "end"}))))
            t.expect("end")
            t.expect("case")
            if t.kind() == "id":
                t.next()
            t.expect(";")
            return ("case", sel, items)
        if kw == "null":
            t.next()
            t.expect(";")
            return ("nop",)
        if kw in ("for", "while", "loop"):
            self.warn("Loops inside processes are not supported and were skipped.")
            depth = 0
            while not t.eof():
                v = t.next()
                if v == "loop":
                    depth += 1
                elif v == "end" and t.peek() == "loop":
                    t.next()
                    depth -= 1
                    if depth <= 0:
                        if t.kind() == "id":
                            t.next()
                        t.accept(";")
                        break
            return ("nop",)
        if kw == "wait":
            t.next()
            if t.accept("until"):
                cond = self.expr()
                t.expect(";")
                rest = self.seq_until({"end"})
                edge = self.clock_cond(cond)
                if edge:
                    return ("if", cond, ("block", rest), None)
            t.skip_to(";")
            t.accept(";")
            return ("nop",)
        if kw in ("report", "assert", "exit", "next", "return"):
            t.skip_to(";")
            t.accept(";")
            return ("nop",)
        lhs = self.target()
        if t.accept(":="):
            blocking = True
        else:
            t.expect("<=")
            blocking = False
        rhs = self.waveform()
        if t.peek() == "when":  # VHDL-2008 conditional in process
            t.next()
            cond = self.expr()
            t.expect("else")
            rhs2 = self.waveform()
            t.expect(";")
            return ("if", cond, ("asg", lhs, rhs, blocking), ("asg", lhs, rhs2, blocking))
        t.expect(";")
        return ("asg", lhs, rhs, blocking)

    def sequential_elsif(self):
        """Parse an 'elsif' chain, rewritten as a nested if without its own 'end if'."""
        t = self.t
        t.expect("if")
        cond = self.expr()
        t.expect("then")
        then = ("block", self.seq_until({"elsif", "else", "end"}))
        if t.accept("elsif"):
            t.i -= 1
            t.toks[t.i] = (t.toks[t.i][0], "if", t.toks[t.i][2])
            return ("if", cond, then, self.sequential_elsif())
        other = None
        if t.accept("else"):
            other = ("block", self.seq_until({"end"}))
        t.expect("end")
        t.expect("if")
        if t.kind() == "id":
            t.next()
        t.expect(";")
        return ("if", cond, then, other)

    # ------------------------------------------------------------ expressions
    def target(self):
        t = self.t
        if t.peek() == "(":
            t.next()
            items = [self.target()]
            while t.accept(","):
                items.append(self.target())
            t.expect(")")
            return ("concat", items)
        return self.name_suffix(("id", t.ident()))

    def expr(self):
        left = self.relation()
        while self.t.peek() in LOGICAL:
            op = LOGICAL[self.t.next()]
            right = self.relation()
            left = ("bin", op, left, right)
        return left

    def relation(self):
        left = self.shift_expr()
        if self.t.peek() in RELATIONAL:
            op = RELATIONAL[self.t.next()]
            left = ("bin", op, left, self.shift_expr())
        return left

    def shift_expr(self):
        left = self.simple_expr()
        if self.t.peek() in SHIFT:
            op = SHIFT[self.t.next()]
            left = ("bin", op, left, self.simple_expr())
        return left

    def simple_expr(self):
        t = self.t
        neg = False
        if t.peek() in ("+", "-"):
            neg = t.next() == "-"
        left = self.term()
        if neg:
            left = ("un", "NEG", left)
        while t.peek() in ("+", "-", "&"):
            op = t.next()
            right = self.term()
            if op == "&":
                items = left[1] if left[0] == "concat" else [left]
                left = ("concat", list(items) + [right])
            else:
                left = ("bin", ADDING[op], left, right)
        return left

    def term(self):
        left = self.factor()
        while self.t.peek() in MULT:
            op = MULT[self.t.next()]
            left = ("bin", op, left, self.factor())
        return left

    def factor(self):
        t = self.t
        if t.accept("not"):
            return ("un", "NOT", self.factor())
        if t.accept("abs"):
            return self.factor()
        if t.peek() in ("and", "or", "xor", "nand", "nor", "xnor"):  # VHDL-2008 reduction
            op = t.next()
            a = self.factor()
            return {"and": ("un", "RAND", a), "or": ("un", "ROR", a), "xor": ("un", "RXOR", a),
                    "nand": ("un", "RNAND", a), "nor": ("un", "RNOR", a),
                    "xnor": ("un", "RXNOR", a)}[op]
        left = self.primary()
        if t.accept("**"):
            left = ("bin", "POW", left, self.primary())
        return left

    def primary(self):
        t = self.t
        k, v = t.kind(), t.peek()
        if k == "char":
            t.next()
            return ("const", 1 if v[1] in "1hH" else 0, 1)
        if k in ("bstr", "str"):
            t.next()
            val, w = bitstring(v)
            return ("const", val, w)
        if k == "num":
            t.next()
            if "#" in v:
                base, digits, _ = v.split("#")
                return ("const", int(digits.replace("_", ""), int(base)), None)
            return ("const", int(float(v.replace("_", ""))), None)
        if v == "(":
            t.next()
            if t.accept("others"):
                t.expect("=>")
                bit = self.expr()
                t.expect(")")
                return ("others", bit[1] & 1 if bit[0] == "const" else 0)
            e = self.expr()
            if t.peek() == ",":  # aggregate of bits
                items = [e]
                while t.accept(","):
                    items.append(self.expr())
                t.expect(")")
                return ("concat", items)
            t.expect(")")
            return e
        if v in ("true", "false"):
            t.next()
            return ("const", 1 if v == "true" else 0, 1)
        name = t.ident()
        if name in ("rising_edge", "falling_edge"):
            t.expect("(")
            clk = t.ident()
            t.expect(")")
            return ("edge", clk, "pos" if name == "rising_edge" else "neg")
        if t.peek() == "'" and t.peek(1) == "event":
            t.next()
            t.next()
            # clk'event and clk = '1'
            if t.peek() == "and":
                save = t.i
                t.next()
                c = self.relation()
                if c[0] == "bin" and c[1] == "EQ" and c[2] == ("id", name):
                    return ("edge", name, "pos" if c[3][1] else "neg")
                t.i = save
            return ("edge", name, "pos")
        if name in PASS_FUNCS or name in ("resize", "to_unsigned", "to_signed", "conv_integer",
                                          "shift_left", "shift_right", "rotate_left", "rotate_right"):
            if t.peek() == "'":  # qualified expression unsigned'(...)
                t.next()
            t.expect("(")
            args = [self.expr()]
            while t.accept(","):
                args.append(self.expr())
            t.expect(")")
            a = args[0]
            if name in ("to_unsigned", "to_signed", "conv_std_logic_vector") and len(args) > 1:
                try:
                    w = eval_const(args[1], self.params)
                    v0 = eval_const(a, self.params)
                    return ("const", v0, w)
                except HDLError:
                    return a
            if name == "shift_left":
                return ("bin", "SHL", a, args[1])
            if name == "shift_right":
                return ("bin", "SHR", a, args[1])
            if name.startswith("rotate"):
                self.warn("rotate_left/right not supported; treated as shift.")
                return ("bin", "SHL" if name == "rotate_left" else "SHR", a, args[1])
            return self.name_suffix(a) if t.peek() == "(" else a
        if t.peek() == "'":  # attributes like x'length, x'high
            t.next()
            attr = t.ident()
            w = self.b.width(name) if name in self.m.nets else 1
            return ("const", {"length": w, "high": w - 1, "left": w - 1, "low": 0, "right": 0}.get(attr, 0), None)
        return self.name_suffix(("id", name))

    def name_suffix(self, base):
        t = self.t
        while t.peek() == "(":
            t.next()
            first = self.simple_expr()
            if t.peek() in ("downto", "to"):
                t.next()
                second = self.simple_expr()
                base = ("slice", base, eval_const(first, self.params), eval_const(second, self.params))
            else:
                if t.peek() == ",":  # unknown function call with several args
                    args = [first]
                    while t.accept(","):
                        args.append(self.expr())
                    t.expect(")")
                    return ("call", base[1], *args)
                base = ("index", base, first)
            t.expect(")")
        return base


def parse_vhdl(src: str) -> list[Module]:
    mods = VHDLParser(src).parse()
    for m in mods:
        for attr in ("_builder", "_params"):
            if hasattr(m, attr):
                delattr(m, attr)
    return mods
