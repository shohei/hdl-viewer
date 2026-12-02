"""Vivado HLS C++ (synthesizable subset) -> netlist IR.

A small high-level-synthesis front-end that follows Vivado HLS conventions:

* The top function becomes the module.  Scalar arguments are input ports, pointer/reference
  arguments are output ports (or `x_i` / `x_o` when both read and written), a non-void return
  value is the `ap_return` port.
* Block-level protocol `ap_ctrl_hs` (default) adds `ap_start`, `ap_done`, `ap_idle`, `ap_ready`;
  `#pragma HLS INTERFACE ap_ctrl_none port=return` removes them.
* Port-level protocols `ap_none`, `ap_vld` (default for output pointers: adds `x_ap_vld`) and
  `ap_ovld` (default for in/out pointers: adds `x_o_ap_vld`).
* `static` variables (and non-const globals) become registers clocked by `ap_clk` with a
  synchronous, active-high `ap_rst` that loads their initial value.
* The schedule has latency 0: one call = one clock cycle.  Loops are fully unrolled (their
  trip count must be a compile-time constant), arrays are completely partitioned, functions
  are inlined, `if` / `switch` / `?:` become multiplexers.

Types: `ap_uint<N>`, `ap_int<N>`, `bool`, the C integer types and `<stdint.h>` types, `typedef`,
`using`, `enum`.  Values are modelled as unsigned (as in the rest of the tool).
"""
from __future__ import annotations

import re

