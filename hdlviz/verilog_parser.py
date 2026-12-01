"""A pragmatic synthesizable-subset Verilog (and a little SystemVerilog) parser."""
from __future__ import annotations

import re

from .builder import Builder, HDLError, eval_const
from .ir import Cell, Module, Port

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d[\d_]*)?\s*'[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ_?]+ | \d[\d_]*(?:\.\d+)?)
  | (?P<str>"(?:\\.|[^"\\])*")
  | (?P<sys>\$[A-Za-z_][\w$]*)
  | (?P<id>[A-Za-z_][\w$]*|\\\S+)
  | (?P<op><<<|>>>|===|!==|==|!=|<=|>=|&&|\|\||<<|>>|~&|~\||~\^|\^~|\*\*|\+:|-:|[^\s])
""", re.X)

GATE_PRIMS = {"and", "or", "xor", "nand", "nor", "xnor", "not", "buf"}
SKIP_BLOCKS = {"function": "endfunction", "task": "endtask", "generate": "endgenerate",
               "specify": "endspecify", "primitive": "endprimitive"}
NET_KW = {"wire", "reg", "logic", "tri", "wand", "wor", "uwire", "bit"}
DIRS = {"input", "output", "inout"}

BINARY_PREC = [
    ["||"], ["&&"], ["|", "~|"], ["^", "~^", "^~"], ["&", "~&"],
    ["==", "!=", "===", "!=="], ["<", "<=", ">", ">="],
    ["<<", ">>", "<<<", ">>>"], ["+", "-"], ["*", "/", "%"], ["**"],
]
BIN_OP = {"||": "LOR", "&&": "LAND", "|": "OR", "~|": "NOR", "^": "XOR", "~^": "XNOR",
          "^~": "XNOR", "&": "AND", "~&": "NAND", "==": "EQ", "!=": "NE", "===": "EQ",
          "!==": "NE", "<": "LT", "<=": "LE", ">": "GT", ">=": "GE", "<<": "SHL",
          ">>": "SHR", "<<<": "SHL", ">>>": "SHR", "+": "ADD", "-": "SUB", "*": "MUL",
          "/": "DIV", "%": "MOD", "**": "POW"}
UN_OP = {"~": "NOT", "!": "LNOT", "-": "NEG", "+": "POS", "&": "RAND", "|": "ROR",
         "^": "RXOR", "~&": "RNAND", "~|": "RNOR", "~^": "RXNOR", "^~": "RXNOR"}


def parse_number(text: str):
    t = text.replace("_", "").replace(" ", "")
    if "'" not in t:
        return int(float(t)), None
    size, rest = t.split("'", 1)
    rest = rest.lstrip("sS")
    base = {"b": 2, "o": 8, "d": 10, "h": 16}[rest[0].lower()]
    digits = re.sub(r"[xXzZ?]", "0", rest[1:])
    return int(digits, base), (int(size) if size else None)


def preprocess(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), src, flags=re.S)
    src = re.sub(r"//[^\n]*", "", src)
    src = re.sub(r"\(\*(?!\s*\)).*?\*\)", " ", src, flags=re.S)  # (* attributes *)
    macros: dict[str, str] = {}
    out = []
    for line in src.split("\n"):
        s = line.strip()
        if s.startswith("`define"):
            parts = s.split(None, 2)
            if len(parts) >= 2:
                macros[parts[1]] = parts[2] if len(parts) > 2 else ""
            out.append("")
            continue
        if s.startswith("`"):
            out.append("")
            continue
        for k, v in macros.items():
            line = line.replace("`" + k, v)
        out.append(line)
    return "\n".join(out)


class Tokens:
    def __init__(self, src: str):
        self.toks: list[tuple[str, str, int]] = []
        line = 1
        for m in TOKEN_RE.finditer(src):
            kind, val = m.lastgroup, m.group()
            if kind != "ws":
                self.toks.append((kind, val, line))
            line += val.count("\n")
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

    def accept(self, v):
        if self.peek() == v:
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
        return self.next().lstrip("\\")

    def skip_to(self, *stops):
        depth = 0
        while self.peek():
            v = self.peek()
            if depth <= 0 and v in stops:
                return
            if v in ("(", "[", "{"):
                depth += 1
            elif v in (")", "]", "}"):
                depth -= 1
            self.i += 1

    def eof(self):
        return self.i >= len(self.toks)


class VerilogParser:
    def __init__(self, src: str, known: dict[str, Module] | None = None):
        self.t = Tokens(preprocess(src))
        self.known = known or {}
        self.modules: list[Module] = []
        self.pending_insts: list[tuple[Module, Cell, list]] = []

    # ------------------------------------------------------------ top level
    def parse(self) -> list[Module]:
        t = self.t
        while not t.eof():
            if t.peek() in ("module", "macromodule"):
                t.next()
                self.module()
            elif t.peek() in SKIP_BLOCKS:
                self.skip_block(t.next())
            else:
                t.next()
        self.resolve_instances()
        if not self.modules:
            raise HDLError("No 'module ... endmodule' found in the Verilog source.")
        return self.modules

    def skip_block(self, kw):
        end = SKIP_BLOCKS[kw]
        while not self.t.eof() and self.t.peek() != end:
            self.t.next()
        self.t.accept(end)

    def range_(self):
        """Parse optional [msb:lsb]; returns (msb, lsb) or None."""
        if self.t.peek() != "[":
            return None
        self.t.expect("[")
        msb = eval_const(self.expr(), self.params)
        lsb = msb
        if self.t.accept(":"):
            lsb = eval_const(self.expr(), self.params)
        self.t.expect("]")
        return msb, lsb

    @staticmethod
    def rwidth(r):
        return 1 if r is None else abs(r[0] - r[1]) + 1

    def module(self):
        t = self.t
        name = t.ident()
        m = Module(name)
        self.m = m
        self.params: dict[str, int] = {}
        self.b = Builder(m, self.params)
        self.partial: dict[str, list] = {}
        self.port_order: list[str] = []
        self.module_params: set[str] = set()
        self.dirs: dict[str, str] = {}
        if t.accept("#"):
            t.expect("(")
            while not t.accept(")"):
                if t.peek() in ("parameter", "localparam"):
                    t.next()
                self.param_decl()
                t.accept(",")
        if t.accept("("):
            self.port_list()
        t.expect(";")
        while not t.eof() and t.peek() != "endmodule":
            self.item()
        t.accept("endmodule")
        if t.accept(":"):
            t.ident()
        self.finish_partials()
        # order ports
        m.ports = [Port(p, self.dirs.get(p, "inout"), m.nets.get(p, 1)) for p in self.port_order]
        missing = [p for p in self.port_order if p not in self.dirs]
        if missing:
            m.warnings.append(f"No direction declared for port(s): {', '.join(missing)}")
        m.params = {k: str(v) for k, v in self.params.items() if k in self.module_params}
        self.modules.append(m)

    def param_decl(self, public=True):
        t = self.t
        if t.peek() in ("integer", "real", "logic", "bit", "int"):
            t.next()
        if t.peek() == "signed":
            t.next()
        self.range_()
        while True:
            name = t.ident()
            t.expect("=")
            try:
                self.params[name] = eval_const(self.expr(), self.params)
            except HDLError:
                self.params[name] = 0
                self.b.warn(f"Could not evaluate parameter '{name}'.")
            if public:
                self.module_params.add(name)
            if t.peek() == "," and t.peek(1) not in ("parameter", "localparam") and t.kind(1) == "id" and t.peek(2) == "=":
                t.next()
                continue
            break

    def port_list(self):
        t = self.t
        direction, rng = None, None
        while not t.accept(")"):
            if t.peek() in DIRS:
                direction = t.next()
                rng = None
                while t.peek() in NET_KW or t.peek() == "signed":
                    t.next()
                rng = self.range_()
            elif t.peek() == ".":
                t.skip_to(",", ")")
                t.accept(",")
                continue
            name = t.ident()
            self.port_order.append(name)
            if direction:
                self.dirs[name] = direction
                self.b.declare(name, self.rwidth(rng))
            t.accept(",")

    # ------------------------------------------------------------ module items
    def item(self):
        t = self.t
        kw = t.peek()
        if kw in DIRS:
            t.next()
            while t.peek() in NET_KW or t.peek() == "signed":
                t.next()
            rng = self.range_()
            while True:
                name = t.ident()
                self.dirs[name] = kw
                self.b.declare(name, self.rwidth(rng))
                if name not in self.port_order:
                    self.port_order.append(name)
                if t.accept("="):
                    self.assign_to(("id", name), self.expr())
                if not t.accept(","):
                    break
            t.expect(";")
        elif kw in NET_KW or kw == "integer":
            t.next()
            while t.peek() in NET_KW or t.peek() == "signed":
                t.next()
            rng = self.range_() if kw != "integer" else (31, 0)
            while True:
                name = t.ident()
                if name not in self.dirs:
                    self.b.declare(name, self.rwidth(rng))
                if t.peek() == "[":  # memory: not supported
                    self.range_()
                    self.b.warn(f"Memory array '{name}' is not supported and was treated as a vector.")
                if t.accept("="):
                    self.assign_to(("id", name), self.expr())
                if not t.accept(","):
                    break
            t.expect(";")
        elif kw in ("parameter", "localparam"):
            t.next()
            self.param_decl(public=(kw == "parameter"))
            t.expect(";")
        elif kw == "assign":
            t.next()
            while True:
                lhs = self.lvalue()
                t.expect("=")
                self.assign_to(lhs, self.expr())
                if not t.accept(","):
                    break
            t.expect(";")
        elif kw in ("always", "always_ff", "always_comb", "always_latch"):
            t.next()
            self.always(kw)
        elif kw in ("initial", "final"):
            t.next()
            self.statement()
        elif kw in GATE_PRIMS:
            t.next()
            self.gate_primitive(kw)
        elif kw in SKIP_BLOCKS:
            t.next()
            self.b.warn(f"'{kw}' blocks are not supported and were skipped.")
            self.skip_block(kw)
        elif kw in ("genvar", "defparam", "assert", "timeunit", "timeprecision", "typedef", "import"):
            t.skip_to(";")
            t.accept(";")
        elif kw == ";":
            t.next()
        elif t.kind() == "id":
            self.instance()
        else:
            raise HDLError(f"line {t.line()}: unexpected '{kw}'")

    def assign_to(self, lhs, rhs):
        if lhs[0] == "id":
            self.b.synth(rhs, out=lhs[1])
        elif lhs[0] in ("slice", "index") and lhs[1][0] == "id":
            if lhs[0] == "index":
                i = eval_const(lhs[2], self.params)
                msb = lsb = i
            else:
                msb, lsb = max(lhs[2], lhs[3]), min(lhs[2], lhs[3])
            net = self.b.synth(rhs, hint=msb - lsb + 1)
            self.partial.setdefault(lhs[1][1], []).append((msb, lsb, net))
        elif lhs[0] == "concat":
            total = sum(self.b._lhs_width(x) for x in lhs[1])
            tmp = self.b.synth(rhs, hint=total)
            pos = total
            for part in lhs[1]:
                w = self.b._lhs_width(part)
                pos -= w
                self.assign_to(part, ("slice", ("id", tmp), pos + w - 1, pos))
        else:
            raise HDLError(f"line {self.t.line()}: unsupported assignment target")

    def finish_partials(self):
        for name, parts in self.partial.items():
            w = self.b.width(name)
            parts.sort(key=lambda p: -p[0])
            items, pos = [], w - 1
            for msb, lsb, net in parts:
                if msb < pos:
                    items.append(("const", 0, pos - msb))
                items.append(("id", net))
                pos = lsb - 1
            if pos >= 0:
                items.append(("const", 0, pos + 1))
            self.b.synth(("concat", items), out=name)

    def gate_primitive(self, kind):
        t = self.t
        while True:
            if t.peek() == "#":
                t.next()
                if t.accept("("):
                    t.skip_to(")")
                    t.expect(")")
                else:
                    t.next()
            name = t.ident() if t.kind() == "id" else None
            t.expect("(")
            args = [self.expr()]
            while t.accept(","):
                args.append(self.expr())
            t.expect(")")
            out, ins = args[0], args[1:]
            ctype = kind.upper()
            if out[0] != "id":
                raise HDLError(f"line {t.line()}: gate output must be a net name")
            nets = [self.b.synth(a) for a in ins]
            if ctype in ("NOT", "BUF"):
                self.b.cell(ctype, {"A": nets[0]}, self.b.width(out[1]), out[1], name=name)
            else:
                self.b.cell(ctype, {f"A{i}": n for i, n in enumerate(nets)},
                            self.b.width(out[1]), out[1], name=name)
            if not t.accept(","):
                break
        t.expect(";")

    def instance(self):
        t = self.t
        modname = t.ident()
        params = {}
        if t.accept("#"):
            t.expect("(")
            k = 0
            while not t.accept(")"):
                if t.accept("."):
                    pname = t.ident()
                    t.expect("(")
                    start = t.i
                    t.skip_to(")")
                    params[pname] = " ".join(x[1] for x in t.toks[start:t.i])
                    t.expect(")")
                else:
                    start = t.i
                    t.skip_to(",", ")")
                    params[f"#{k}"] = " ".join(x[1] for x in t.toks[start:t.i])
                    k += 1
                t.accept(",")
        while True:
            iname = t.ident()
            if t.peek() == "[":
                self.range_()
                self.b.warn(f"Instance array '{iname}' shown as a single instance.")
            t.expect("(")
            named, positional = {}, []
            while not t.accept(")"):
                if t.accept("."):
                    if t.accept("*"):
                        self.b.warn(f"'.*' port connection on '{iname}' is not supported.")
                    else:
                        pin = t.ident()
                        if t.accept("("):
                            if t.peek() != ")":
                                named[pin] = self.expr()
                            t.expect(")")
                        else:
                            named[pin] = ("id", pin)
                else:
                    positional.append(self.expr() if t.peek() not in (",", ")") else None)
                t.accept(",")
            self.make_instance(iname, modname, params, named, positional)
            if not t.accept(","):
                break
        t.expect(";")

    def make_instance(self, iname, modname, params, named, positional):
        sub = self.known.get(modname)
        cell = Cell(iname, "INST", {}, {}, {"module": modname, "parameters": params})
        self.m.cells.append(cell)
        if sub is None:
            cell.params["pins"] = {k: self.b.synth(v) for k, v in named.items()}
            self.pending_insts.append((self.m, cell, [None if e is None else self.b.synth(e)
                                                      for e in positional]))
            return
        pins = dict(named)
        for p, e in zip(sub.ports, positional):
            if e is not None:
                pins[p.name] = e
        for p in sub.ports:
            if p.name not in pins:
                continue
            e = pins[p.name]
            if p.direction == "input":
                cell.inputs[p.name] = self.b.synth(e)
            elif e[0] == "id":
                self.b.width(e[1])
                cell.outputs[p.name] = e[1]
            else:
                tmp = self.b.new_net(self.b._lhs_width(e), hint=_lhs_name(e))
                self.assign_to(e, ("id", tmp))
                cell.outputs[p.name] = tmp
        unknown = [k for k in pins if sub.port(k) is None]
        if unknown:
            self.b.warn(f"Instance '{iname}': unknown pin(s) {', '.join(unknown)} ignored.")
        cell.params["pin_order"] = [p.name for p in sub.ports]

    def resolve_instances(self):
        """Assign instance pins to inputs/outputs once all modules are known."""
        known = {m.name: m for m in self.modules}
        for m, cell, positional in self.pending_insts:
            pins = cell.params.pop("pins")
            sub = known.get(cell.params["module"])
            if positional:
                if sub:
                    for p, net in zip(sub.ports, positional):
                        if net is not None:
                            pins[p.name] = net
                else:
                    for k, net in enumerate(positional):
                        if net is not None:
                            pins[f"p{k}"] = net
            drivers = m.drivers()
            inputs = {p.name for p in m.ports if p.direction == "input"}
            order = [p.name for p in sub.ports] if sub else list(pins)
            for pin in order:
                if pin not in pins:
                    continue
                net = pins[pin]
                if sub:
                    d = sub.port(pin).direction
                else:
                    d = "input" if (net in drivers or net in inputs or net.startswith("_")) else "output"
                (cell.inputs if d == "input" else cell.outputs)[pin] = net
            if not sub:
                m.warnings.append(f"Module '{cell.params['module']}' is not defined in this file; "
                                  f"pin directions of '{cell.name}' were guessed.")
            cell.params["pin_order"] = order

    # ------------------------------------------------------------ always
    def always(self, kw):
        t = self.t
        sens = []
        star = kw in ("always_comb", "always_latch")
        if t.accept("@"):
            if t.accept("*"):
                star = True
            else:
                t.expect("(")
                if t.accept("*"):
                    star = True
                else:
                    while True:
                        edge = t.next() if t.peek() in ("posedge", "negedge") else None
                        sig = self.expr()
                        sens.append((edge, sig[1] if sig[0] == "id" else None))
                        if not (t.accept("or") or t.accept(",")):
                            break
                t.expect(")")
        body = self.statement()
        edges = [(e, s) for e, s in sens if e]
        if not edges:
            self.b.comb_block(body)
            return
        if len(edges) == 1:
            e, clk = edges[0]
            self.b.seq_block(body, clk, "pos" if e == "posedge" else "neg")
            return
        # async reset: body is `if (rst) ... else ...`
        inner = body
        while inner[0] == "block" and len(inner[1]) == 1:
            inner = inner[1][0]
        if inner[0] == "if":
            cond = inner[1]
            rst, active = self._reset_signal(cond)
            names = {s for _, s in edges}
            if rst in names:
                clk_e = next((e, s) for e, s in edges if s != rst)
                self.b.seq_block(inner[3] or ("nop",), clk_e[1],
                                 "pos" if clk_e[0] == "posedge" else "neg",
                                 rst=rst, rst_active=active, rst_stmt=inner[2])
                return
        e, clk = edges[0]
        self.b.warn("Could not identify asynchronous reset; extra edge signals ignored.")
        self.b.seq_block(body, clk, "pos" if e == "posedge" else "neg")

    @staticmethod
    def _reset_signal(cond):
        if cond[0] == "id":
            return cond[1], 1
        if cond[0] == "un" and cond[1] in ("NOT", "LNOT") and cond[2][0] == "id":
            return cond[2][1], 0
        if cond[0] == "bin" and cond[1] in ("EQ", "NE") and cond[2][0] == "id" and cond[3][0] == "const":
            v = cond[3][1] & 1
            return cond[2][1], v if cond[1] == "EQ" else 1 - v
        return None, 1

    def statement(self):
        t = self.t
        kw = t.peek()
        if kw == "begin":
            t.next()
            if t.accept(":"):
                t.ident()
            stmts = []
            while not t.accept("end"):
                if t.eof():
                    raise HDLError("missing 'end'")
                stmts.append(self.statement())
            if t.peek() == ":":
                t.next()
                t.ident()
            return ("block", stmts)
        if kw in ("unique", "priority"):
            t.next()
            return self.statement()
        if kw == "if":
            t.next()
            t.expect("(")
            cond = self.expr()
            t.expect(")")
            then = self.statement()
            other = self.statement() if t.accept("else") else None
            return ("if", cond, then, other)
        if kw in ("case", "casez", "casex"):
            t.next()
            t.expect("(")
            sel = self.expr()
            t.expect(")")
            items = []
            while not t.accept("endcase"):
                if t.accept("default"):
                    t.accept(":")
                    items.append((None, self.statement()))
                    continue
                labels = [self.expr()]
                while t.accept(","):
                    labels.append(self.expr())
                t.expect(":")
                items.append((labels, self.statement()))
            if kw != "case":
                self.b.warn(f"'{kw}' wildcards (x/z/?) are treated as 0.")
            return ("case", sel, items)
        if kw in ("for", "while", "repeat", "forever"):
            t.next()
            if t.accept("("):
                t.skip_to(")")
                t.expect(")")
            self.statement()
            self.b.warn(f"'{kw}' loops are not supported and were skipped.")
            return ("nop",)
        if kw == ";":
            t.next()
            return ("nop",)
        if kw.startswith("$") or kw in ("#", "disable", "wait", "->"):
            t.skip_to(";")
            t.accept(";")
            return ("nop",)
        lhs = self.lvalue()
        if t.accept("<="):
            blocking = False
        else:
            t.expect("=")
            blocking = True
        if t.peek() == "#":
            t.next()
            t.next()
        rhs = self.expr()
        t.expect(";")
        return ("asg", lhs, rhs, blocking)

    # ------------------------------------------------------------ expressions
    def lvalue(self):
        t = self.t
        if t.peek() == "{":
            t.next()
            items = [self.lvalue()]
            while t.accept(","):
                items.append(self.lvalue())
            t.expect("}")
            return ("concat", items)
        return self.postfix(("id", t.ident()), const_slices=True)

    def expr(self):
        cond = self.binary(0)
        if self.t.accept("?"):
            a = self.expr()
            self.t.expect(":")
            b = self.expr()
            return ("mux", cond, b, a)
        return cond

    def binary(self, level):
        if level >= len(BINARY_PREC):
            return self.unary()
        left = self.binary(level + 1)
        while self.t.peek() in BINARY_PREC[level] and self.t.kind() == "op":
            op = self.t.next()
            right = self.binary(level + 1)
            left = ("bin", BIN_OP[op], left, right)
        return left

    def unary(self):
        t = self.t
        if t.peek() in UN_OP and t.kind() == "op":
            op = t.next()
            return ("un", UN_OP[op], self.unary())
        return self.primary()

    def primary(self):
        t = self.t
        k, v = t.kind(), t.peek()
        if k == "num":
            t.next()
            val, w = parse_number(v)
            return ("const", val, w)
        if v == "(":
            t.next()
            e = self.expr()
            if t.accept(":"):  # min:typ:max
                e = self.expr()
                t.accept(":") and self.expr()
            t.expect(")")
            return e
        if v == "{":
            t.next()
            first = self.expr()
            if t.peek() == "{":  # replication
                t.next()
                items = [self.expr()]
                while t.accept(","):
                    items.append(self.expr())
                t.expect("}")
                t.expect("}")
                inner = items[0] if len(items) == 1 else ("concat", items)
                return ("repl", first, inner)
            items = [first]
            while t.accept(","):
                items.append(self.expr())
            t.expect("}")
            return ("concat", items)
        if k == "sys":
            name = t.next()
            args = []
            if t.accept("("):
                while not t.accept(")"):
                    args.append(self.expr())
                    t.accept(",")
            if name == "$clog2" and args:
                return ("call", "clog2", args[0])
            if name in ("$signed", "$unsigned") and args:
                return args[0]
            return ("call", name, *args)
        if k == "str":
            t.next()
            return ("const", 0, None)
        if v == "'" and t.peek(1) == "{":
            raise HDLError(f"line {t.line()}: assignment patterns are not supported")
        name = t.ident()
        if t.peek() == "(":  # function call
            t.next()
            args = []
            while not t.accept(")"):
                args.append(self.expr())
                t.accept(",")
            return ("call", name, *args)
        return self.postfix(("id", name))

    def postfix(self, base, const_slices=False):
        t = self.t
        while t.peek() == "[":
            t.next()
            first = self.expr()
            if t.accept(":"):
                msb = eval_const(first, self.params)
                lsb = eval_const(self.expr(), self.params)
                base = ("slice", base, msb, lsb)
            elif t.peek() in ("+:", "-:"):
                op = t.next()
                w = eval_const(self.expr(), self.params)
                s = eval_const(first, self.params)
                base = ("slice", base, s + w - 1, s) if op == "+:" else ("slice", base, s, s - w + 1)
            else:
                base = ("index", base, first)
            t.expect("]")
        return base


def _lhs_name(e) -> str:
    if e[0] == "id":
        return e[1]
    if e[0] == "slice":
        return f"{_lhs_name(e[1])}_{e[2]}_{e[3]}"
    if e[0] == "index" and e[2][0] == "const":
        return f"{_lhs_name(e[1])}_{e[2][1]}"
    return "out"


def parse_verilog(src: str) -> list[Module]:
    # first pass learns every module's port directions, second pass uses them
    first = VerilogParser(src).parse()
    return VerilogParser(src, {m.name: m for m in first}).parse()
