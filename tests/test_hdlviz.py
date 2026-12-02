"""Tests: parsing, code generation, round-trip equivalence (via a tiny netlist simulator)."""
import random

import pytest

from hdlviz import HDLError, detect_language, parse_hdl
from hdlviz.codegen import to_verilog, to_vhdl
from hdlviz.editor import from_module, to_module
from hdlviz.examples import HLS, VERILOG, VHDL
from hdlviz.hls_codegen import to_hls
from hdlviz.ir import Module
from hdlviz.render import to_dot

ALL = ([("Verilog", k, v) for k, v in VERILOG.items()] + [("VHDL", k, v) for k, v in VHDL.items()]
       + [("HLS", k, v) for k, v in HLS.items()])


# ------------------------------------------------------------------ simulator
def _mask(w):
    return (1 << w) - 1


def _eval_cell(m: Module, c, val):
    t = c.type
    W = m.width(next(iter(c.outputs.values())))
    g = lambda p: val.get(c.inputs[p], 0)  # noqa: E731
    ordered = [c.inputs[k] for k in sorted(c.inputs, key=lambda k: int(k[1:]) if k[1:].isdigit() else 0)]
    if t in ("AND", "OR", "XOR", "NAND", "NOR", "XNOR"):
        r = {"AND": _mask(W), "NAND": _mask(W)}.get(t, 0)
        for n in ordered:
            v = val.get(n, 0)
            r = r & v if t in ("AND", "NAND") else (r | v if t in ("OR", "NOR") else r ^ v)
        return (~r if t in ("NAND", "NOR", "XNOR") else r) & _mask(W)
    if t == "NOT":
        return ~g("A") & _mask(W)
    if t == "BUF":
        return g("A") & _mask(W)
    if t == "RAND":
        return int(g("A") == _mask(m.width(c.inputs["A"])))
    if t == "ROR":
        return int(g("A") != 0)
    if t == "RXOR":
        return bin(g("A")).count("1") & 1
    a = g("A") if "A" in c.inputs else 0
    b = g("B") if "B" in c.inputs else 0
    ops = {"ADD": a + b, "SUB": a - b, "MUL": a * b, "DIV": a // b if b else 0,
           "MOD": a % b if b else 0, "SHL": a << b if b < 64 else 0, "SHR": a >> b,
           "EQ": int(a == b), "NE": int(a != b), "LT": int(a < b), "LE": int(a <= b),
           "GT": int(a > b), "GE": int(a >= b)}
    if t in ops:
        return ops[t] & _mask(W)
    if t == "MUX":
        return (b if g("S") & 1 else a) & _mask(W)
    if t == "CONST":
        return c.params["value"] & _mask(W)
    if t == "CONCAT":
        r = 0
        for n in ordered:
            r = (r << m.width(n)) | (val.get(n, 0) & _mask(m.width(n)))
        return r & _mask(W)
    if t == "SLICE":
        lo, hi = min(c.params["msb"], c.params["lsb"]), max(c.params["msb"], c.params["lsb"])
        return (a >> lo) & _mask(hi - lo + 1)
    if t == "INDEX":
        return (a >> g("I")) & 1
    raise AssertionError(t)


def simulate(m: Module, vectors):
    regs = {next(iter(c.outputs.values())): 0 for c in m.cells if c.type == "DFF"}
    trace = []
    for vec in vectors:
        val = dict(vec)
        val.update(regs)
        for _ in range(len(m.cells) + 2):
            for c in m.cells:
                if c.type in ("DFF", "INST"):
                    continue
                val[next(iter(c.outputs.values()))] = _eval_cell(m, c, val)
        trace.append({p.name: val.get(p.name, 0) for p in m.ports if p.direction == "output"})
        nxt = {}
        for c in m.cells:
            if c.type != "DFF":
                continue
            q = next(iter(c.outputs.values()))
            v = regs[q]
            p = c.params
            if "RST" in c.inputs and (val.get(c.inputs["RST"], 0) & 1) == int(p.get("rst_active", 1)):
                v = p.get("rst_value", 0)
            elif "EN" not in c.inputs or val.get(c.inputs["EN"], 0) & 1:
                v = val.get(c.inputs["D"], 0)
            nxt[q] = v & _mask(m.width(q))
        regs.update(nxt)
    return trace