from .builder import Builder, HDLError
from .ir import Module, Port

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<pragma>\#\s*pragma[^\n]*)
  | (?P<num>0[xX][0-9a-fA-F']+[uUlL]*|0[bB][01']+[uUlL]*|\d[\d']*[uUlL]*)
  | (?P<str>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])')
  | (?P<id>[A-Za-z_]\w*)
  | (?P<op><<=|>>=|\+\+|--|->|::|<<|>>|<=|>=|==|!=|&&|\|\||\+=|-=|\*=|/=|%=|&=|\|=|\^=|[^\s])
""", re.X)

C_TYPES = {
    "bool": 1, "char": 8, "short": 16, "int": 32, "long": 64, "unsigned": 32, "signed": 32,
    "uint8_t": 8, "uint16_t": 16, "uint32_t": 32, "uint64_t": 64,
    "int8_t": 8, "int16_t": 16, "int32_t": 32, "int64_t": 64, "size_t": 64,
}
QUALIFIERS = {"const", "static", "volatile", "inline", "constexpr", "register", "struct"}
ASSIGN_OPS = {"=": None, "+=": "ADD", "-=": "SUB", "*=": "MUL", "/=": "DIV", "%=": "MOD",
              "&=": "AND", "|=": "OR", "^=": "XOR", "<<=": "SHL", ">>=": "SHR"}
BINARY_PREC = [
    ["||"], ["&&"], ["|"], ["^"], ["&"], ["==", "!="], ["<", "<=", ">", ">="],
    ["<<", ">>"], ["+", "-"], ["*", "/", "%"],
]
BIN_OP = {"||": "LOR", "&&": "LAND", "|": "OR", "^": "XOR", "&": "AND", "==": "EQ",
          "!=": "NE", "<": "LT", "<=": "LE", ">": "GT", ">=": "GE", "<<": "SHL", ">>": "SHR",
          "+": "ADD", "-": "SUB", "*": "MUL", "/": "DIV", "%": "MOD"}
LOWBITS = {"ADD", "SUB", "MUL", "AND", "OR", "XOR", "SHL"}   # low result bits need low input bits only
REDUCERS = {"and_reduce": ("RAND", False), "or_reduce": ("ROR", False),
            "xor_reduce": ("RXOR", False), "nand_reduce": ("RAND", True),
            "nor_reduce": ("ROR", True), "xnor_reduce": ("RXOR", True)}
PASS_METHODS = {"to_uint", "to_int", "to_ulong", "to_long", "to_uint64", "to_int64", "to_bool",
                "to_char", "to_uchar", "to_short", "to_ushort"}
PORT_MODES = {"ap_none", "ap_vld", "ap_ovld", "ap_ctrl_none", "ap_ctrl_hs"}


def _mask(w: int) -> int:
    return (1 << w) - 1


def _bitlen(v: int) -> int:
    return max(1, v.bit_length())


def strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), src, flags=re.S)
    return re.sub(r"//[^\n]*", "", src)


def preprocess(src: str) -> str:
    """Remove comments, join continued lines, expand object-like #defines, drop other directives."""
    src = strip_comments(src).replace("\\\n", " ")
    macros: dict[str, str] = {}
    out = []
    for line in src.split("\n"):
        s = line.strip()
        if s.startswith("#"):
            d = re.match(r"#\s*(\w+)\s*(.*)", s)
            kw = d.group(1) if d else ""
            if kw == "define":
                m = re.match(r"([A-Za-z_]\w*)(\(?)\s*(.*)", d.group(2))
                if m and not m.group(2):
                    macros[m.group(1)] = m.group(3).strip()
            if kw == "pragma":
                out.append(_expand(line, macros))
            else:
                out.append("")
            continue
        out.append(_expand(line, macros))
    return "\n".join(out)


def _expand(line: str, macros: dict[str, str]) -> str:
    for _ in range(8):  # nested macros
        new = line
        for k, v in macros.items():
            new = re.sub(rf"\b{re.escape(k)}\b", v, new)
        if new == line:
            break
        line = new
    return line


class Tokens:
    def __init__(self, src: str):
        self.toks: list[list] = []
        line = 1
        for m in TOKEN_RE.finditer(src):
            kind, val = m.lastgroup, m.group()
            if kind != "ws":
                self.toks.append([kind, val, line])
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

    def err(self, msg):
        return HDLError(f"line {self.line()}: {msg}")

    def expect(self, v):
        if self.peek() != v:
            raise self.err(f"expected '{v}' but found '{self.peek() or 'end of file'}'")
        self.i += 1

    def expect_close_angle(self):
        """'>' that closes a template argument list (splits '>>')."""
        if self.peek() == ">>":
            self.toks[self.i][1] = ">"
            return
        self.expect(">")

    def ident(self):
        if self.kind() != "id":
            raise self.err(f"expected identifier but found '{self.peek() or 'end of file'}'")
        return self.next()

    def eof(self):
        return self.i >= len(self.toks)


# ====================================================================== parser (C++ -> AST)
class CParser:
    """Expressions: ('num', v, w|None) ('var', n) ('un', op, a) ('bin', op, a, b)
    ('tern', c, a, b) ('cast', w, a) ('index', base, i) ('range', base, hi, lo)
    ('concat', [items]) ('method', obj, name, [args]) ('call', name, [args]) ('addr', a)

    Statements: ('decl', type, [(name, dims, init)], quals) ('asg', lhs, op, rhs) ('if', c, t, e)
    ('for', init, cond, step, body) ('while', cond, body) ('switch', sel, [(labels, [stmts])])
    ('break',) ('continue',) ('return', e) ('block', [stmts]) ('expr', e) ('pragma', text) ('nop',)
    """

    def __init__(self, src: str):
        self.t = Tokens(preprocess(src))
        self.typedefs: dict[str, int] = {}
        self.consts: dict[str, int] = {}          # enum members (compile-time)
        self.funcs: dict[str, dict] = {}
        self.globals: list[tuple] = []           # decl statements at file scope
        self.signed_used = False

    # ------------------------------------------------------------ types
    def is_type_start(self, k=0) -> bool:
        v = self.t.peek(k)
        if v in QUALIFIERS or v in C_TYPES or v in self.typedefs or v in ("ap_uint", "ap_int", "void"):
            return True
        if v == "std" and self.t.peek(k + 1) == "::":
            return True
        if v in ("ap_fixed", "ap_ufixed", "float", "double"):
            raise self.t.err(f"'{v}' is not supported (only integer types: ap_uint, ap_int, int, …)")
        if v == "hls" and self.t.peek(k + 1) == "::":
            raise self.t.err("hls:: library types (streams, math) are not supported")
        return False

    def parse_type(self):
        """Returns (width, quals) — width 0 means void."""
        t = self.t
        quals = set()
        while t.peek() in QUALIFIERS:
            q = t.next()
            if q == "struct":
                raise t.err("structs are not supported")
            quals.add(q)
        if t.peek() == "std" and t.peek(1) == "::":
            t.next()
            t.next()
        v = t.next()
        if v in ("ap_uint", "ap_int"):
            if v == "ap_int":
                self.signed_used = True
            t.expect("<")
            w = self.const_eval(self.binary(7))  # stop before '<' / '>'
            t.expect_close_angle()
            width = w
        elif v == "void":
            width = 0
        elif v in self.typedefs:
            width = self.typedefs[v]
        elif v in C_TYPES:
            width = C_TYPES[v]
            words = [v]
            while t.peek() in C_TYPES:
                words.append(t.next())
            rest = [x for x in words if x not in ("unsigned", "signed")]
            if not rest:
                width = 32
            elif words.count("long") == 2 or "long" in rest:
                width = 64
            else:
                width = C_TYPES[rest[-1]] if rest[-1] != "int" or len(rest) == 1 else 32
                if "short" in rest:
                    width = 16
                if "char" in rest:
                    width = 8
        else:
            raise t.err(f"unknown type '{v}'")
        while t.peek() in QUALIFIERS:
            quals.add(t.next())
        if width < 0 or width > 4096:
            raise t.err(f"unsupported bit width {width}")
        return width, quals

    def const_eval(self, e) -> int:
        k = e[0]
        if k == "num":
            return e[1]
        if k == "var":
            if e[1] in self.consts:
                return self.consts[e[1]]
            for g in self.globals:
                if g[0] == "decl" and "const" in g[3]:
                    for name, dims, init in g[2]:
                        if name == e[1] and not dims and init is not None:
                            return self.const_eval(init)
            raise self.t.err(f"'{e[1]}' is not a compile-time constant")
        if k == "un":
            a = self.const_eval(e[2])
            return {"NEG": -a, "NOT": ~a, "LNOT": int(not a), "POS": a}[e[1]]
        if k == "bin":
            a, b = self.const_eval(e[2]), self.const_eval(e[3])
            return _fold(e[1], a, b, 64)
        if k == "tern":
            return self.const_eval(e[2] if self.const_eval(e[1]) else e[3])
        if k == "cast":
            return self.const_eval(e[2]) & _mask(e[1])
        raise self.t.err("expression is not a compile-time constant")

    # ------------------------------------------------------------ top level
    def parse(self):
        t = self.t
        while not t.eof():
            v = t.peek()
            if t.kind() == "pragma":
                t.next()
            elif v == ";":
                t.next()
            elif v == "typedef":
                t.next()
                w, _ = self.parse_type()
                name = t.ident()
                t.expect(";")
                self.typedefs[name] = w
            elif v == "using":
                t.next()
                if t.accept("namespace"):
                    while not t.accept(";"):
                        t.next()
                    continue
                name = t.ident()
                t.expect("=")
                self.typedefs[name] = self.parse_type()[0]
                t.expect(";")
            elif v == "enum":
                self.enum()
            elif v == "template":
                raise t.err("template functions are not supported")
            elif v in ("namespace", "class"):
                raise t.err(f"'{v}' is not supported")
            elif v == "extern":
                t.next()
                if t.kind() == "str":
                    t.next()
            elif self.is_type_start():
                self.global_item()
            else:
                raise t.err(f"unexpected '{v}' at file scope")
        return self

    def enum(self):
        t = self.t
        t.expect("enum")
        t.accept("class")
        name = t.ident() if t.kind() == "id" else None
        if t.accept(":"):
            self.parse_type()
        t.expect("{")
        val = 0
        members = []
        while not t.accept("}"):
            m = t.ident()
            if t.accept("="):
                val = self.const_eval(self.ternary())
            self.consts[m] = val
            members.append(val)
            val += 1
            t.accept(",")
        if name:
            self.typedefs[name] = max(_bitlen(v) for v in members) if members else 1
        if t.kind() == "id":  # enum X {...} var;
            raise t.err("declare enum variables separately from the enum definition")
        t.expect(";")

    def global_item(self):
        t = self.t
        start = t.i
        w, quals = self.parse_type()
        ptr = t.accept("*") or t.accept("&")
        name = t.ident()
        if t.peek() == "(":
            if ptr:
                raise t.err("functions returning pointers are not supported")
            params = self.params()
            if t.accept(";"):
                return  # prototype
            body = self.block()
            if name in self.funcs:
                raise HDLError(f"function '{name}' is defined twice (overloading is not supported)")
            self.funcs[name] = {"ret": w, "params": params, "body": body, "line": t.toks[start][2]}
            return
        t.i = start
        self.globals.append(self.declaration())

    def params(self):
        t = self.t
        t.expect("(")
        out = []
        if t.peek() == "void" and t.peek(1) == ")":
            t.next()
        while not t.accept(")"):
            w, quals = self.parse_type()
            kind = "value"
            if t.accept("*"):
                kind = "ptr"
            elif t.accept("&"):
                kind = "ref"
            name = t.ident()
            dims = []
            while t.accept("["):
                dims.append(self.const_eval(self.expr()) if t.peek() != "]" else 0)
                t.expect("]")
            if dims:
                kind = "array"
            out.append({"name": name, "width": w, "kind": kind, "dims": dims, "const": "const" in quals})
            t.accept(",")
        return out

    # ------------------------------------------------------------ statements
    def block(self):
        t = self.t
        t.expect("{")
        items = []
        while not t.accept("}"):
            if t.eof():
                raise t.err("missing '}'")
            items.append(self.statement())
        return ("block", items)

    def declaration(self):
        t = self.t
        w, quals = self.parse_type()
        if w == 0:
            raise t.err("'void' variable")
        decls = []
        while True:
            if t.peek() in ("*", "&"):
                raise t.err("pointer / reference variables are not supported")
            name = t.ident()
            dims = []
            while t.accept("["):
                dims.append(self.const_eval(self.expr()))
                t.expect("]")
            init = None
            if t.accept("="):
                init = self.init_list() if t.peek() == "{" else self.expr()
            elif t.peek() == "{":
                init = self.init_list()
            elif t.peek() == "(":
                t.next()
                init = self.expr()
                t.expect(")")
            decls.append((name, dims, init))
            if not t.accept(","):
                break
        t.expect(";")
        return ("decl", w, decls, quals)

    def init_list(self):
        t = self.t
        t.expect("{")
        items = []
        while not t.accept("}"):
            items.append(self.init_list() if t.peek() == "{" else self.expr())
            t.accept(",")
        return ("list", items)

    def statement(self):
        t = self.t
        v = t.peek()
        if t.kind() == "pragma":
            return ("pragma", t.next())
        if v == "{":
            return self.block()
        if v == ";":
            t.next()
            return ("nop",)
        if v == "if":
            t.next()
            t.expect("(")
            c = self.expr()
            t.expect(")")
            a = self.statement()
            b = self.statement() if t.accept("else") else None
            return ("if", c, a, b)
        if v == "for":
            t.next()
            t.expect("(")
            init = ("nop",)
            if not t.accept(";"):
                init = self.declaration() if self.is_type_start() else self.simple_statement(";")
            cond = None if t.peek() == ";" else self.expr()
            t.expect(";")
            step = ("nop",) if t.peek() == ")" else self.simple_statement(")", multi=True)
            body = self.statement()
            return ("for", init, cond, step, body)
        if v == "while":
            t.next()
            t.expect("(")
            c = self.expr()
            t.expect(")")
            return ("while", c, self.statement())
        if v == "do":
            raise t.err("do … while loops are not supported; use a for loop")
        if v == "switch":
            return self.switch()
        if v == "break":
            t.next()
            t.expect(";")
            return ("break",)
        if v == "continue":
            t.next()
            t.expect(";")
            return ("continue",)
        if v == "return":
            t.next()
            e = None if t.peek() == ";" else self.expr()
            t.expect(";")
            return ("return", e)
        if v == "goto":
            raise t.err("goto is not supported")
        if self.is_type_start() and not (t.peek(1) == "(" and v in self.typedefs):
            return self.declaration()
        return self.simple_statement(";")

    def simple_statement(self, end, multi=False):
        """Assignment / increment / call statement, terminated by `end` (consumed)."""
        t = self.t
        items = []
        while True:
            if t.peek() in ("++", "--"):
                op = "ADD" if t.next() == "++" else "SUB"
                lhs = self.unary()
                items.append(("asg", lhs, op, ("num", 1, None)))
            else:
                e = self.ternary()
                v = t.peek()
                if v in ASSIGN_OPS:
                    t.next()
                    items.append(("asg", e, ASSIGN_OPS[v], self.expr()))
                elif v in ("++", "--"):
                    t.next()
                    items.append(("asg", e, "ADD" if v == "++" else "SUB", ("num", 1, None)))
                elif e[0] in ("call", "method"):
                    items.append(("expr", e))
                else:
                    raise t.err("expression statement has no effect (expected an assignment)")
            if multi and t.accept(","):
                continue
            break
        t.expect(end)
        return items[0] if len(items) == 1 else ("block", items)

    def switch(self):
        t = self.t
        t.expect("switch")
        t.expect("(")
        sel = self.expr()
        t.expect(")")
        t.expect("{")
        entries = []
        while not t.accept("}"):
            if t.peek() in ("case", "default"):
                labels = []
                while t.peek() in ("case", "default"):
                    if t.next() == "case":
                        labels.append(self.ternary())
                    else:
                        labels.append(None)
                    t.expect(":")
                entries.append((labels, []))
            else:
                if not entries:
                    raise t.err("statement before the first case label")
                entries[-1][1].append(self.statement())
        return ("switch", sel, entries)

    # ------------------------------------------------------------ expressions
    def expr(self):
        return self.ternary()

    def ternary(self):
        c = self.binary(0)
        if self.t.accept("?"):
            a = self.ternary()
            self.t.expect(":")
            b = self.ternary()
            return ("tern", c, a, b)
        return c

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
        v = t.peek()
        if v in ("~", "!", "-", "+"):
            t.next()
            return ("un", {"~": "NOT", "!": "LNOT", "-": "NEG", "+": "POS"}[v], self.unary())
        if v == "*":
            t.next()
            return self.unary()       # dereference of a pointer argument
        if v == "&":
            t.next()
            return ("addr", self.unary())
        if v in ("++", "--"):
            raise t.err(f"'{v}' inside an expression is not supported; use a separate statement")
        if v == "(" and self.is_type_start(1):
            start = t.i
            t.next()
            w, _ = self.parse_type()
            if t.accept(")"):
                return ("cast", w, self.unary())
            t.i = start          # '(ap_uint<4>(x), y)': a functional cast inside parentheses
        return self.postfix(self.primary())

    def args(self):
        t = self.t
        t.expect("(")
        out = []
        while not t.accept(")"):
            out.append(self.expr())
            t.accept(",")
        return out

    def postfix(self, e):
        t = self.t
        while True:
            if t.accept("["):
                i = self.expr()
                t.expect("]")
                e = ("index", e, i)
            elif t.peek() == "." and t.kind(1) == "id":
                t.next()
                name = t.next()
                args = self.args() if t.peek() == "(" else []
                e = ("method", e, name, args)
            elif t.peek() == "(" and e[0] in ("var", "index"):
                args = self.args()          # x(hi, lo) is ap_int's range shorthand
                if len(args) == 2:
                    e = ("range", e, args[0], args[1])
                elif len(args) == 1:
                    e = ("index", e, args[0])
                else:
                    raise t.err("unsupported call")
            else:
                return e

    def primary(self):
        t = self.t
        k, v = t.kind(), t.peek()
        if k == "num":
            t.next()
            s = v.replace("'", "").rstrip("uUlL")
            if s.lower().startswith("0x"):
                val = int(s, 16)
            elif s.lower().startswith("0b"):
                val = int(s[2:], 2)
            elif len(s) > 1 and s.startswith("0"):
                val = int(s, 8)
            else:
                val = int(s)
            return ("num", val, None)
        if k == "str" and v.startswith("'"):
            t.next()
            return ("num", ord(v[1:-1].encode().decode("unicode_escape")), 8)
        if v in ("true", "false"):
            t.next()
            return ("num", int(v == "true"), 1)
        if v == "(":
            t.next()
            items = [self.expr()]
            while t.accept(","):
                items.append(self.expr())       # (a, b): ap_int concatenation
            t.expect(")")
            return items[0] if len(items) == 1 else ("concat", items)
        if v in ("static_cast", "reinterpret_cast"):
            t.next()
            t.expect("<")
            w, _ = self.parse_type()
            t.expect_close_angle()
            t.expect("(")
            a = self.expr()
            t.expect(")")
            return ("cast", w, a)
        if v == "sizeof":
            raise t.err("sizeof is not supported")
        if self.is_type_start():               # functional cast: ap_uint<8>(x), data_t(x)
            w, _ = self.parse_type()
            t.expect("(")
            a = self.expr() if t.peek() != ")" else ("num", 0, None)
            t.expect(")")
            return ("cast", w, a)
        if k == "id":
            name = t.next()
            if name in self.consts:
                return ("num", self.consts[name], None)
            if t.peek() == "(":   # a function call, or x(hi, lo) on a variable (decided later)
                return ("call", name, self.args())
            return ("var", name)
        raise t.err(f"unexpected '{v or 'end of file'}' in expression")


def _fold(op, a, b, w):
    r = {
        "ADD": lambda: a + b, "SUB": lambda: a - b, "MUL": lambda: a * b,
        "DIV": lambda: a // b if b else 0, "MOD": lambda: a % b if b else 0,
        "SHL": lambda: a << b if b < 4096 else 0, "SHR": lambda: a >> b,
        "AND": lambda: a & b, "OR": lambda: a | b, "XOR": lambda: a ^ b,
        "EQ": lambda: int(a == b), "NE": lambda: int(a != b), "LT": lambda: int(a < b),
        "LE": lambda: int(a <= b), "GT": lambda: int(a > b), "GE": lambda: int(a >= b),
        "LAND": lambda: int(bool(a) and bool(b)), "LOR": lambda: int(bool(a) or bool(b)),
    }[op]()
    return r & _mask(w) if w else r


# ====================================================================== elaboration (AST -> IR)
FLAGS = ("$live", "$brk", "$cont")


class Elab:
    """Symbolic execution of the top function into a netlist (one call = one clock cycle)."""

    MAX_ITER = 4096

    def __init__(self, p: CParser, top: str):
        self.p = p
        self.top = top
        self.m = Module(top)
        self.b = Builder(self.m)
        self.memo: dict = {}
        self.nots: dict[str, str] = {}
        self.concats: dict[str, list] = {}
        self.vars: dict[str, dict] = {}      # key -> {"w", "dims", "const"}
        self.env: dict[str, tuple] = {}
        self.scopes: list[dict[str, str]] = [{}]
        self.uid = 0
        self.statics: list[tuple[str, str, int, int]] = []   # env key, Q net, width, init
        self.static_keys: dict[int, list] = {}
        self.out_keys: set[str] = set()
        self.depth = 0
        self.loop_depth = 0

    # ------------------------------------------------------------ values
    # a value is ('c', value, width) or ('n', net)
    def C(self, v, w):
        w = max(1, w)
        return ("c", v & _mask(w), w)

    def W(self, v):
        return v[2] if v[0] == "c" else self.m.nets[v[1]]

    @staticmethod
    def eff(v, W):
        """Width that matters for value-preserving operations (constants: their bit length)."""
        return _bitlen(v[1]) if v[0] == "c" else W(v)

    def net(self, v):
        if v[0] == "n":
            return v[1]
        key = ("const", v[1], v[2])
        if key not in self.memo:
            self.memo[key] = self.b.const(v[1], v[2])
        return self.memo[key]

    def cell(self, ctype, ins: dict, w, params=None):
        pins = {p: self.net(v) for p, v in ins.items()}
        key = (ctype, tuple(sorted(pins.items())), w, tuple(sorted((params or {}).items())))
        if key not in self.memo:
            self.memo[key] = self.b.cell(ctype, pins, w, params=params)
        return ("n", self.memo[key])

    def fit(self, v, w):
        """Exactly w bits (truncate or zero-extend)."""
        w = max(1, w)
        if v[0] == "c":
            return self.C(v[1], w)
        cw = self.W(v)
        if cw == w:
            return v
        if cw > w:
            return self.slice(v, w - 1, 0)
        return self.concat([self.C(0, w - cw)] + self.concats.get(v[1], [v]))

    def trunc(self, v, w):
        return self.fit(v, w) if self.W(v) > w else v

    def slice(self, v, hi, lo):
        if v[0] == "c":
            return self.C(v[1] >> lo, hi - lo + 1)
        if lo == 0 and hi == self.W(v) - 1:
            return v
        if hi >= self.W(v):
            return self.fit(self.slice(v, self.W(v) - 1, lo) if lo < self.W(v) else self.C(0, 1),
                            hi - lo + 1)
        return self.cell("SLICE", {"A": v}, hi - lo + 1, {"msb": hi, "lsb": lo})

    def concat(self, items):
        items = [x for x in items if x is not None]
        if len(items) == 1:
            return items[0]
        if all(x[0] == "c" for x in items):
            r, w = 0, 0
            for x in items:
                r = (r << x[2]) | x[1]
                w += x[2]
            return self.C(r, w)
        merged = []
        for x in items:  # merge adjacent constants
            if merged and x[0] == "c" and merged[-1][0] == "c":
                y = merged.pop()
                x = self.C((y[1] << x[2]) | x[1], y[2] + x[2])
            merged.append(x)
        if len(merged) == 1:
            return merged[0]
        r = self.cell("CONCAT", {f"I{i}": x for i, x in enumerate(merged)},
                      sum(self.W(x) for x in merged))
        self.concats[r[1]] = merged
        return r

    def bit(self, v):
        if v[0] == "c":
            return self.C(int(v[1] != 0), 1)
        if self.W(v) == 1:
            return v
        return self.cell("ROR", {"A": v}, 1)

    def lnot(self, v):
        v = self.bit(v)
        if v[0] == "c":
            return self.C(1 - v[1], 1)
        if v[1] in self.nots:
            return ("n", self.nots[v[1]])
        r = self.cell("NOT", {"A": v}, 1)
        self.nots[r[1]] = v[1]
        self.nots[v[1]] = r[1]
        return r

    def complementary(self, a, b):
        return a[0] == "n" and b[0] == "n" and self.nots.get(a[1]) == b[1]

    def land(self, a, b):
        a, b = self.bit(a), self.bit(b)
        if a[0] == "c":
            return b if a[1] else a
        if b[0] == "c":
            return a if b[1] else b
        if a == b:
            return a
        if self.complementary(a, b):
            return self.C(0, 1)
        return self.cell("AND", {"A0": a, "A1": b}, 1)

    def lor(self, a, b):
        a, b = self.bit(a), self.bit(b)
        if a[0] == "c":
            return a if a[1] else b
        if b[0] == "c":
            return b if b[1] else a
        if a == b:
            return a
        if self.complementary(a, b):
            return self.C(1, 1)
        return self.cell("OR", {"A0": a, "A1": b}, 1)

    def mux(self, s, a0, a1, w=None):
        """s ? a1 : a0"""
        if w is None:
            w = max(self.W(a0), self.W(a1))
        a0, a1 = self.fit(a0, w), self.fit(a1, w)
        if a0 == a1:
            return a0
        s = self.bit(s)
        if s[0] == "c":
            return a1 if s[1] else a0
        if w == 1 and a0[0] == "c" and a1[0] == "c":
            return s if a1[1] else self.lnot(s)
        return self.cell("MUX", {"S": s, "A": a0, "B": a1}, w)

    def binop(self, op, a, b, want=None):
        W = self.W
        if op == "LAND":
            return self.land(a, b)
        if op == "LOR":
            return self.lor(a, b)
        if op in ("EQ", "NE", "LT", "LE", "GT", "GE"):
            if a[0] == "c" and b[0] == "c":
                return self.C(_fold(op, a[1], b[1], 1), 1)
            if a[0] == "c":   # constant on the right
                a, b = b, a
                op = {"LT": "GT", "LE": "GE", "GT": "LT", "GE": "LE"}.get(op, op)
            if b[0] == "c":
                wa = W(a)
                if b[1] > _mask(wa):  # constant out of range of the other operand
                    return self.C(int(op in ("NE", "LT", "LE")), 1)
                b = self.C(b[1], wa)
            if op in ("EQ", "NE") and b[0] == "c" and W(a) == 1 and b[1] in (0, 1):
                return a if (b[1] == 1) == (op == "EQ") else self.lnot(a)
            if op in ("EQ", "NE") and a[0] == "c" and W(b) == 1 and a[1] in (0, 1):
                return b if (a[1] == 1) == (op == "EQ") else self.lnot(b)
            return self.cell(op, {"A": a, "B": b}, 1)
        ea, eb = self.eff(a, W), self.eff(b, W)
        if op in ("ADD", "SUB"):
            nat = max(ea, eb) + 1
        elif op == "MUL":
            nat = ea + eb
        elif op in ("AND", "OR", "XOR"):
            nat = max(ea, eb) if op != "AND" else min(ea, eb) if (a[0] == "c" or b[0] == "c") else max(ea, eb)
        elif op in ("SHL", "SHR", "DIV"):
            nat = W(a)
        elif op == "MOD":
            nat = min(ea, eb)
        else:
            raise HDLError(f"unsupported operator {op}")
        w = min(nat, want) if (want and op in LOWBITS) else nat
        if op == "SUB" and want and want > nat:
            w = want    # ap_int: a - b is signed; sign extension == subtraction modulo 2^want
        w = max(1, w)
        if a[0] == "c" and b[0] == "c":
            return self.C(_fold(op, a[1], b[1], w), w)
        if op in LOWBITS:
            a, b = self.trunc(a, w), self.trunc(b, w) if op != "SHL" else b
        # algebraic simplifications (keep unrolled code small)
        if b[0] == "c":
            if b[1] == 0 and op in ("ADD", "SUB", "OR", "XOR", "SHL", "SHR"):
                return self.fit(a, w)
            if b[1] == 0 and op in ("AND", "MUL"):
                return self.C(0, w)
            if b[1] == 1 and op in ("MUL", "DIV"):
                return self.fit(a, w)
            if op == "AND" and b[1] & _mask(W(a)) == _mask(W(a)):
                return self.fit(a, w)
        if a[0] == "c":
            if a[1] == 0 and op in ("ADD", "OR", "XOR"):
                return self.fit(b, w)
            if a[1] == 0 and op in ("AND", "MUL", "SHL", "SHR", "DIV", "MOD"):
                return self.C(0, w)
            if a[1] == 1 and op == "MUL":
                return self.fit(b, w)
        if op in ("AND", "OR", "XOR"):
            return self.cell(op, {"A0": a, "A1": b}, w)
        return self.cell(op, {"A": a, "B": b}, w)

    # ------------------------------------------------------------ names / variables
    def new_key(self, name):
        self.uid += 1
        return f"{name}#{self.uid}"

    def lookup(self, name):
        for s in reversed(self.scopes):
            if name in s:
                return s[name]
        return None

    def info(self, name):
        key = self.lookup(name)
        if key is None:
            raise HDLError(f"'{name}' is not declared")
        return key, self.vars[key]

    @staticmethod
    def ekey(key, flat=None):
        return key if flat is None else f"{key}[{flat}]"

    def guard(self):
        """Condition under which the current statement executes: None (always), False (never)."""
        vals = [self.env[f] for f in FLAGS]
        if any(v[0] == "c" and v[1] == 0 for v in vals):
            return False
        live = [v for v in vals if v[0] == "n"]
        if not live:
            return None
        g = live[0]
        for v in live[1:]:
            g = self.land(g, v)
        return g

    def store(self, ekey, val, w):
        g = self.guard()
        if g is False:
            return
        val = self.fit(val, w)
        if g is not None:
            val = self.mux(g, self.env[ekey], val, w)
        self.env[ekey] = val
        base = ekey.split("[", 1)[0]
        if base in self.out_keys:
            wk = f"$w:{base}"
            self.env[wk] = self.C(1, 1) if g is None else self.lor(self.env[wk], g)

    def set_flag(self, flag, value):
        g = self.guard()
        if g is False:
            return
        v = self.C(value, 1)
        self.env[flag] = v if g is None else self.mux(g, self.env[flag], v, 1)

    # ------------------------------------------------------------ expressions
    def ev(self, e, want=None):
        k = e[0]
        if k == "num":
            v = e[1]
            w = e[2] or max(32, _bitlen(v))
            return self.C(v, w)
        if k == "var":
            key, inf = self.info(e[1])
            if inf["dims"]:
                raise HDLError(f"array '{e[1]}' used without an index")
            return self.env[key]
        if k == "addr":
            return self.ev(e[1], want)
        if k == "un":
            op = e[1]
            if op == "POS":
                return self.ev(e[2], want)
            if op == "LNOT":
                return self.lnot(self.ev(e[2]))
            a = self.ev(e[2], want)
            w = min(self.W(a), want) if want else self.W(a)
            if op == "NEG":   # signed result: -a modulo 2^want
                w = want or self.W(a) + 1
            a = self.trunc(a, w)
            if op == "NOT":
                if a[0] == "c":
                    return self.C(~a[1], w)
                return self.cell("NOT", {"A": a}, w)
            if op == "NEG":
                if a[0] == "c":
                    return self.C(-a[1], w)
                return self.cell("SUB", {"A": self.C(0, w), "B": a}, w)
        if k == "bin":
            op = e[1]
            if op in LOWBITS:
                a = self.ev(e[2], want)
                b = self.ev(e[3], want if op != "SHL" else None)
            else:
                a, b = self.ev(e[2]), self.ev(e[3])
            return self.binop(op, a, b, want)
        if k == "tern":
            c = self.bit(self.ev(e[1]))
            if c[0] == "c":
                return self.ev(e[2] if c[1] else e[3], want)
            a, b = self.ev(e[2], want), self.ev(e[3], want)
            w = max(self.eff(a, self.W), self.eff(b, self.W))
            if a[0] == "n":
                w = max(w, self.W(a))
            if b[0] == "n":
                w = max(w, self.W(b))
            if want:
                w = min(w, want)
            return self.mux(c, b, a, w)
        if k == "cast":
            w = e[1]
            if w == 1 and e[1] == 1:  # (bool)x is a truth value
                inner = self.ev(e[2])
                return self.bit(inner)
            return self.fit(self.ev(e[2], min(w, want) if want else w), w)
        if k == "concat":
            return self.concat([self.ev(x) for x in e[1]])
        if k == "index":
            return self.read_index(e)
        if k == "range":
            base = self.ev(e[1])
            hi, lo = self.const_int(e[2]), self.const_int(e[3])
            if hi < lo:
                raise HDLError("range(hi, lo) with hi < lo (bit reversal) is not supported")
            return self.slice(base, hi, lo)
        if k == "method":
            return self.method(e)
        if k == "call":
            if self.lookup(e[1]) is not None:
                return self.ev(self.var_call(e), want)
            return self.call(e[1], e[2])
        if k == "list":
            raise HDLError("initializer list used as a value")
        raise HDLError(f"cannot synthesize '{k}'")

    def var_call(self, e):
        """x(hi, lo) / x(i) on a variable: ap_int range / bit shorthand."""
        _, name, args = e
        if self.lookup(name) is None:
            raise HDLError(f"unsupported assignment target '{name}(…)'")
        if len(args) == 2:
            return ("range", ("var", name), args[0], args[1])
        if len(args) == 1:
            return ("index", ("var", name), args[0])
        raise HDLError(f"'{name}' is a variable, not a function")

    def const_int(self, e) -> int:
        v = self.ev(e)
        if v[0] != "c":
            raise HDLError("a compile-time constant is required here (e.g. a bit range)")
        return v[1]

    def method(self, e):
        _, obj, name, args = e
        if name in REDUCERS:
            ctype, inv = REDUCERS[name]
            a = self.ev(obj)
            if a[0] == "c":
                w = a[2]
                r = {"RAND": int(a[1] == _mask(w)), "ROR": int(a[1] != 0),
                     "RXOR": bin(a[1]).count("1") & 1}[ctype]
                return self.C(r ^ int(inv), 1)
            r = self.cell(ctype, {"A": a}, 1) if self.W(a) > 1 or ctype == "RXOR" else a
            if self.W(a) == 1:
                r = a
            return self.lnot(r) if inv else r
        if name in PASS_METHODS:
            a = self.ev(obj)
            return self.bit(a) if name == "to_bool" else a
        if name == "range":
            if not args:
                return self.ev(obj)
            return self.ev(("range", obj, args[0], args[1]))
        if name in ("bit", "get_bit", "test"):
            return self.ev(("index", obj, args[0]))
        if name == "length":
            return self.C(self.W(self.ev(obj)), 32)
        if name == "concat":
            return self.concat([self.ev(obj), self.ev(args[0])])
        raise HDLError(f"method '.{name}()' is not supported")

    def resolve(self, e):
        """lvalue/rvalue chain -> (key, info, [array index exprs], bit index expr | None)."""
        idx = []
        while e[0] == "index":
            idx.insert(0, e[2])
            e = e[1]
        if e[0] == "addr":
            e = e[1]
        if e[0] != "var":
            return None
        key, inf = self.info(e[1])
        nd = len(inf["dims"])
        if len(idx) < nd:
            raise HDLError(f"array '{e[1]}' needs {nd} index(es)")
        if len(idx) > nd + 1:
            raise HDLError(f"too many indexes on '{e[1]}'")
        return key, inf, idx[:nd], (idx[nd] if len(idx) > nd else None)

    def elements(self, key, inf, idx_exprs):
        """[(condition Val, element key)] selected by the index expressions."""
        dims = inf["dims"]
        sel = [(self.C(1, 1), 0)]
        for d, ie in zip(dims, idx_exprs):
            iv = self.ev(ie)
            nxt = []
            for cond, flat in sel:
                if iv[0] == "c":
                    if iv[1] >= d:
                        raise HDLError(f"index {iv[1]} is out of range for dimension {d}")
                    nxt.append((cond, flat * d + iv[1]))
                else:
                    for j in range(d):
                        nxt.append((self.land(cond, self.binop("EQ", iv, self.C(j, _bitlen(j)))),
                                    flat * d + j))
            sel = nxt
        return [(c, self.ekey(key, f)) for c, f in sel]

    def read_index(self, e):
        r = self.resolve(e)
        if r is None:                       # bit select of an expression
            base, i = self.ev(e[1]), self.ev(e[2])
            return self.bit_of(base, i)
        key, inf, aidx, bidx = r
        if inf["dims"]:
            opts = self.elements(key, inf, aidx)
            val = self.env[opts[0][1]]
            for cond, ek in opts[1:]:
                val = self.mux(cond, val, self.env[ek], inf["w"])
        else:
            val = self.env[key]
        if bidx is not None:
            val = self.bit_of(val, self.ev(bidx))
        return val

    def bit_of(self, v, i):
        if i[0] == "c":
            return self.slice(v, i[1], i[1]) if i[1] < self.W(v) else self.C(0, 1)
        if v[0] == "c":
            v = self.fit(v, v[2])
        return self.cell("INDEX", {"A": v, "I": i}, 1)

    # ------------------------------------------------------------ assignment
    def lvalue(self, lhs):
        """x.range(h, l) / x(h, l) / x.bit(i) / *p as assignment targets -> range / index / var."""
        if lhs[0] == "call":
            return self.var_call(lhs)
        if lhs[0] == "method":
            _, obj, name, args = lhs
            if name == "range" and len(args) == 2:
                return ("range", obj, args[0], args[1])
            if name in ("bit", "get_bit") and len(args) == 1:
                return ("index", obj, args[0])
        if lhs[0] == "addr":
            return lhs[1]
        return lhs

    def assign(self, lhs, val):
        if lhs[0] == "range":
            r = self.resolve(lhs[1])
            if r is None:
                raise HDLError("unsupported assignment target")
            key, inf, aidx, bidx = r
            if bidx is not None:
                raise HDLError("range of a single bit")
            hi, lo = self.const_int(lhs[2]), self.const_int(lhs[3])
            for cond, ek in self.targets(key, inf, aidx):
                old = self.env[ek]
                w = inf["w"]
                parts = []
                if hi < w - 1:
                    parts.append(self.slice(old, w - 1, hi + 1))
                parts.append(self.fit(val, hi - lo + 1))
                if lo > 0:
                    parts.append(self.slice(old, lo - 1, 0))
                self.store_cond(ek, cond, self.concat(parts), w)
            return
        r = self.resolve(lhs)
        if r is None:
            raise HDLError("unsupported assignment target")
        key, inf, aidx, bidx = r
        if inf.get("const"):
            raise HDLError(f"cannot assign to constant '{key.split('#')[0]}'")
        w = inf["w"]
        for cond, ek in self.targets(key, inf, aidx):
            new = val
            if bidx is not None:
                new = self.set_bit(self.env[ek], self.ev(bidx), self.bit(val), w)
            self.store_cond(ek, cond, new, w)

    def targets(self, key, inf, aidx):
        if not inf["dims"]:
            return [(self.C(1, 1), key)]
        return self.elements(key, inf, aidx)

    def store_cond(self, ek, cond, val, w):
        if cond[0] == "c":
            if cond[1]:
                self.store(ek, val, w)
            return
        self.store(ek, self.mux(cond, self.env[ek], self.fit(val, w), w), w)

    def set_bit(self, old, i, b, w):
        if i[0] == "c":
            if i[1] >= w:
                return old
            parts = []
            if i[1] < w - 1:
                parts.append(self.slice(old, w - 1, i[1] + 1))
            parts.append(b)
            if i[1] > 0:
                parts.append(self.slice(old, i[1] - 1, 0))
            return self.concat(parts)
        bits = [self.mux(self.binop("EQ", i, self.C(k, _bitlen(k))), self.slice(old, k, k), b, 1)
                for k in range(w - 1, -1, -1)]
        return self.concat(bits)

    # ------------------------------------------------------------ statements
    def run(self, s):
        k = s[0]
        if self.guard() is False and k not in ("decl",):
            return
        if k == "block":
            self.scopes.append({})
            for x in s[1]:
                self.run(x)
            self.close_scope()
        elif k == "decl":
            self.decl(s)
        elif k == "asg":
            _, lhs, op, rhs = s
            lhs = self.lvalue(lhs)
            want = None
            r = self.resolve(lhs) if lhs[0] != "range" else None
            if r is not None:
                want = r[1]["w"] if r[3] is None else 1
            elif lhs[0] == "range":
                want = abs(self.const_int(lhs[2]) - self.const_int(lhs[3])) + 1
            if op is None:
                val = self.ev(rhs, want)
            else:
                cur = self.ev(lhs)
                b = self.ev(rhs, want if op in LOWBITS and op != "SHL" else None)
                val = self.binop(op, cur, b, want)
            self.assign(lhs, val)
        elif k == "if":
            c = self.bit(self.ev(s[1]))
            self.branch(c, s[2], s[3])
        elif k == "for":
            self.loop(s[1], s[2], s[3], s[4])
        elif k == "while":
            self.loop(("nop",), s[1], ("nop",), s[2])
        elif k == "switch":
            self.switch(s)
        elif k == "break":
            if not self.loop_depth:
                raise HDLError("'break' outside a loop or switch")
            self.set_flag("$brk", 0)
        elif k == "continue":
            self.set_flag("$cont", 0)
        elif k == "return":
            if s[1] is not None:
                rw = self.vars["$ret"]["w"]
                if rw == 0:
                    raise HDLError("void function returns a value")
                self.store("$ret", self.ev(s[1], rw), rw)
            self.set_flag("$live", 0)
        elif k == "expr":
            e = s[1]
            if e[0] == "call":
                self.call(e[1], e[2])
            # a bare method call has no effect
        elif k in ("pragma", "nop"):
            pass
        else:
            raise HDLError(f"unsupported statement '{k}'")

    def close_scope(self):
        scope = self.scopes.pop()
        statics = {k for ks in self.static_keys.values() for k in ks}
        for key in scope.values():
            if key in statics or key.startswith(("arg:", "glob:")):
                continue
            inf = self.vars.get(key)
            if inf is None:
                continue
            for ek in self.all_elements(key, inf):
                self.env.pop(ek, None)

    def all_elements(self, key, inf):
        n = 1
        for d in inf["dims"]:
            n *= d
        return [key] if not inf["dims"] else [self.ekey(key, i) for i in range(n)]

    def branch(self, c, then, other):
        if c[0] == "c":
            st = then if c[1] else other
            if st is not None:
                self.run(st)
            return
        base = dict(self.env)
        self.run(then)
        e1 = self.env
        self.env = dict(base)
        if other is not None:
            self.run(other)
        e2 = self.env
        merged = {}
        for key in e1.keys() & e2.keys():
            a, b = e2[key], e1[key]
            merged[key] = a if a == b else self.mux(c, a, b, self.width_of_key(key, a, b))
        self.env = merged

    def width_of_key(self, key, a, b):
        if key in FLAGS or key.startswith("$w:"):
            return 1
        base = key.split("[", 1)[0]
        inf = self.vars.get(base)
        return inf["w"] if inf else max(self.W(a), self.W(b))

    def loop(self, init, cond, step, body):
        self.scopes.append({})
        self.run(init)
        saved_brk = self.env["$brk"]
        self.env["$brk"] = self.C(1, 1)
        self.loop_depth += 1
        n = 0
        while True:
            if self.guard() is False:
                break
            c = self.C(1, 1) if cond is None else self.bit(self.ev(cond))
            if c[0] == "c" and not c[1]:
                break
            if c[0] == "n":
                self.env["$brk"] = self.land(self.env["$brk"], c)
            n += 1
            if n > self.MAX_ITER:
                raise HDLError("loop does not terminate after full unrolling: the trip count must "
                               f"be a compile-time constant (≤ {self.MAX_ITER})")
            self.env["$cont"] = self.C(1, 1)
            self.run(body)
            self.env["$cont"] = self.C(1, 1)
            # the loop counter is updated as if no break happened (it only matters while running)
            flags = {f: self.env[f] for f in FLAGS}
            for f in FLAGS:
                self.env[f] = self.C(1, 1)
            self.run(step)
            self.env.update(flags)
        self.loop_depth -= 1
        self.env["$brk"] = saved_brk
        self.close_scope()

    def switch(self, s):
        _, sel_e, entries = s
        sel = self.ev(sel_e)
        if all(_simple_case(stmts, last=(i == len(entries) - 1)) for i, (_, stmts) in enumerate(entries)):
            chain, default = [], None
            for labels, stmts in entries:
                body = ("block", [x for x in stmts if x[0] != "break"])
                if None in labels:
                    default = body
                    continue
                m = self.C(0, 1)
                for lb in labels:
                    m = self.lor(m, self.binop("EQ", sel, self.ev(lb)))
                chain.append((m, body))
            if not chain:
                if default is not None:
                    self.run(default)
                return
            self.if_chain(chain, default)
            return
        saved_brk = self.env["$brk"]
        self.env["$brk"] = self.C(1, 1)
        self.loop_depth += 1
        any_match = self.C(0, 1)
        matches = []
        for labels, _ in entries:
            m = self.C(0, 1)
            for lb in labels:
                if lb is not None:
                    m = self.lor(m, self.binop("EQ", sel, self.ev(lb)))
            matches.append(m)
            any_match = self.lor(any_match, m)
        fall = self.C(0, 1)
        for (labels, stmts), m in zip(entries, matches):
            if None in labels:
                m = self.lor(m, self.lnot(any_match))
            enter = self.lor(fall, m)
            self.scopes.append({})
            self.branch(enter, ("block", stmts), None)
            self.close_scope()
            fall = enter
        self.loop_depth -= 1
        self.env["$brk"] = saved_brk

    def if_chain(self, chain, default):
        (c, body), rest = chain[0], chain[1:]
        if not rest:
            self.branch(c, body, default)
            return
        if c[0] == "c":
            if c[1]:
                self.run(body)
            else:
                self.if_chain(rest, default)
            return
        base = dict(self.env)
        self.run(body)
        e1 = self.env
        self.env = dict(base)
        self.if_chain(rest, default)
        e2 = self.env
        self.env = {k: (e2[k] if e2[k] == e1[k] else self.mux(c, e2[k], e1[k], self.width_of_key(k, e2[k], e1[k])))
                    for k in e1.keys() & e2.keys()}

    # ------------------------------------------------------------ declarations
    def declare(self, name, w, dims, const=False, key=None):
        key = key or self.new_key(name)
        self.vars[key] = {"w": w, "dims": list(dims), "const": const}
        self.scopes[-1][name] = key
        return key

    def init_values(self, w, dims, init):
        n = 1
        for d in dims:
            n *= d
        if init is None:
            return [self.C(0, w)] * n
        if not dims:
            if init[0] == "list":
                init = init[1][0] if init[1] else ("num", 0, None)
            return [self.fit(self.ev(init, w), w)]
        flat = []

        def walk(x):
            if x[0] == "list":
                for y in x[1]:
                    walk(y)
            else:
                flat.append(self.fit(self.ev(x, w), w))
        walk(init)
        if len(flat) > n:
            raise HDLError("too many initializers")
        return flat + [self.C(0, w)] * (n - len(flat))

    def decl(self, s):
        _, w, decls, quals = s
        static = "static" in quals and "const" not in quals
        for name, dims, init in decls:
            if static:
                keys = self.static_keys.get(id(s))
                if keys is None:
                    raise HDLError("static variables are only supported in the top function")
                key = keys[[d[0] for d in decls].index(name)]
                self.scopes[-1][name] = key
                continue
            if self.guard() is False:
                key = self.declare(name, w, dims, "const" in quals)
                for ek, v in zip(self.all_elements(key, self.vars[key]), self.init_values(w, dims, None)):
                    self.env[ek] = v
                continue
            vals = self.init_values(w, dims, init)
            key = self.declare(name, w, dims, "const" in quals)
            for ek, v in zip(self.all_elements(key, self.vars[key]), vals):
                self.env[ek] = v

    def make_register(self, key, name, w, dims, init):
        self.vars[key] = {"w": w, "dims": list(dims), "const": False}
        vals = self.init_values(w, dims, init)
        if any(v[0] != "c" for v in vals):
            raise HDLError(f"the initial value of static '{name}' must be a constant")
        for i, (ek, v) in enumerate(zip(self.all_elements(key, self.vars[key]), vals)):
            net = name if not dims else f"{name}_{i}"
            while net in self.m.nets or net in self.reserved:
                net += "_r"
            self.m.nets[net] = w
            self.env[ek] = ("n", net)
            self.statics.append((ek, net, w, v[1]))

    def find_statics(self, s):
        if isinstance(s, tuple) and s and s[0] == "decl":
            if "static" in s[3] and "const" not in s[3]:
                keys = []
                for name, dims, init in s[2]:
                    key = self.new_key(name)
                    self.make_register(key, name, s[1], dims, init)
                    keys.append(key)
                self.static_keys[id(s)] = keys
            return
        if isinstance(s, tuple):
            for x in s[1:]:
                if isinstance(x, (tuple, list)):
                    self.find_statics(x)
        elif isinstance(s, list):
            for x in s:
                if isinstance(x, (tuple, list)):
                    self.find_statics(x)

    # ------------------------------------------------------------ function calls (inlined)
    def call(self, name, args):
        f = self.p.funcs.get(name)
        if f is None:
            raise HDLError(f"unknown function '{name}' (only functions defined in the source are "
                           "supported)")
        if name == self.top:
            raise HDLError("recursive call of the top function")
        if self.depth > 32:
            raise HDLError(f"recursion is not supported ('{name}')")
        if len(args) != len(f["params"]):
            raise HDLError(f"'{name}' expects {len(f['params'])} argument(s)")
        _check_no_statics(f["body"], name)
        scope = {}
        for prm, a in zip(f["params"], args):
            if prm["kind"] in ("ptr", "ref", "array"):
                r = self.resolve(a)
                if r is None or r[2] or r[3] is not None:
                    raise HDLError(f"argument '{prm['name']}' of '{name}' must be a variable")
                scope[prm["name"]] = r[0]
            else:
                key = self.new_key(prm["name"])
                self.vars[key] = {"w": prm["width"], "dims": [], "const": False}
                self.env[key] = self.fit(self.ev(a, prm["width"]), prm["width"])
                scope[prm["name"]] = key
        saved_scopes = self.scopes
        saved_flags = {f_: self.env[f_] for f_ in FLAGS}
        saved_ret = (self.env.get("$ret"), self.vars.get("$ret"))
        saved_loop = self.loop_depth
        g = self.guard()
        self.scopes = [saved_scopes[0], scope]
        self.env["$live"] = self.C(1, 1) if g is None else g
        self.env["$brk"] = self.env["$cont"] = self.C(1, 1)
        rw = f["ret"]
        self.vars["$ret"] = {"w": rw, "dims": [], "const": False}
        self.env["$ret"] = self.C(0, max(rw, 1))
        self.loop_depth = 0
        self.depth += 1
        self.run(f["body"])
        self.depth -= 1
        result = self.env["$ret"]
        self.scopes = saved_scopes
        self.env.update(saved_flags)
        self.loop_depth = saved_loop
        if saved_ret[0] is not None:
            self.env["$ret"], self.vars["$ret"] = saved_ret
        if rw == 0:
            return self.C(0, 1)
        return result

    # ------------------------------------------------------------ top level
    def elaborate(self) -> Module:
        p, m = self.p, self.m
        f = p.funcs[self.top]
        pragmas = _interface_pragmas(f["body"], m)
        ctrl = pragmas.get("return", "ap_ctrl_hs")
        hs = ctrl == "ap_ctrl_hs"
        usage = _usage(f["body"])
        self.reserved = {"ap_clk", "ap_rst", "ap_start", "ap_done", "ap_idle", "ap_ready",
                         "ap_return"}
        for prm in f["params"]:
            self.reserved.add(prm["name"])

        # globals: constants and (non-const) registers
        self.env = {fl: self.C(1, 1) for fl in FLAGS}
        for g in p.globals:
            _, w, decls, quals = g
            for name, dims, init in decls:
                key = f"glob:{name}"
                if "const" in quals or "constexpr" in quals:
                    self.vars[key] = {"w": w, "dims": list(dims), "const": True}
                    for ek, v in zip(self.all_elements(key, self.vars[key]),
                                     self.init_values(w, dims, init)):
                        self.env[ek] = v
                else:
                    self.make_register(key, name, w, dims, init)
                self.scopes[0][name] = key

        # ports
        in_ports, out_ports = [], []
        args_scope = {}
        outputs = []   # (key, port name, width, vld port | None)
        for prm in f["params"]:
            name, w, kind = prm["name"], prm["width"], prm["kind"]
            if kind == "array":
                raise HDLError(f"array argument '{name}' (memory interface) is not supported; "
                               "pass scalars or use ap_uint<N> buses")
            if w == 0:
                raise HDLError(f"argument '{name}' has type void")
            key = f"arg:{name}"
            self.vars[key] = {"w": w, "dims": [], "const": prm["const"]}
            args_scope[name] = key
            rd, wr = usage.get(name, (False, False))
            if kind == "value" or not wr:
                if kind != "value" and prm["const"] is False and not rd:
                    m.warnings.append(f"Argument '{name}' is never used.")
                in_ports.append(Port(name, "input", w))
                m.nets[name] = w
                self.env[key] = ("n", name)
                if kind == "value" and wr:
                    pass  # local copy: writes are not visible outside
                continue
            mode = pragmas.get(name)
            if mode is None:
                mode = "ap_ovld" if rd else "ap_vld"
            if rd:
                pin, pout = f"{name}_i", f"{name}_o"
                in_ports.append(Port(pin, "input", w))
                m.nets[pin] = w
                self.env[key] = ("n", pin)
            else:
                pout = name
                self.env[key] = self.C(0, w)
            vld = f"{pout}_ap_vld" if mode in ("ap_vld", "ap_ovld") else None
            out_ports.append((pout, w, vld))
            outputs.append((key, pout, w, vld))
            self.out_keys.add(key)
            self.env[f"$w:{key}"] = self.C(0, 1)
        self.scopes.append(args_scope)
        rw = f["ret"]
        self.vars["$ret"] = {"w": rw, "dims": [], "const": False}
        self.env["$ret"] = self.C(0, max(rw, 1))

        if hs:
            m.nets["ap_start"] = 1
        self.find_statics(f["body"])
        self.run(f["body"])
        if self.p.signed_used:
            m.warnings.append("ap_int (signed) values are treated as unsigned.")

        # ----- ports in Vivado HLS order
        ports = []
        if self.statics:
            ports += [Port("ap_clk", "input", 1), Port("ap_rst", "input", 1)]
        if hs:
            ports += [Port("ap_start", "input", 1), Port("ap_done", "output", 1),
                      Port("ap_idle", "output", 1), Port("ap_ready", "output", 1)]
        order = {prm["name"]: i for i, prm in enumerate(f["params"])}

        def arg_of(port_name):
            for prm in f["params"]:
                if port_name in (prm["name"], f"{prm['name']}_i", f"{prm['name']}_o"):
                    return order[prm["name"]]
            return 0
        arg_ports = [(arg_of(p.name), 0, p) for p in in_ports]
        for pout, w, vld in out_ports:
            arg_ports.append((arg_of(pout), 1, Port(pout, "output", w)))
            if vld:
                arg_ports.append((arg_of(pout), 2, Port(vld, "output", 1)))
        ports += [p for _, _, p in sorted(arg_ports, key=lambda x: (x[0], x[1]))]
        if rw:
            ports.append(Port("ap_return", "output", rw))
        m.ports = ports
        for p_ in ports:
            m.nets[p_.name] = p_.width

        start = ("n", "ap_start") if hs else self.C(1, 1)
        for key, pout, w, vld in outputs:
            self.drive(self.fit(self.env[key], w), pout)
            if vld:
                self.drive(self.land(start, self.env[f"$w:{key}"]), vld)
        if rw:
            self.drive(self.fit(self.env["$ret"], rw), "ap_return")
        if hs:
            self.drive(start, "ap_done")
            self.drive(start, "ap_ready")
            self.drive(self.C(1, 1), "ap_idle")
        live = self.live_statics()
        for ek, q, w, init in self.statics:
            if q not in live:
                continue
            d = self.fit(self.env[ek], w)
            inputs = {"CLK": "ap_clk", "RST": "ap_rst"}
            inputs["D"] = self.net(d) if d != ("n", q) else q
            if hs:
                inputs["EN"] = "ap_start"
            self.b.cell("DFF", inputs, w, q, {"edge": "pos", "reset": "sync", "rst_active": 1,
                                              "rst_value": init},
                        name=f"{q}_reg")
        return m

    def live_statics(self) -> set[str]:
        """Registers whose value can reach an output (others are removed, as Vivado HLS does)."""
        nexts = {q: self.net(self.fit(self.env[ek], w)) for ek, q, w, _ in self.statics}
        drivers = self.m.drivers()
        seen: set[str] = set()
        stack = [p.name for p in self.m.ports if p.direction == "output"]
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            if n in nexts:
                stack.append(nexts[n])
            d = drivers.get(n)
            if d:
                stack.extend(d[0].inputs.values())
        return {q for q in nexts if q in seen}

    def drive(self, v, port):
        if v[0] == "c":
            self.b.const(v[1], v[2], out=port)
        else:
            self.b.cell("BUF", {"A": v[1]}, self.W(v), port)


def _has_break(s) -> bool:
    """True if `s` contains a break that leaves the enclosing switch (not one of an inner loop)."""
    if not isinstance(s, tuple) or not s:
        return False
    if s[0] == "break":
        return True
    if s[0] in ("for", "while", "switch"):
        return False
    if s[0] == "block":
        return any(_has_break(x) for x in s[1])
    if s[0] == "if":
        return _has_break(s[2]) or _has_break(s[3])
    return False


def _simple_case(stmts, last) -> bool:
    """A case body that ends with break (or is the last one) and has no other break."""
    body = list(stmts)
    if body and body[-1][0] == "break":
        body = body[:-1]
    elif not last and not (body and body[-1][0] == "return"):
        return False
    return not any(_has_break(x) for x in body)


def _check_no_statics(s, fname):
    if isinstance(s, tuple) and s:
        if s[0] == "decl" and "static" in s[3] and "const" not in s[3]:
            raise HDLError(f"static variables are only supported in the top function ('{fname}')")
        for x in s[1:]:
            if isinstance(x, (tuple, list)):
                _check_no_statics(x, fname)
    elif isinstance(s, list):
        for x in s:
            if isinstance(x, (tuple, list)):
                _check_no_statics(x, fname)


def _interface_pragmas(body, m: Module) -> dict[str, str]:
    """port -> protocol from '#pragma HLS INTERFACE' lines of the top function."""
    out: dict[str, str] = {}
    unknown = set()

    def walk(s):
        if isinstance(s, tuple) and s:
            if s[0] == "pragma":
                text = s[1]
                mm = re.match(r"#\s*pragma\s+HLS\s+(\w+)\s*(.*)", text, re.I)
                if not mm or mm.group(1).lower() != "interface":
                    return
                rest = mm.group(2)
                port = re.search(r"\bport\s*=\s*(\w+)", rest, re.I)
                mode = re.search(r"\bmode\s*=\s*(\w+)", rest, re.I)
                if mode:
                    proto = mode.group(1).lower()
                else:
                    words = [w for w in re.findall(r"[\w]+(?:\s*=\s*\w+)?", rest) if "=" not in w]
                    proto = words[0].lower() if words else ""
                if not port:
                    return
                pname = port.group(1)
                if proto not in PORT_MODES:
                    unknown.add(proto)
                    proto = "ap_none" if pname != "return" else "ap_ctrl_hs"
                out[pname] = proto
                return
            for x in s[1:]:
                if isinstance(x, (tuple, list)):
                    walk(x)
        elif isinstance(s, list):
            for x in s:
                if isinstance(x, (tuple, list)):
                    walk(x)
    walk(body)
    for u in sorted(unknown):
        m.warnings.append(f"Interface protocol '{u}' is not supported; ap_none / ap_ctrl_hs "
                          "is used instead.")
    return out


def _usage(body) -> dict[str, tuple[bool, bool]]:
    """name -> (read, written) for every variable name referenced in the body."""
    res: dict[str, list[bool]] = {}

    def mark(name, r=False, w=False):
        e = res.setdefault(name, [False, False])
        e[0] |= r
        e[1] |= w

    def base(e):
        while e[0] in ("index", "range", "addr", "method"):
            e = e[1]
        return e[1] if e[0] in ("var", "call") else None

    def rd(e):
        if isinstance(e, tuple) and e:
            if e[0] == "var":
                mark(e[1], r=True)
                return
            if e[0] == "call":
                for a in e[2]:
                    n = base(a) if isinstance(a, tuple) and a and a[0] in ("var", "addr") else None
                    if n:
                        mark(n, r=True, w=True)   # may be passed by reference
                    else:
                        rd(a)
                return
            for x in e[1:]:
                if isinstance(x, (tuple, list)):
                    rd(x)
        elif isinstance(e, list):
            for x in e:
                rd(x)

    def walk(s):
        if not isinstance(s, tuple) or not s:
            if isinstance(s, list):
                for x in s:
                    walk(x)
            return
        k = s[0]
        if k == "asg":
            _, lhs, op, rhs = s
            n = base(lhs)
            if n:
                partial = lhs[0] != "var"
                if lhs[0] == "call":
                    for a in lhs[2]:
                        rd(a)
                mark(n, r=op is not None or partial, w=True)
            idx = lhs
            if lhs[0] == "method":
                rd(lhs[3])
                partial = True
                mark(n, r=True, w=True) if n else None
                idx = lhs[1]
            while idx[0] in ("index", "range"):
                for x in idx[2:]:
                    rd(x)
                idx = idx[1]
            rd(rhs)
        elif k == "decl":
            for _, _, init in s[2]:
                if init is not None:
                    rd(init)
        elif k in ("if", "while", "switch", "return", "expr"):
            rd(s[1]) if len(s) > 1 and s[1] is not None else None
            for x in s[2:]:
                if k == "switch":
                    for labels, stmts in x:
                        for st in stmts:
                            walk(st)
                else:
                    walk(x)
        elif k == "for":
            walk(s[1])
            if s[2] is not None:
                rd(s[2])
            walk(s[3])
            walk(s[4])
        elif k == "block":
            for x in s[1]:
                walk(x)
    walk(body)
    return {k: (v[0], v[1]) for k, v in res.items()}


def find_top(p: CParser) -> str:
    if not p.funcs:
        raise HDLError("No function definition found in the HLS C++ source.")
    for name, f in p.funcs.items():
        if any(re.search(r"\bHLS\s+TOP\b", s[1], re.I) for s in f["body"][1] if s[0] == "pragma"):
            return name
    called = set()

    def walk(x):
        if isinstance(x, tuple) and x:
            if x[0] == "call":
                called.add(x[1])
            for y in x[1:]:
                if isinstance(y, (tuple, list)):
                    walk(y)
        elif isinstance(x, list):
            for y in x:
                walk(y)
    for f in p.funcs.values():
        walk(f["body"])
    roots = [n for n in p.funcs if n not in called]
    with_iface = [n for n in roots if any(
        s[0] == "pragma" and re.search(r"\bINTERFACE\b", s[1], re.I) for s in p.funcs[n]["body"][1])]
    return (with_iface or roots or list(p.funcs))[-1]


def parse_hls(src: str, top: str | None = None) -> list[Module]:
    p = CParser(src).parse()
    top = top or find_top(p)
    if top not in p.funcs:
        raise HDLError(f"top function '{top}' not found")
    return [Elab(p, top).elaborate()]
