"""Turns language-neutral expression / statement ASTs into IR cells.

Expression AST (tuples):
    ('id', name)                ('const', value, width|None)
    ('others', bit)             ('slice', base, msb, lsb)
    ('index', base, idx)        ('un', op, a)
    ('bin', op, a, b)           ('mux', sel, when0, when1)
    ('concat', [msb..lsb])      ('repl', n, a)

Statement AST:
    ('block', [stmts])          ('asg', lhs, rhs, blocking)
    ('if', cond, then, else)    ('case', sel, [(labels|None, stmt)])
    ('nop',)
"""
from __future__ import annotations

from .ir import Cell, Module

UN_TO_CELL = {"RAND": "RAND", "ROR": "ROR", "RXOR": "RXOR"}
NARY = {"AND", "OR", "XOR"}
INVERT = {"AND": "NAND", "OR": "NOR", "XOR": "XNOR"}


class HDLError(Exception):
    pass


# ------------------------------------------------------------ const eval
def eval_const(e, params: dict[str, int]) -> int:
    k = e[0]
    if k == "const":
        return e[1]
    if k == "id":
        if e[1] in params:
            return params[e[1]]
        raise HDLError(f"'{e[1]}' is not a constant")
    if k == "un":
        a = eval_const(e[2], params)
        return {"NEG": -a, "NOT": ~a, "LNOT": int(not a), "POS": a}.get(e[1], a)
    if k == "bin":
        a, b = eval_const(e[2], params), eval_const(e[3], params)
        op = e[1]
        ops = {
            "ADD": lambda: a + b, "SUB": lambda: a - b, "MUL": lambda: a * b,
            "DIV": lambda: a // b if b else 0, "MOD": lambda: a % b if b else 0,
            "POW": lambda: a ** b, "SHL": lambda: a << b, "SHR": lambda: a >> b,
            "AND": lambda: a & b, "OR": lambda: a | b, "XOR": lambda: a ^ b,
            "EQ": lambda: int(a == b), "NE": lambda: int(a != b),
            "LT": lambda: int(a < b), "LE": lambda: int(a <= b),
            "GT": lambda: int(a > b), "GE": lambda: int(a >= b),
            "LAND": lambda: int(bool(a and b)), "LOR": lambda: int(bool(a or b)),
        }
        if op in ops:
            return ops[op]()
    if k == "mux":
        return eval_const(e[3] if eval_const(e[1], params) else e[2], params)
    if k == "call" and e[1] == "clog2":
        v = eval_const(e[2], params)
        return max(0, (v - 1).bit_length())
    raise HDLError("expression is not constant")


def refs(e, name: str) -> bool:
    if isinstance(e, tuple):
        if e[0] == "id":
            return e[1] == name
        return any(refs(x, name) for x in e[1:])
    if isinstance(e, list):
        return any(refs(x, name) for x in e)
    return False


def subst(e, env: dict, names: set):
    if not names:
        return e
    if isinstance(e, tuple):
        if e[0] == "id":
            return env[e[1]] if e[1] in names and e[1] in env else e
        return tuple(subst(x, env, names) for x in e)
    if isinstance(e, list):
        return [subst(x, env, names) for x in e]
    return e