def random_vectors(m: Module, n=60, seed=1):
    rnd = random.Random(seed)
    ins = [p for p in m.ports if p.direction == "input"]
    vecs = []
    for i in range(n):
        v = {p.name: rnd.getrandbits(p.width) for p in ins}
        for p in ins:  # keep resets mostly inactive so state is exercised
            if "rst" in p.name.lower():
                v[p.name] = (1 if i < 2 else (0 if rnd.random() < 0.9 else 1)) ^ ("_n" in p.name)
        vecs.append(v)
    return vecs


def flat(mods):
    return [m for m in mods if not any(c.type == "INST" for c in m.cells)]


# ------------------------------------------------------------------ tests
@pytest.mark.parametrize("lang,name,src", ALL, ids=[f"{a}:{b}" for a, b, _ in ALL])
def test_examples_parse_without_warnings(lang, name, src):
    assert detect_language(src) == lang
    mods = parse_hdl(src)
    assert mods
    for m in mods:
        assert not m.warnings, m.warnings
        assert "<FONT POINT-SIZE=\"9\" COLOR=\"#52525B\"></FONT>" not in to_dot(m)


@pytest.mark.parametrize("lang,name,src", ALL, ids=[f"{a}:{b}" for a, b, _ in ALL])
@pytest.mark.parametrize("target", ["Verilog", "VHDL"])
def test_translation_is_equivalent(lang, name, src, target):
    mods = parse_hdl(src)
    gen = to_verilog(mods) if target == "Verilog" else to_vhdl(mods)
    back = {m.name.lower(): m for m in parse_hdl(gen, target)}
    for m in flat(mods):
        m2 = back[m.name.lower()]
        vecs = random_vectors(m)
        if target == "VHDL":  # VHDL is case-insensitive: names come back lowercase
            vecs = [{k.lower(): v for k, v in vec.items()} for vec in vecs]
        t1 = simulate(m, random_vectors(m))
        t2 = simulate(m2, vecs)
        t1 = [{k.lower(): v for k, v in x.items()} for x in t1]
        assert t1 == t2, f"{name} -> {target}\n{gen}"


@pytest.mark.parametrize("lang,name,src", ALL, ids=[f"{a}:{b}" for a, b, _ in ALL])
def test_editor_roundtrip_is_equivalent(lang, name, src):
    for m in flat(parse_hdl(src)):
        comps, wires, _ = from_module(m)
        m2 = to_module(m.name, comps, wires)
        assert not m2.warnings, m2.warnings
        assert simulate(m, random_vectors(m)) == simulate(m2, random_vectors(m))


def test_counter_register_inference():
    m = parse_hdl(VERILOG["4-bit counter (async reset, enable)"])[0]
    dff = [c for c in m.cells if c.type == "DFF"]
    assert len(dff) == 1
    assert dff[0].params == {"edge": "pos", "reset": "async", "rst_active": 0, "rst_value": 0}
    assert set(dff[0].inputs) == {"D", "CLK", "EN", "RST"}
    v = to_verilog(m)
    assert "always @(posedge clk or negedge rst_n)" in v
    h = to_vhdl(m)
    assert "if rst_n = '0' then" in h and "elsif rising_edge(clk) then" in h


def test_drawn_schematic_to_hdl():
    comps = {
        "a": {"kind": "IN", "name": "a", "width": 4},
        "b": {"kind": "IN", "name": "b", "width": 4},
        "s": {"kind": "IN", "name": "sel"},
        "add": {"kind": "ADD", "name": "add1"},
        "mux": {"kind": "MUX", "name": "m1"},
        "y": {"kind": "OUT", "name": "y", "width": 4},
    }
    wires = [("a", "out", "add", "A"), ("b", "out", "add", "B"),
             ("s", "out", "mux", "S"), ("a", "out", "mux", "A"), ("add", "Y", "mux", "B"),
             ("mux", "Y", "y", "in")]
    m = to_module("demo", comps, wires)
    assert not m.warnings
    v = to_verilog(m)
    assert "assign y = sel ? (a + b) : a;" in v
    h = to_vhdl(m)
    assert "y <= std_logic_vector(unsigned(a) + unsigned(b)) when sel = '1' else a;" in h
    # generated code parses back to an equivalent circuit
    for gen, lang in ((v, "Verilog"), (h, "VHDL")):
        m2 = parse_hdl(gen, lang)[0]
        vecs = random_vectors(m)
        assert simulate(m, vecs) == simulate(m2, vecs)


def test_unconnected_pin_warning():
    comps = {"a": {"kind": "IN", "name": "a"}, "g": {"kind": "AND", "name": "g1", "n_inputs": 2},
             "y": {"kind": "OUT", "name": "y"}}
    m = to_module("t", comps, [("a", "out", "g", "A0"), ("g", "Y", "y", "in")])
    assert any("unconnected" in w for w in m.warnings)


def test_syntax_error_reports_line():
    with pytest.raises(HDLError, match="line"):
        parse_hdl("module m(input a, output y);\n assign y = a &;\nendmodule")


def test_verilog_features():
    src = """
    `define W 8
    module f #(parameter N = 2) (input [`W-1:0] a, input [1:0] s, input clk,
                                 output [`W-1:0] y, output [3:0] z, output p);
      wire [`W-1:0] t = {a[3:0], a[7:4]};
      assign y = s[0] ? ~t : {2{a[3:0]}};
      assign z[3:2] = a[1:0];
      assign z[1:0] = 2'b10;
      assign p = ^a;
    endmodule"""
    m = parse_hdl(src)[0]
    assert not m.warnings
    tr = simulate(m, [{"a": 0x5A, "s": 1, "clk": 0}, {"a": 0x5A, "s": 0, "clk": 0}])
    assert tr[0] == {"y": (~0xA5) & 0xFF, "z": 0b1010, "p": 0}
    assert tr[1]["y"] == 0xAA


def test_vhdl_features():
    src = """
    library ieee; use ieee.std_logic_1164.all; use ieee.numeric_std.all;
    entity f is port (a, b : in std_logic_vector(3 downto 0); c : in std_logic;
                      y : out std_logic_vector(7 downto 0); z : out std_logic); end f;
    architecture rtl of f is
      signal t : std_logic_vector(3 downto 0);
    begin
      t <= a when c = '1' else b;
      y <= t & (a xor b);
      z <= '1' when unsigned(a) > unsigned(b) else '0';
    end rtl;"""
    m = parse_hdl(src)[0]
    assert not m.warnings
    tr = simulate(m, [{"a": 9, "b": 3, "c": 1}, {"a": 2, "b": 3, "c": 0}])
    assert tr[0] == {"y": (9 << 4) | (9 ^ 3), "z": 1}
    assert tr[1] == {"y": (3 << 4) | (2 ^ 3), "z": 0}


def test_drawn_counter_infers_bus_width():
    comps = {
        "clk": {"kind": "IN", "name": "clk"},
        "one": {"kind": "CONST", "name": "k1", "value": 1, "width": 1},
        "add": {"kind": "ADD", "name": "add1"},
        "r": {"kind": "DFF", "name": "cnt"},
        "q": {"kind": "OUT", "name": "q", "width": 4},
    }
    wires = [("r", "Q", "add", "A"), ("one", "Y", "add", "B"), ("add", "Y", "r", "D"),
             ("clk", "out", "r", "CLK"), ("r", "Q", "q", "in")]
    m = to_module("cnt", comps, wires)
    assert m.width("_cnt") == 4
    tr = simulate(m, [{"clk": 0}] * 20)
    assert [t["q"] for t in tr[:18]] == [i % 16 for i in range(18)]
    assert "reg [3:0] cnt;" in to_verilog(m)


# ------------------------------------------------------------------ timing chart / simulator
from hdlviz import sim as combsim  # noqa: E402
from hdlviz.wave import Signal, render_svg  # noqa: E402


@pytest.mark.parametrize("lang,name,src", ALL, ids=[f"{a}:{b}" for a, b, _ in ALL])
def test_comb_simulator_matches_reference(lang, name, src):
    mods = parse_hdl(src)
    by_name = {m.name: m for m in mods}
    for m in flat(mods):
        if combsim.combinational_issue(m, by_name):
            assert any(c.type == "DFF" for c in m.cells)
            continue
        vecs = random_vectors(m)
        got = combsim.simulate(m, by_name, vecs)
        outs = [p.name for p in m.ports if p.direction == "output"]
        assert [{k: g[k] for k in outs} for g in got] == simulate(m, vecs)