# ------------------------------------------------------------ builder
class Builder:
    def __init__(self, module: Module, params: dict[str, int] | None = None):
        self.m = module
        self.params = params if params is not None else {}  # shared with the parser
        self._k = 0
        self._memo: dict[str, str] = {}

    # -- bookkeeping
    def warn(self, msg: str) -> None:
        if msg not in self.m.warnings:
            self.m.warnings.append(msg)

    def _id(self) -> int:
        self._k += 1
        return self._k

    def new_net(self, width: int, hint: str | None = None) -> str:
        n = f"_n{self._id()}"
        if hint:
            n = f"_{hint}"
            while n in self.m.nets:
                n = f"_{hint}_{self._id()}"
        self.m.nets[n] = max(1, width)
        return n

    def declare(self, name: str, width: int) -> None:
        self.m.nets[name] = max(1, width)

    def width(self, net: str) -> int:
        if net not in self.m.nets:
            self.m.nets[net] = 1  # implicit net
        return self.m.nets[net]

    def cell(self, ctype, inputs, width, out=None, params=None, name=None) -> str:
        if out is None:
            out = self.new_net(width)
        elif out not in self.m.nets:
            self.m.nets[out] = width
        pin = "Q" if ctype == "DFF" else "Y"
        self.m.cells.append(Cell(name or f"_{ctype.lower()}{self._id()}", ctype,
                                 dict(inputs), {pin: out}, dict(params or {})))
        return out

    def rename(self, old: str, new: str) -> str:
        for c in self.m.cells:
            for pins in (c.inputs, c.outputs):
                for k, v in pins.items():
                    if v == old:
                        pins[k] = new
        self.m.nets[new] = self.m.nets.pop(old, 1)
        self._memo = {k: (new if v == old else v) for k, v in self._memo.items()}
        return new

    def drive(self, src: str, out: str) -> str:
        if src != out:
            self.cell("BUF", {"A": src}, self.width(out), out)
        return out

    # -- expressions
    def synth(self, e, out: str | None = None, hint: int | None = None) -> str:
        if out is not None:
            hint = self.width(out)
            net = self._synth(e, out, hint)
            return self.drive(net, out)
        key = repr((e, hint))
        if key in self._memo:
            return self._memo[key]
        net = self._synth(e, None, hint)
        self._memo[key] = net
        return net

    def bit(self, e) -> str:
        """Synthesize e and reduce it to a single bit (truth value)."""
        n = self.synth(e)
        if self.width(n) > 1:
            n = self.cell("ROR", {"A": n}, 1)
        return n

    def const(self, value: int, width: int, out=None) -> str:
        width = max(1, width)
        value &= (1 << width) - 1
        return self.cell("CONST", {}, width, out, {"value": value, "width": width})

    def _gather(self, e, op):
        if e[0] == "bin" and e[1] == op:
            return self._gather(e[2], op) + self._gather(e[3], op)
        return [e]

    def _synth(self, e, out, hint):
        k = e[0]
        if k == "id":
            name = e[1]
            if name in self.params and name not in self.m.nets:
                v = self.params[name]
                return self.const(v, hint or max(1, v.bit_length()), out)
            self.width(name)
            return name
        if k == "const":
            w = e[2] or hint or max(1, e[1].bit_length())
            return self.const(e[1], w, out)
        if k == "others":
            w = hint or 1
            return self.const(((1 << w) - 1) if e[1] else 0, w, out)
        if k == "slice":
            base = self.synth(e[1])
            msb, lsb = e[2], e[3]
            if lsb == 0 and msb == self.width(base) - 1:
                return base
            return self.cell("SLICE", {"A": base}, abs(msb - lsb) + 1, out, {"msb": msb, "lsb": lsb})
        if k == "index":
            try:
                i = eval_const(e[2], self.params)
                return self._synth(("slice", e[1], i, i), out, hint)
            except HDLError:
                base, idx = self.synth(e[1]), self.synth(e[2])
                return self.cell("INDEX", {"A": base, "I": idx}, 1, out)
        if k == "concat":
            items = [self.synth(x) for x in e[1]]
            if len(items) == 1:
                return items[0]
            return self.cell("CONCAT", {f"I{i}": n for i, n in enumerate(items)},
                             sum(self.width(n) for n in items), out)
        if k == "repl":
            n = eval_const(e[1], self.params)
            return self._synth(("concat", [e[2]] * n), out, hint)
        if k == "mux":
            c0, c1 = e[2], e[3]
            if (hint in (None, 1) and c0[0] == "const" and c1[0] == "const"
                    and (c0[2] or 1) == 1 and (c1[2] or 1) == 1 and {c0[1], c1[1]} == {0, 1}):
                s = self.bit(e[1])
                if c1[1] == 1:
                    return self.drive(s, out) if out else s
                return self.cell("NOT", {"A": s}, 1, out)
            s = self.bit(e[1])
            a, b = self.synth(e[2], hint=hint), self.synth(e[3], hint=hint)
            if a == b:
                return a
            w = hint or max(self.width(a), self.width(b))
            return self.cell("MUX", {"S": s, "A": a, "B": b}, w, out)
        if k == "un":
            return self._unary(e[1], e[2], out, hint)
        if k == "bin":
            return self._binary(e, out, hint)
        if k == "call":
            self.warn(f"Function '{e[1]}' is not supported; argument passed through.")
            return self._synth(e[2], out, hint) if len(e) > 2 else self.const(0, 1, out)
        raise HDLError(f"cannot synthesize {k}")

    def _unary(self, op, a, out, hint):
        if op == "POS":
            return self._synth(a, out, hint)
        if op == "NOT":
            if a[0] == "bin" and a[1] in NARY:
                ops = [self.synth(x, hint=hint) for x in self._gather(a, a[1])]
                return self._gate(INVERT[a[1]], ops, out, hint)
            n = self.synth(a, hint=hint)
            return self.cell("NOT", {"A": n}, hint or self.width(n), out)
        if op == "NEG":
            n = self.synth(a, hint=hint)
            w = hint or self.width(n)
            return self.cell("SUB", {"A": self.const(0, w), "B": n}, w, out)
        if op == "LNOT":
            return self.cell("NOT", {"A": self.bit(a)}, 1, out)
        if op in UN_TO_CELL:
            return self.cell(op, {"A": self.synth(a)}, 1, out)
        if op in ("RNAND", "RNOR", "RXNOR"):
            r = self.cell("R" + op[2:], {"A": self.synth(a)}, 1)
            return self.cell("NOT", {"A": r}, 1, out)
        raise HDLError(f"unsupported unary operator {op}")

    def _gate(self, ctype, nets, out, hint):
        w = hint or max(self.width(n) for n in nets)
        return self.cell(ctype, {f"A{i}": n for i, n in enumerate(nets)}, w, out)

    def _operands(self, a, b, hint):
        """Synthesize two operands; size unsized constants after the other side."""
        if a[0] == "const" and a[2] is None and b[0] != "const":
            nb = self.synth(b, hint=hint)
            return self.synth(a, hint=max(self.width(nb), hint or 0) if hint else self.width(nb)), nb
        na = self.synth(a, hint=hint)
        if b[0] in ("const", "others") and (b[0] == "others" or b[2] is None):
            nb = self.synth(b, hint=self.width(na))
        else:
            nb = self.synth(b, hint=hint)
        return na, nb

    def _binary(self, e, out, hint):
        op = e[1]
        if op in NARY:
            terms = self._gather(e, op)
            nets = [self.synth(t, hint=hint) for t in terms if t[0] not in ("const", "others")]
            consts = [t for t in terms if t[0] in ("const", "others")]
            w = hint or max([self.width(n) for n in nets] or [1])
            nets += [self.synth(c, hint=w) for c in consts]
            if len(nets) == 1:
                return self.drive(nets[0], out) if out else nets[0]
            return self._gate(op, nets, out, hint)
        if op in ("LAND", "LOR"):
            terms = self._gather(e, op)
            nets = [self.bit(t) for t in terms]
            return self._gate("AND" if op == "LAND" else "OR", nets, out, 1)
        if op in ("XNOR", "NAND", "NOR"):
            na, nb = self._operands(e[2], e[3], hint)
            return self._gate(op, [na, nb], out, hint)
        if op in ("EQ", "NE", "LT", "LE", "GT", "GE"):
            na, nb = self._operands(e[2], e[3], None)
            # 1-bit compare against a constant simplifies to a wire / inverter
            if op in ("EQ", "NE") and self.width(na) == 1 and e[3][0] == "const":
                v = e[3][1] & 1
                if (v == 1) == (op == "EQ"):
                    return self.drive(na, out) if out else na
                return self.cell("NOT", {"A": na}, 1, out)
            return self.cell(op, {"A": na, "B": nb}, 1, out)
        if op in ("ADD", "SUB", "MUL", "DIV", "MOD", "SHL", "SHR"):
            if op in ("SHL", "SHR"):
                na = self.synth(e[2], hint=hint)
                nb = self.synth(e[3])
                w = hint or self.width(na)
            else:
                na, nb = self._operands(e[2], e[3], hint)
                w = hint or (self.width(na) + self.width(nb) if op == "MUL"
                             else max(self.width(na), self.width(nb)))
            return self.cell(op, {"A": na, "B": nb}, w, out)
        if op == "POW":
            try:
                return self.const(eval_const(e, self.params), hint or 32, out)
            except HDLError:
                raise HDLError("'**' is only supported on constants")
        raise HDLError(f"unsupported operator {op}")

    # -- statements (always blocks / processes)
    def execute(self, stmt, env: dict | None = None, visible: set | None = None):
        """Symbolically execute a statement; returns (env, visible)
        where env maps each assigned variable to its next-value expression."""
        env = dict(env or {})
        visible = set(visible or ())
        self._exec(stmt, env, visible)
        return env, visible

    def _exec(self, s, env, visible):
        k = s[0]
        if k == "block":
            for x in s[1]:
                self._exec(x, env, visible)
        elif k == "asg":
            self._assign(s[1], subst(s[2], env, visible), env, visible, s[3])
        elif k == "if":
            cond = subst(s[1], env, visible)
            e1, v1 = self.execute(s[2], env, visible)
            e2, v2 = self.execute(s[3], env, visible) if s[3] else (dict(env), set(visible))
            for var in set(e1) | set(e2):
                cur = env.get(var, ("id", var))
                a, b = e2.get(var, cur), e1.get(var, cur)
                env[var] = a if a == b else ("mux", cond, a, b)
            visible |= v1 | v2
        elif k == "case":
            self._exec(self._case_to_if(subst(s[1], env, visible), s[2]), env, visible)
        elif k == "nop":
            pass
        else:
            raise HDLError(f"unsupported statement {k}")

    @staticmethod
    def _case_to_if(sel, items):
        default = None
        chain = []
        for labels, body in items:
            if labels is None:
                default = body
            else:
                cond = None
                for lb in labels:
                    c = ("bin", "EQ", sel, lb)
                    cond = c if cond is None else ("bin", "LOR", cond, c)
                chain.append((cond, body))
        result = default
        for cond, body in reversed(chain):
            result = ("if", cond, body, result)
        return result or ("nop",)

    def _lhs_width(self, lhs) -> int:
        if lhs[0] == "id":
            return self.width(lhs[1])
        if lhs[0] == "slice":
            return abs(lhs[2] - lhs[3]) + 1
        if lhs[0] == "index":
            return 1
        if lhs[0] == "concat":
            return sum(self._lhs_width(x) for x in lhs[1])
        raise HDLError("unsupported assignment target")

    def _assign(self, lhs, rhs, env, visible, blocking):
        k = lhs[0]
        if k == "id":
            name = lhs[1]
            if rhs[0] == "others":
                rhs = ("const", ((1 << self.width(name)) - 1) if rhs[1] else 0, self.width(name))
            env[name] = rhs
            if blocking:
                visible.add(name)
        elif k in ("slice", "index"):
            if lhs[1][0] != "id":
                raise HDLError("unsupported assignment target")
            name = lhs[1][1]
            if k == "index":
                i = eval_const(lhs[2], self.params)
                msb = lsb = i
            else:
                msb, lsb = max(lhs[2], lhs[3]), min(lhs[2], lhs[3])
            w = self.width(name)
            cur = env.get(name, ("id", name))
            if rhs[0] == "const" and rhs[2] is None:
                rhs = ("const", rhs[1], msb - lsb + 1)
            parts = []
            if msb < w - 1:
                parts.append(("slice", cur, w - 1, msb + 1))
            parts.append(rhs)
            if lsb > 0:
                parts.append(("slice", cur, lsb - 1, 0))
            self._assign(("id", name), ("concat", parts) if len(parts) > 1 else rhs,
                         env, visible, blocking)
        elif k == "concat":
            total = self._lhs_width(lhs)
            tmp = self.synth(rhs, hint=total)
            pos = total
            for part in lhs[1]:
                pw = self._lhs_width(part)
                pos -= pw
                self._assign(part, ("slice", ("id", tmp), pos + pw - 1, pos), env, visible, blocking)
        else:
            raise HDLError("unsupported assignment target")

    # -- high level constructs
    def comb_block(self, stmt) -> None:
        env, _ = self.execute(stmt)
        for var, expr in env.items():
            if refs(expr, var):
                self.warn(f"Latch inferred for '{var}' (not assigned in every branch).")
            self.synth(expr, out=var)

    def seq_block(self, stmt, clk: str, edge: str = "pos",
                  rst: str | None = None, rst_active: int = 1,
                  rst_stmt=None) -> None:
        env, _ = self.execute(stmt)
        rst_vals: dict[str, int] = {}
        if rst_stmt is not None:
            renv, _ = self.execute(rst_stmt)
            for var, ex in renv.items():
                try:
                    rst_vals[var] = eval_const(ex, self.params)
                except HDLError:
                    self.warn(f"Non-constant reset value for '{var}' replaced by 0.")
                    rst_vals[var] = 0
                env.setdefault(var, ("id", var))
        for var, expr in env.items():
            en = None
            if expr[0] == "mux" and expr[2] == ("id", var):
                en, expr = expr[1], expr[3]
            elif expr[0] == "mux" and expr[3] == ("id", var):
                en, expr = ("un", "LNOT", expr[1]), expr[2]
            inputs = {"CLK": clk}
            if expr != ("id", var):
                d = self.synth(expr, hint=self.width(var))
                if d.startswith("_n") and d in self.m.drivers():
                    d = self.rename(d, self.new_net(self.width(var), hint=f"{var}_next"))
                inputs["D"] = d
            else:
                inputs["D"] = var
            if en is not None:
                inputs["EN"] = self.bit(en)
            params = {"edge": edge}
            if rst is not None and var in rst_vals:
                inputs["RST"] = rst
                params.update(reset="async", rst_active=rst_active, rst_value=rst_vals[var])
            name = f"{var}_reg"
            if any(c.name == name for c in self.m.cells):
                name = f"_{var}_reg{self._id()}"
            self.cell("DFF", inputs, self.width(var), var, params, name=name)