def test_comb_simulator_follows_hierarchy():
    mods = parse_hdl(VERILOG["Ripple-carry adder (hierarchy)"])
    by_name = {m.name: m for m in mods}
    top = by_name["adder4"]
    assert combsim.combinational_issue(top, by_name) is None
    vecs = combsim.exhaustive_vectors(top)
    assert len(vecs) == 2 ** 9
    for v, r in zip(vecs, combsim.simulate(top, by_name, vecs)):
        total = v["x"] + v["y"] + v["ci"]
        assert (r["s"], r["co"]) == (total & 15, total >> 4)


def test_sequential_module_has_no_timing_chart():
    m = parse_hdl(VERILOG["4-bit counter (async reset, enable)"])[0]
    assert "registers" in combsim.combinational_issue(m, {m.name: m})


def test_waveform_svg():
    svg = render_svg([Signal("a", 1, [0, 1, 1, 0]), Signal("y", 4, [3, 3, 10, 0], "output")])
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert ">A<" in svg and ">3<" in svg  # bus values in hex


# ------------------------------------------------------------------ editor indentation (JS)
def test_js_indenter_keeps_examples_and_formats(tmp_path):
    import json
    import shutil
    import subprocess
    from pathlib import Path
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = Path(__file__).resolve().parents[1] / "hdl_editor" / "frontend" / "hdl_indent.js"
    cases = [[{"Verilog": "verilog", "VHDL": "vhdl", "HLS": "hls"}[lang], src] for lang, _, src in ALL]
    cases.append(["hls", to_hls(*(lambda ms: (ms[-1], ms))(parse_hdl(VERILOG["Ripple-carry adder (hierarchy)"])))])
    cases.append(["hls", "#include <x>\nint f(int a,\nint b) {\n#pragma HLS INLINE\nint s = 0;\n"
                         "for (int i = 0; i < 4; i++)\nif (a)\ns++;\nelse\ns--;\nswitch (a) {\n"
                         "case 1:\ns = 2;\nbreak;\ndefault: {\ns = 3;\n}\n}\nreturn s;\n}"])
    cases.append(["verilog", "module m;\nalways @(*)\nif (a)\nif (b)\ny = 1;\nelse\ny = 2;\n"
                             "else\ny = 3;\nendmodule"])
    script = tmp_path / "t.js"
    script.write_text(
        "const H=require(process.argv[2]);const c=require(process.argv[3]);"
        "console.log(JSON.stringify(c.map(([l,s])=>H.formatCode(s,l))));")
    data = tmp_path / "c.json"
    data.write_text(json.dumps(cases))
    out = json.loads(subprocess.run([node, str(script), str(js), str(data)], capture_output=True,
                                    text=True, check=True).stdout)
    for (_, src), got in zip(cases[:-2], out[:-2]):
        assert got == src  # formatting well-indented code changes nothing
    assert out[-2] == ("#include <x>\nint f(int a,\nint b) {\n#pragma HLS INLINE\n    int s = 0;\n"
                       "    for (int i = 0; i < 4; i++)\n        if (a)\n            s++;\n"
                       "        else\n            s--;\n    switch (a) {\n    case 1:\n        s = 2;\n"
                       "        break;\n    default: {\n        s = 3;\n    }\n    }\n    return s;\n}")
    assert out[-1] == ("module m;\n    always @(*)\n        if (a)\n            if (b)\n"
                       "                y = 1;\n            else\n                y = 2;\n"
                       "        else\n            y = 3;\nendmodule")


# ------------------------------------------------------------------ sequential timing chart
def _seq(src, top=None):
    mods = parse_hdl(src)
    by_name = {m.name: m for m in mods}
    m = by_name[top] if top else mods[-1]
    assert combsim.sequential_issue(m, by_name) is None
    return m, by_name


def _after_edges(trace, name):
    return [t[name] for t in trace[0::2]]  # value just after each rising edge


def test_body_localparam_is_a_constant():
    m = parse_hdl("module a(input x, output [1:0] y); localparam K = 2'd2, J = 2'd1;\n"
                  "assign y = x ? K : J; endmodule")[0]
    assert "K" not in m.nets and "J" not in m.nets
    assert simulate(m, [{"x": 1}, {"x": 0}]) == [{"y": 2}, {"y": 1}]


def test_seq_counter_counts_and_resets():
    m, mods = _seq(VERILOG["4-bit counter (async reset, enable)"])
    vecs = [{"rst_n": 0, "en": 1}] + [{"rst_n": 1, "en": 1}] * 18
    q = _after_edges(combsim.simulate_sequential(m, mods, vecs), "count")
    assert q[:3] == [0, 0, 1] and q[17] == 0 and q[18] == 1  # wraps after 15


def test_seq_async_reset_acts_immediately():
    m, mods = _seq(VERILOG["4-bit counter (async reset, enable)"])
    vecs = [{"rst_n": 0, "en": 1}] + [{"rst_n": 1, "en": 1}] * 5 + [{"rst_n": 0, "en": 1}]
    tr = combsim.simulate_sequential(m, mods, vecs)
    assert tr[12]["count"] == 5 and tr[13]["count"] == 0  # cleared at the falling edge, no clock


def test_seq_lfsr_has_period_15():
    m, mods = _seq(VERILOG["LFSR (4-bit, async reset)"])
    vecs = [{"rst_n": 0}] + [{"rst_n": 1}] * 31
    q = _after_edges(combsim.simulate_sequential(m, mods, vecs), "q")[1:]
    assert len(set(q[:15])) == 15 and 0 not in q and q[:15] == q[15:30]


@pytest.mark.parametrize("lang,name", [("Verilog", "Sequence detector FSM (101)"),
                                       ("VHDL", "Sequence detector FSM (enum)")])
def test_seq_fsm_detects_101(lang, name):
    m, mods = _seq((VERILOG if lang == "Verilog" else VHDL)[name])
    bits = [0, 1, 0, 1, 0, 1, 1, 0, 0, 1]
    vecs = [{"rst": 1, "din": 0}] + [{"rst": 0, "din": b} for b in bits] + [{"rst": 0, "din": 0}]
    found = _after_edges(combsim.simulate_sequential(m, mods, vecs), "found")
    # 'found' rises one cycle after the last '1' of each 1-0-1 (overlapping) has been sampled
    assert [i for i, f in enumerate(found) if f] == [5, 7]


def test_seq_hierarchical_edge_detector():
    m, mods = _seq(VHDL["Edge detector (2 entities)"], "edge_detect")
    tr = combsim.simulate_sequential(m, mods, [{"sig": s} for s in [0, 1, 1, 0, 1]])
    assert [t["pulse"] for t in tr] == [0, 0, 0, 1, 0, 0, 0, 0, 0, 1]


def test_every_example_has_a_note():
    from hdlviz.examples import HLS_NOTES, VERILOG_NOTES, VHDL_NOTES
    assert set(VERILOG_NOTES) == set(VERILOG) and set(VHDL_NOTES) == set(VHDL)
    assert set(HLS_NOTES) == set(HLS)
    assert all(len(n) > 80 for n in [*VERILOG_NOTES.values(), *VHDL_NOTES.values(), *HLS_NOTES.values()])


def test_ansi_gate_placeholders():
    m = parse_hdl(VERILOG["Full adder (gates)"])[0]
    ansi = to_dot(m, gate_style="ansi")
    assert ansi.count('id="hdlgate~') == 5 and 'id="hdlgate~XOR~2~12~g1"' in ansi
    assert "hdlgate" not in to_dot(m)                            # default: rectangular IEC
    assert "hdlgate" not in to_dot(m, gate_style="ansi", rankdir="TB")  # shapes need LR


# ------------------------------------------------------------------ high-level synthesis (Vivado HLS)
@pytest.mark.parametrize("lang,name,src", ALL, ids=[f"{a}:{b}" for a, b, _ in ALL])
def test_hls_generation_is_equivalent(lang, name, src):
    """HDL -> Vivado HLS C++ -> netlist gives the same outputs cycle by cycle."""
    mods = parse_hdl(src)
    top = mods[-1]
    cpp = to_hls(top, mods)
    assert detect_language(cpp) == "HLS"
    m2 = parse_hdl(cpp, "HLS")[0]
    assert not m2.warnings, m2.warnings
    ref = simulate(sim_flat(top, mods), random_vectors(top))
    vecs = random_vectors(top)
    if lang == "VHDL":   # VHDL names come back lowercase from the VHDL parser already
        pass
    got = simulate(m2, vecs)
    assert ref == [{k: v for k, v in g.items() if k in r} for r, g in zip(ref, got)], cpp


def sim_flat(m, mods):
    from hdlviz.sim import flatten
    return flatten(m, {x.name: x for x in mods})


def _hls(src):
    m = parse_hdl(src, "HLS")[0]
    return m, {p.name: (p.direction, p.width) for p in m.ports}


def test_hls_interfaces():
    m, ports = _hls(HLS["Counter (static, ap_ctrl_hs)"])
    assert [p.name for p in m.ports] == ["ap_clk", "ap_rst", "ap_start", "ap_done", "ap_idle",
                                          "ap_ready", "en", "count"]
    dff = next(c for c in m.cells if c.type == "DFF")
    assert dff.inputs["CLK"] == "ap_clk" and dff.inputs["RST"] == "ap_rst"
    assert dff.inputs["EN"] == "ap_start" and dff.params["reset"] == "sync"
    _, ports = _hls(HLS["FIR filter (shift register, ap_vld)"])
    assert ports["y"] == ("output", 12) and ports["y_ap_vld"] == ("output", 1)
    _, ports = _hls(HLS["Adder (combinational, ap_return)"])
    assert ports == {"a": ("input", 8), "b": ("input", 8), "ap_return": ("output", 9)}
    # read + written pointer: x_i / x_o / x_o_ap_vld (ap_ovld)
    _, ports = _hls("void f(ap_uint<4> *x) { *x = *x + 1; }")
    assert set(ports) == {"ap_start", "ap_done", "ap_idle", "ap_ready", "x_i", "x_o", "x_o_ap_vld"}


def test_hls_fir_impulse_response():
    m, _ = _hls(HLS["FIR filter (shift register, ap_vld)"])
    tr = simulate(m, [{"x": 1}] + [{"x": 0}] * 5)
    assert [t["y"] for t in tr] == [1, 3, 3, 1, 0, 0]


def test_hls_popcount_and_early_return():
    m, _ = _hls(HLS["Population count (unrolled loop)"])
    vecs = [{"x": v} for v in range(256)]
    assert [t["ap_return"] for t in simulate(m, vecs)] == [bin(v).count("1") for v in range(256)]
    m, _ = _hls("""ap_uint<4> first_one(ap_uint<8> x) {
    #pragma HLS INTERFACE ap_ctrl_none port=return
        for (int i = 0; i < 8; i++)
            if (x[i]) return i;
        return 8;
    }""")
    want = [(v & -v).bit_length() - 1 if v else 8 for v in range(256)]
    assert [t["ap_return"] for t in simulate(m, vecs)] == want


def test_hls_ap_int_semantics():
    m, _ = _hls("""void f(ap_uint<4> a, ap_uint<4> b, ap_uint<8> *d, ap_uint<16> *s, ap_uint<8> *n) {
    #pragma HLS INTERFACE ap_ctrl_none port=return
        *d = a - b;            // signed result: sign-extended
        *s = a << 2;           // shift keeps the width of a
        *n = ~a;               // 4-bit complement, zero-extended
    }""")
    t = simulate(m, [{"a": 3, "b": 9}])[0]
    assert (t["d"], t["s"], t["n"]) == (250, 12, 12)


def test_hls_errors():
    # a bound that depends on an input unrolls up to the input's maximum value
    m, _ = _hls("ap_uint<8> f(ap_uint<3> n) { ap_uint<8> s = 0; for (int i = 0; i < n; i++) s += i; return s; }")
    assert [t["ap_return"] for t in simulate(m, [{"n": v} for v in range(8)])] == \
        [v * (v - 1) // 2 for v in range(8)]
    with pytest.raises(HDLError, match="compile-time constant"):   # never terminates
        parse_hdl("void f(ap_uint<4> n, ap_uint<8> *y) { ap_uint<8> s = 0; "
                  "while (n != 0) s += 1; *y = s; }", "HLS")
    with pytest.raises(HDLError, match="not supported"):
        parse_hdl("float f(float a) { return a; }", "HLS")
    with pytest.raises(HDLError, match="line 2"):
        parse_hdl("void f(ap_uint<4> a, ap_uint<4> *y) {\n *y = a +; }", "HLS")
