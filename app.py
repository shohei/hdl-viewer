"""HDL Schematic Studio — view Verilog/VHDL/HLS C++ as schematics and draw schematics to get HDL."""
from __future__ import annotations

import pandas as pd
import streamlit as st
from streamlit_flow import streamlit_flow
from streamlit_flow.elements import StreamlitFlowEdge, StreamlitFlowNode
from streamlit_flow.state import StreamlitFlowState

from hdlviz import HDLError, detect_language, parse_hdl
from hdlviz.codegen import to_verilog, to_vhdl
from hdlviz.editor import (KIND_LABEL, PALETTE, PIN_HINT, default_name, from_module, in_pins,
                           node_markdown, out_pins, pin_matters, to_module)
from hdlviz.examples import HLS, HLS_NOTES, VERILOG, VERILOG_NOTES, VHDL, VHDL_NOTES
from hdlviz.hls_codegen import to_hls
from hdlviz.render import to_dot
from hdlviz.sim import (clock_port, combinational_issue, exhaustive_vectors, flatten,
                        random_vectors, seq_random_vectors, sequential_issue, simulate,
                        simulate_sequential)
from hdlviz.wave import Signal, fmt, render_svg
from hdl_editor import hdl_editor
from zoom_view import zoomable_graphviz, zoomable_waveform

st.set_page_config(page_title="HDL Schematic Studio", page_icon="🔌", layout="wide")

st.markdown("""
<style>
div.block-container {padding-top: 2.2rem;}
.small-note {color: #71717A; font-size: 0.85rem;}
</style>
""", unsafe_allow_html=True)

# source languages: one tab each in the HDL -> Schematic view
LANG_LABEL = {"Verilog": "Verilog", "VHDL": "VHDL", "HLS": "HLS C++ (Vivado HLS)"}
LANG_OF_TAB = {v: k for k, v in LANG_LABEL.items()}
EXAMPLES = {"Verilog": VERILOG, "VHDL": VHDL, "HLS": HLS}
NOTES = {"Verilog": VERILOG_NOTES, "VHDL": VHDL_NOTES, "HLS": HLS_NOTES}
UPLOAD_TYPES = {"Verilog": ["v", "sv", "vh"], "VHDL": ["vhd", "vhdl"],
                "HLS": ["c", "cc", "cpp", "cxx", "h", "hh", "hpp"]}
HLS_EXT = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp")
SPLINES = {"Right angles (90°)": "ortho", "Curved": "spline", "Polyline": "polyline"}
GATE_STYLES = {"Distinctive (ANSI/IEEE)": "ansi", "Rectangular (IEC)": "iec"}

# ---------------------------------------------------------------- session state
ss = st.session_state
ss.setdefault("src_tab", LANG_LABEL["Verilog"])   # active source-language tab
# per language: editor text, a revision bumped whenever the text is replaced from Python
# (example / upload), and where the text came from (the notes only describe examples)
ss.setdefault("codes", {lg: next(iter(ex.values())) for lg, ex in EXAMPLES.items()})
ss.setdefault("revs", {lg: 0 for lg in EXAMPLES})
ss.setdefault("origin", {lg: "example" for lg in EXAMPLES})
for _lg, _ex in EXAMPLES.items():
    ss.setdefault(f"example_{_lg}", next(iter(_ex)))
ss.setdefault("comps", {})
ss.setdefault("pins", {})
ss.setdefault("nid", 0)
ss.setdefault("flow_key", 0)
ss.setdefault("ed_module", "my_circuit")
ss.setdefault("ed_params", {})
ss.setdefault("sel", None)
if "flow" not in ss:
    ss.flow = StreamlitFlowState([], [])


def set_code(lang: str, code: str, origin: str) -> None:
    ss.codes[lang] = code
    ss.revs[lang] += 1
    ss.origin[lang] = origin


def load_example(lang: str):
    set_code(lang, EXAMPLES[lang][ss[f"example_{lang}"]], "example")


def load_upload(lang: str):
    f = ss.get(f"upload_{lang}")
    if f is not None:
        code = f.getvalue().decode("utf-8", errors="replace")
        target = lang_of(f.name)
        set_code(target, code, "upload")
        ss.src_tab = LANG_LABEL[target]   # a .vhd dropped on the Verilog tab opens the VHDL tab


def move_code(src: str, dst: str):
    set_code(dst, ss.codes[src], "upload")
    ss.src_tab = LANG_LABEL[dst]


def lang_of(name: str) -> str:
    low = name.lower()
    if low.endswith(HLS_EXT):
        return "HLS"
    return "VHDL" if low.endswith((".vhd", ".vhdl")) else "Verilog"


# ---------------------------------------------------------------- timing chart
RADIX = {"Hex": "hex", "Decimal": "dec", "Binary": "bin"}


def timing_chart(m, modules):
    st.divider()
    st.subheader("⏱️ Timing chart")
    mods = {x.name: x for x in modules}
    ins = [p for p in m.ports if p.direction == "input"]
    outs = [p for p in m.ports if p.direction != "input"]
    if not outs:
        st.info("This module has no outputs to plot.", icon="ℹ️")
        return
    seq = combinational_issue(m, mods) is not None
    if seq:
        why = sequential_issue(m, mods)
        if why:
            st.info(f"No timing chart for this module: {why}.", icon="ℹ️")
            return
        clk = clock_port(m, mods)
        data_ins = [p for p in ins if p.name != clk]
    else:
        clk = None
        data_ins = ins
    bits = sum(p.width for p in data_ins)
    modes = (["All combinations"] if not seq and bits <= 8 else []) + ["Random", "Custom"]
    c1, c2, c3, c4 = st.columns([0.36, 0.2, 0.2, 0.24], vertical_alignment="bottom")
    mode = c1.radio("Stimulus", modes, horizontal=True, key=f"tc_mode_{len(modes)}",
                    help=("Clocked simulation: inputs change at the falling edge, registers update "
                          "at the rising edge (asynchronous resets act immediately). Registers "
                          "start at 0; reset inputs are asserted during the first cycle."
                          if seq else
                          "Zero-delay simulation: each step applies one input vector and shows "
                          "the settled outputs."))
    radix = RADIX[c2.selectbox("Bus values", list(RADIX), key="tc_radix")]
    show_wires = c3.checkbox("Show internal nets", key="tc_wires")
    unit = "Cycles" if seq else "Steps"
    if mode == "All combinations":
        vectors = exhaustive_vectors(m)
        c4.caption(f"{len(vectors)} steps ({bits} input bit{'s' * (bits != 1)})")
    elif mode == "Random":
        r1, r2 = c4.columns([0.6, 0.4], vertical_alignment="bottom")
        n = r1.number_input(unit, 2, 512, 24 if seq else 32, key=f"tc_steps_{seq}")
        if r2.button("🎲", help="New random vectors"):
            ss.tc_seed = ss.get("tc_seed", 0) + 1
        seed = ss.get("tc_seed", 0)
        vectors = (seq_random_vectors(m, mods, int(n), seed) if seq
                   else random_vectors(m, int(n), seed=seed))
    else:
        if seq:
            start = seq_random_vectors(m, mods, 16)
        else:
            start = exhaustive_vectors(m)[:16] if bits <= 8 else random_vectors(m, 16)
        df = pd.DataFrame(start, columns=[p.name for p in data_ins])
        c4.caption(f"One row per {'clock cycle' if seq else 'step'} — edit, add or delete rows "
                   "(decimal values).")
        cfg = {p.name: st.column_config.NumberColumn(
                   p.name + (f" [{p.width - 1}:0]" if p.width > 1 else ""), min_value=0,
                   max_value=(1 << p.width) - 1, step=1, format="%d") for p in data_ins}
        sig = "_".join(f"{p.name}{p.width}" for p in data_ins)
        edited = st.data_editor(df, num_rows="dynamic", column_config=cfg,
                                key=f"tc_custom_{m.name}_{sig}_{seq}", height=220)
        vectors = [{p.name: int(r[p.name]) if pd.notna(r[p.name]) else 0 for p in data_ins}
                   for _, r in edited.iterrows()]
    if not vectors:
        st.caption("No input vectors to simulate.")
        return
    try:
        values = simulate_sequential(m, mods, vectors) if seq else simulate(m, mods, vectors)
    except Exception as exc:  # keep the page alive on unsupported constructs
        st.warning(f"Could not simulate this module: {exc!r}")
        return

    def row(name, width, kind):
        return Signal(name, width, [v.get(name, 0) for v in values], kind)

    signals = [row(clk, 1, "clock")] if clk else []
    signals += [row(p.name, p.width, "input") for p in data_ins]
    signals += [row(p.name, p.width, "output") for p in outs]
    ports = {p.name for p in m.ports}
    if seq:  # named registers that are not outputs
        flat = flatten(m, mods)
        regs = [next(iter(c.outputs.values())) for c in flat.cells if c.type == "DFF"]
        signals += [row(q, flat.width(q), "reg") for q in regs
                    if q not in ports and not q.split(".")[-1].startswith("_")]
    if show_wires:
        shown = {s.name for s in signals}
        nets = flatten(m, mods).nets if seq else m.nets
        for net in sorted(n for n in nets if n not in shown and n not in ports
                          and not n.split(".")[-1].startswith("_")):
            signals.append(row(net, nets[net], "wire"))
    svg = render_svg(signals, radix, sub=2 if seq else 1)
    svg_h = int(svg.split("height='", 1)[1].split("'", 1)[0])
    zoomable_waveform(svg, svg_h)
    with st.expander("Table"):
        pick = values[0::2] if seq else values  # sequential: value after each rising edge
        rows = [{s.name: fmt(v.get(s.name, 0), s.width, radix) for s in signals if s.kind != "clock"}
                for v in pick]
        if seq:
            st.caption("Values just after each rising clock edge.")
        st.dataframe(pd.DataFrame(rows), width="stretch")


# ---------------------------------------------------------------- high-level synthesis
def hls_summary(m) -> str:
    """What the HLS front-end made of the top function (Vivado HLS interface conventions)."""
    names = {p.name for p in m.ports}
    hs = "ap_start" in names
    regs = [c for c in m.cells if c.type == "DFF"]
    lines = [f"**Synthesized top function `{m.name}`** — latency 0: one call = one clock cycle, "
             "loops fully unrolled, arrays completely partitioned, functions inlined."]
    lines.append("* Block protocol: " + ("**ap_ctrl_hs** — `ap_start` enables the call; "
                                         "`ap_done` = `ap_ready` = `ap_start`, `ap_idle` = 1."
                                         if hs else "**ap_ctrl_none** (no handshake)."))
    if regs:
        bits = sum(m.width(next(iter(c.outputs.values()))) for c in regs)
        lines.append(f"* {len(regs)} register(s) ({bits} bits) from `static` variables, clocked by "
                     "`ap_clk`; `ap_rst` (synchronous, active high) loads their initial values.")
    vld = [p.name for p in m.ports if p.name.endswith("_ap_vld")]
    if vld:
        lines.append("* Output valid strobes (ap_vld / ap_ovld): " + ", ".join(f"`{v}`" for v in vld))
    if "ap_return" in names:
        lines.append("* The return value is the `ap_return` port.")
    return "\n".join(lines)


def hls_tab(m, modules, key: str) -> None:
    try:
        code = to_hls(m, modules)
    except Exception as exc:  # unsupported construct: keep the page alive
        st.warning(f"Could not generate HLS C++: {exc}")
        return
    st.caption("A cycle-accurate Vivado HLS model: one call of the function = one clock cycle. "
               "The clock becomes `ap_clk`, registers become `static` variables (initialised with "
               "their reset value) and `ap_ctrl_none` / `ap_none` keep the original port names. "
               "Submodules are flattened into one function.")
    st.code(code, language="cpp")
    st.download_button("⬇️ Download .cpp", code, file_name=f"{m.name}.cpp", key=key)


# ---------------------------------------------------------------- canvas helpers
NODE_COLORS = {
    "IN": ("#DBEAFE", "#1E40AF"), "OUT": ("#DCFCE7", "#166534"), "DFF": ("#E7F5E1", "#3F6212"),
    "INST": ("#EEE8FA", "#5B21B6"), "CONST": ("#F5F3FF", "#7C3AED"), "MUX": ("#FDECEF", "#9F1239"),
}


def make_node(nid: str, comp: dict, pos) -> StreamlitFlowNode:
    k = comp["kind"]
    bg, fg = NODE_COLORS.get(k, ("#FFF4E0", "#9A3412"))
    if k in ("ADD", "SUB", "MUL", "SHL", "SHR"):
        bg, fg = "#E3F0FF", "#1D4ED8"
    elif k in ("EQ", "NE", "LT", "LE", "GT", "GE"):
        bg, fg = "#E8F6F3", "#0F766E"
    ntype = "input" if not in_pins(comp) else ("output" if not out_pins(comp) else "default")
    style = {"background": bg, "border": f"1.5px solid {fg}", "borderRadius": "8px",
             "padding": "4px 6px", "fontSize": "12px", "width": "130px", "height": "auto",
             "color": "#18181B"}
    return StreamlitFlowNode(nid, (float(pos[0]), float(pos[1])), {"content": node_markdown(comp)},
                             node_type=ntype, source_position="right", target_position="left",
                             draggable=True, selectable=True, connectable=True, deletable=True,
                             style=style)


def edge_label(eid: str, src: str, dst: str) -> str:
    sp, dp = ss.pins.get(eid, (None, None))
    sc, dc = ss.comps.get(src), ss.comps.get(dst)
    if not sc or not dc:
        return ""
    parts = []
    if len(out_pins(sc)) > 1 and sp:
        parts.append(sp)
    if pin_matters(dc) and dp:
        parts.append("→ " + PIN_HINT.get((dc["kind"], dp), dp).split(" ")[0]
                     if dc["kind"] != "MUX" else "→ " + {"S": "sel", "A": "0", "B": "1"}.get(dp, dp))
    if dp is None:
        parts.append("⚠ no free pin")
    return " ".join(parts)


def make_edge(eid: str, src: str, dst: str) -> StreamlitFlowEdge:
    label = edge_label(eid, src, dst)
    return StreamlitFlowEdge(eid, src, dst, edge_type="smoothstep", deletable=True,
                             marker_end={"type": "arrowclosed"}, label=label,
                             label_show_bg=bool(label),
                             label_style={"fontSize": "10px", "fill": "#3F3F46"},
                             label_bg_style={"fill": "#FFFFFF"},
                             style={"strokeWidth": 1.6})


def push_state(nodes=None, edges=None):
    """Send a fresh state (new timestamp) to the canvas."""
    nodes = nodes if nodes is not None else ss.flow.nodes
    edges = edges if edges is not None else ss.flow.edges
    nodes = [make_node(n.id, ss.comps[n.id], (n.position["x"], n.position["y"]))
             for n in nodes if n.id in ss.comps]
    edges = [make_edge(e.id, e.source, e.target) for e in edges
             if e.source in ss.comps and e.target in ss.comps]
    ss.flow = StreamlitFlowState(nodes, edges)


def new_id() -> str:
    ss.nid += 1
    return f"n{ss.nid}"


def free_pin(dst: str, exclude_edge: str | None = None):
    used = {dp for eid, (sp, dp) in ss.pins.items()
            if eid != exclude_edge and any(e.id == eid and e.target == dst for e in ss.flow.edges)}
    for p in in_pins(ss.comps[dst]):
        if p not in used:
            return p
    return None


def sync_from_canvas(new: StreamlitFlowState) -> bool:
    """Reconcile the canvas state with our components/pin maps. Returns True if a push is needed."""
    changed = False
    ids = {n.id for n in new.nodes}
    for nid in list(ss.comps):
        if nid not in ids:
            del ss.comps[nid]
            changed = True
    ss.flow = new
    valid_edges = []
    for e in new.edges:
        if e.source not in ss.comps or e.target not in ss.comps:
            changed = True
            continue
        valid_edges.append(e)
        if e.id not in ss.pins:  # only brand-new wires get an automatic pin
            sp = (out_pins(ss.comps[e.source]) or [None])[0]
            dp = free_pin(e.target, exclude_edge=e.id)
            ss.pins[e.id] = (sp, dp)
            changed = True
        if (e.label or "") != edge_label(e.id, e.source, e.target):
            changed = True
    for eid in list(ss.pins):
        if eid not in {e.id for e in valid_edges}:
            del ss.pins[eid]
    if changed:
        # safety net: never let canvas <-> server syncing ping-pong forever
        ss.push_streak = ss.get("push_streak", 0) + 1
        if ss.push_streak > 3:
            return False
        push_state(new.nodes, valid_edges)
    else:
        ss.push_streak = 0
    return changed


def wires() -> list[tuple]:
    out = []
    for e in ss.flow.edges:
        sp, dp = ss.pins.get(e.id, (None, None))
        out.append((e.source, sp, e.target, dp))
    return out


def load_into_editor(m):
    comps, wl, pos = from_module(m)
    ss.comps = {}
    ss.pins = {}
    ss.nid = 0
    remap = {}
    for old, comp in comps.items():
        nid = new_id()
        remap[old] = nid
        ss.comps[nid] = comp
    nodes = [make_node(remap[o], comps[o], pos[o]) for o in comps]
    edges = []
    for i, (s, sp, d, dp) in enumerate(wl):
        eid = f"e{i}_{remap[s]}_{remap[d]}"
        ss.pins[eid] = (sp, dp)
        edges.append(make_edge(eid, remap[s], remap[d]))
    ss.flow = StreamlitFlowState(nodes, edges)
    ss.ed_module = m.name
    ss.ed_params = dict(m.params)
    ss.flow_key += 1
    ss.sel = None


def load_sample():
    load_into_editor(parse_hdl("module half_adder(input a, input b, output sum, output carry);"
                               "assign sum = a ^ b; assign carry = a & b; endmodule")[0])


def clear_canvas():
    ss.comps, ss.pins, ss.nid, ss.sel, ss.ed_params = {}, {}, 0, None, {}
    ss.flow = StreamlitFlowState([], [])
    ss.flow_key += 1
    ss.ed_module = "my_circuit"


# ---------------------------------------------------------------- component form
def comp_form(kind: str, cur: dict, key: str) -> dict:
    """Option widgets for a component kind; returns the option dict."""
    o: dict = {}
    if kind in ("IN", "OUT", "CONST"):
        o["width"] = st.number_input("Bit width", 1, 256, int(cur.get("width", 1)), key=f"{key}_w")
    if kind == "CONST":
        o["value"] = st.number_input("Value (decimal)", 0, 2**63 - 1, int(cur.get("value", 0)),
                                     key=f"{key}_v")
    if kind in ("AND", "OR", "XOR", "NAND", "NOR", "XNOR", "CONCAT"):
        o["n_inputs"] = st.number_input("Number of inputs", 2, 16, int(cur.get("n_inputs", 2)),
                                        key=f"{key}_n")
    if kind == "SLICE":
        c1, c2 = st.columns(2)
        o["msb"] = c1.number_input("MSB", 0, 255, int(cur.get("msb", 0)), key=f"{key}_msb")
        o["lsb"] = c2.number_input("LSB", 0, 255, int(cur.get("lsb", 0)), key=f"{key}_lsb")
    if kind == "DFF":
        o["edge"] = "pos" if st.radio("Clock edge", ["rising", "falling"], horizontal=True,
                                      index=0 if cur.get("edge", "pos") == "pos" else 1,
                                      key=f"{key}_edge") == "rising" else "neg"
        o["enable"] = st.checkbox("Clock enable (EN)", bool(cur.get("enable", False)), key=f"{key}_en")
        resets = ["none", "async", "sync"]
        o["reset"] = st.selectbox("Reset", resets, resets.index(cur.get("reset", "none")),
                                  key=f"{key}_rst")
        if o["reset"] != "none":
            c1, c2 = st.columns(2)
            o["rst_active"] = 1 if c1.selectbox("Active", ["high", "low"],
                                                0 if int(cur.get("rst_active", 1)) else 1,
                                                key=f"{key}_ra") == "high" else 0
            o["rst_value"] = c2.number_input("Reset value", 0, 2**63 - 1, int(cur.get("rst_value", 0)),
                                             key=f"{key}_rv")
    if kind == "INST":
        o["module"] = st.text_input("Module / entity name", cur.get("module", "sub"), key=f"{key}_mod")
        o["inputs"] = st.text_input("Input pins (comma separated)", cur.get("inputs", "a, b"),
                                    key=f"{key}_ins")
        o["outputs"] = st.text_input("Output pins (comma separated)", cur.get("outputs", "y"),
                                     key=f"{key}_outs")
        o["parameters"] = st.text_input("Parameters (e.g. WIDTH=8)", cur.get("parameters", ""),
                                        key=f"{key}_par")
    if kind not in ("IN", "OUT", "CONST", "INST"):
        o["out_width"] = st.number_input("Output width (0 = auto)", 0, 256,
                                         int(cur.get("out_width", 0) or 0), key=f"{key}_ow",
                                         help="Leave 0 to infer the width from the inputs.")
    if kind not in ("IN", "OUT", "CONST"):
        o["net"] = st.text_input("Output wire name (optional)", cur.get("net", ""), key=f"{key}_net",
                                 help="Give the output signal a name so it appears as a "
                                      "named wire/signal in the generated code.").strip()
    return o


# ================================================================== layout
st.title("🔌 HDL Schematic Studio")
st.caption("Visualize **Verilog**, **VHDL** or **Vivado HLS C++** as a gate-level schematic, "
           "translate between them (high-level synthesis C++ → RTL and RTL → HLS C++) — or draw a "
           "schematic and get the code back.")

tab_view, tab_draw, tab_help = st.tabs(["📄 HDL → Schematic", "✏️ Schematic → HDL", "❓ Help"])

# ------------------------------------------------------------------ HDL -> schematic
with tab_view:
    left, right = st.columns([0.42, 0.58], gap="large")
    with left:
        src_tabs = st.tabs(list(LANG_LABEL.values()), key="src_tab", on_change="rerun")
        language = LANG_OF_TAB.get(ss.src_tab, "Verilog")
        with src_tabs[list(LANG_LABEL).index(language)]:
            lg = language
            c1, c2 = st.columns([0.55, 0.45], vertical_alignment="bottom")
            c1.selectbox("Example", list(EXAMPLES[lg]), key=f"example_{lg}",
                         on_change=load_example, args=(lg,))
            c2.file_uploader("…or upload a file", type=sum(UPLOAD_TYPES.values(), []),
                             key=f"upload_{lg}", on_change=load_upload, args=(lg,))
            note = NOTES[lg].get(ss[f"example_{lg}"])
            if note and ss.origin[lg] == "example":
                with st.container(border=True):
                    st.markdown(f"📝 **About this example**\n\n{note}")
                    if ss.codes[lg] != EXAMPLES[lg][ss[f"example_{lg}"]]:
                        n1, n2 = st.columns([0.68, 0.32], vertical_alignment="center")
                        n1.caption("You have edited the code — this describes the original example.")
                        n2.button("↺ Restore original", on_click=load_example, args=(lg,),
                                  key=f"restore_example_{lg}")
            st.markdown(f"**{LANG_LABEL[lg]} source**",
                        help="The schematic updates shortly after you stop typing, when you click "
                             "outside the editor, or on Ctrl/Cmd+Enter. Each tab keeps its own code.")
            edited = hdl_editor(ss.codes[lg], ss.revs[lg], language=lg, height=430,
                                key=f"hdl_editor_{lg}")
            if edited is not None and edited != ss.codes[lg]:
                ss.codes[lg] = edited
            looks = detect_language(ss.codes[lg])
            if looks != lg and ss.codes[lg].strip():
                h1, h2 = st.columns([0.62, 0.38], vertical_alignment="center")
                h1.caption(f"⚠️ This looks like **{LANG_LABEL[looks]}** code.")
                h2.button(f"Move to the {LANG_LABEL[looks].split(' ')[0]} tab", on_click=move_code,
                          args=(lg, looks), key=f"move_{lg}")
    code = ss.codes[language]
    modules = []
    error = None
    try:
        modules = parse_hdl(code, language)
    except HDLError as exc:
        error = str(exc)
    except Exception as exc:  # parser robustness: never crash the UI
        error = f"Internal parser error: {exc!r}"

    with right:
        if error:
            st.error(f"**Could not parse the {LANG_LABEL[language]} source.**\n\n{error}")
        elif modules:
            names = [m.name for m in modules]
            top = st.selectbox(f"Module to display  ·  language: **{LANG_LABEL[language]}**", names,
                               index=len(names) - 1, key=f"view_module_{language}")
            m = next(x for x in modules if x.name == top)
            with st.popover("⚙️ View options"):
                rankdir = "LR" if st.radio("Direction", ["Left → right", "Top → bottom"],
                                           key="v_dir") == "Left → right" else "TB"
                splines = SPLINES[st.radio("Wire style", list(SPLINES), key="v_spl", index=0)]
                show_names = st.checkbox("Show net names", True, key="v_names")
                show_widths = st.checkbox("Show bus widths", True, key="v_widths")
                gate_style = GATE_STYLES[st.radio(
                    "Gate symbols", list(GATE_STYLES), key="v_gates",
                    help="Distinctive shapes need the left → right direction.")]
                v_height = st.slider("Viewer height (px)", 300, 1200, 460, 20, key="v_height")
            ortho = splines == "ortho"  # laid out as polylines, then squared off in the browser
            dot = to_dot(m, rankdir=rankdir, splines="polyline" if ortho else splines,
                         show_names=show_names, show_widths=show_widths, gate_style=gate_style)
            zoomable_graphviz(dot, height=v_height, orthogonal=ortho, rankdir=rankdir)
            n_cells = sum(1 for c in m.cells if c.type not in ("BUF", "CONST"))
            n_ff = sum(int(m.width(next(iter(c.outputs.values())))) for c in m.cells if c.type == "DFF")
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("Ports", len(m.ports))
            k2.metric("Cells", n_cells)
            k3.metric("Flip-flop bits", n_ff)
            k4.metric("Instances", sum(1 for c in m.cells if c.type == "INST"))
            for w in m.warnings:
                st.warning(w, icon="⚠️")
            if language == "HLS":
                st.info(hls_summary(m), icon="🧩")
            if st.button("✏️ Open this module in the schematic editor", type="primary",
                         on_click=load_into_editor, args=(m,)):
                st.success("Loaded into the **Schematic → HDL** tab.")

    if modules and not error:
        timing_chart(m, modules)

    if modules and not error:
        st.divider()
        st.subheader("Translated code")
        st.markdown('<span class="small-note">Generated from the parsed netlist: Verilog ⇄ VHDL '
                    'translation, RTL from HLS C++ (high-level synthesis) and Vivado HLS C++ from '
                    'RTL.</span>', unsafe_allow_html=True)
        tv, th, tc, tn, td = st.tabs(["Verilog", "VHDL", "HLS C++ (Vivado HLS)", "Netlist",
                                      "Graphviz DOT"])
        with tv:
            v_code = to_verilog(modules)
            st.code(v_code, language="verilog")
            st.download_button("⬇️ Download .v", v_code, file_name=f"{modules[-1].name}.v")
        with th:
            h_code = to_vhdl(modules)
            st.code(h_code, language="vhdl")
            st.download_button("⬇️ Download .vhd", h_code, file_name=f"{modules[-1].name}.vhd")
        with tc:
            hls_tab(next(x for x in modules if x.name == ss.get(f"view_module_{language}", modules[-1].name)),
                    modules, "dl_hls_view")
        with tn:
            m = next(x for x in modules if x.name == ss.get(f"view_module_{language}", modules[-1].name))
            rows = [{"cell": c.name, "type": c.type,
                     "inputs": ", ".join(f"{k}={v}" for k, v in c.inputs.items()),
                     "outputs": ", ".join(f"{k}={v}" for k, v in c.outputs.items()),
                     "params": ", ".join(f"{k}={v}" for k, v in c.params.items()
                                         if k not in ("pin_order",))} for c in m.cells]
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        with td:  # plain DOT (rectangular gates) that renders with any Graphviz
            plain = to_dot(m, rankdir=rankdir, splines="spline" if ortho else splines,
                           show_names=show_names, show_widths=show_widths)
            st.code(plain, language="dot")
            st.download_button("⬇️ Download .dot", plain, file_name=f"{m.name}.dot")

# ------------------------------------------------------------------ schematic -> HDL
with tab_draw:
    top1, top2, top3 = st.columns([0.4, 0.3, 0.3])
    top1.text_input("Module / entity name", key="ed_module")
    top2.button("🧪 Load sample (half adder)", width="stretch", on_click=load_sample)
    top3.button("🗑️ Clear canvas", width="stretch", on_click=clear_canvas)

    tools, canvas = st.columns([0.27, 0.73], gap="medium")
    with tools:
        st.markdown("#### ➕ Add component")
        groups = list(PALETTE)
        group = st.selectbox("Category", groups, key="add_group")
        kind = st.selectbox("Component", PALETTE[group], format_func=lambda k: KIND_LABEL[k],
                            key="add_kind")
        existing = {c["name"] for c in ss.comps.values()}
        with st.form("add_form", clear_on_submit=False, border=False):
            name = st.text_input("Name", value=default_name(kind, existing),
                                 key=f"add_name_{kind}_{len(existing)}")
            opts = comp_form(kind, {}, f"add_{kind}")
            submitted = st.form_submit_button("Add to canvas", type="primary", width="stretch")
        if submitted:
            nm = name.strip() or default_name(kind, existing)
            if nm in existing:
                st.error(f"Name '{nm}' is already used.")
            else:
                nid = new_id()
                ss.comps[nid] = {"kind": kind, "name": nm, **opts}
                count = len(ss.comps)
                x = 20 if kind == "IN" else (760 if kind == "OUT" else 200 + 140 * (count % 4))
                same_col = [n.position["y"] for n in ss.flow.nodes if abs(n.position["x"] - x) < 140]
                y = (max(same_col) + 90) if same_col else 30
                push_state(ss.flow.nodes + [make_node(nid, ss.comps[nid], (x, y))], ss.flow.edges)
                st.rerun()

        sel = ss.sel if ss.sel in ss.comps else None
        if sel:
            c = ss.comps[sel]
            st.markdown(f"#### 🔧 Selected: `{c['name']}`")
            st.caption(KIND_LABEL.get(c["kind"], c["kind"]))
            with st.form(f"edit_{sel}", border=False):
                new_name = st.text_input("Name", c["name"], key=f"ed_name_{sel}")
                eopts = comp_form(c["kind"], c, f"ed_{sel}")
                b1, b2 = st.columns(2)
                apply_ = b1.form_submit_button("Apply", type="primary", width="stretch")
                delete_ = b2.form_submit_button("Delete", width="stretch")
            if apply_:
                others = {x["name"] for k, x in ss.comps.items() if k != sel}
                if new_name.strip() in others:
                    st.error("That name is already used.")
                else:
                    c.update(eopts)
                    c["name"] = new_name.strip() or c["name"]
                    valid_in = set(in_pins(c))
                    valid_out = set(out_pins(c))
                    for e in ss.flow.edges:
                        sp, dp = ss.pins.get(e.id, (None, None))
                        if e.target == sel and dp not in valid_in:
                            ss.pins[e.id] = (sp, None)
                        if e.source == sel and sp not in valid_out:
                            ss.pins[e.id] = ((out_pins(c) or [None])[0], dp)
                    for e in ss.flow.edges:
                        sp, dp = ss.pins.get(e.id, (None, None))
                        if e.target == sel and dp is None:
                            ss.pins[e.id] = (sp, free_pin(sel, exclude_edge=e.id))
                    push_state()
                    st.rerun()
            if delete_:
                del ss.comps[sel]
                ss.sel = None
                push_state([n for n in ss.flow.nodes if n.id != sel],
                           [e for e in ss.flow.edges if sel not in (e.source, e.target)])
                st.rerun()
        else:
            st.info("Click a component on the canvas to edit or delete it.", icon="🖱️")

    with canvas:
        st.markdown('<span class="small-note">Drag from the <b>right</b> handle of a component to the '
                    '<b>left</b> handle of another to draw a wire. Right-click a wire or component '
                    'to delete it. Input pins are assigned automatically — change them below.</span>',
                    unsafe_allow_html=True)
        ret = streamlit_flow(f"flow_{ss.flow_key}", ss.flow, height=560, fit_view=True,
                             allow_new_edges=True, get_node_on_click=True, get_edge_on_click=False,
                             show_minimap=False, show_controls=True, enable_node_menu=True,
                             enable_edge_menu=True, enable_pane_menu=False, hide_watermark=True)
        if ret is not ss.flow and ret.timestamp >= ss.flow.timestamp:
            if ret.selected_id != ss.sel and ret.selected_id in ss.comps:
                ss.sel = ret.selected_id
                sync_from_canvas(ret)
                st.rerun()
            sync_from_canvas(ret)  # pushed labels reach the canvas on the next run

        # pin assignment
        assignable = [e for e in ss.flow.edges if e.source in ss.comps and e.target in ss.comps and
                      (pin_matters(ss.comps[e.target]) or len(out_pins(ss.comps[e.source])) > 1)]
        if assignable:
            with st.expander(f"🔌 Pin assignment ({len(assignable)} wire(s) where the pin matters)",
                             expanded=True):
                changed = False
                for e in assignable:
                    sc, dc = ss.comps[e.source], ss.comps[e.target]
                    sp, dp = ss.pins.get(e.id, (None, None))
                    c1, c2, c3 = st.columns([0.4, 0.3, 0.3])
                    c1.markdown(f"`{sc['name']}` → `{dc['name']}`")
                    sopts = out_pins(sc)
                    if len(sopts) > 1:
                        nsp = c2.selectbox("from pin", sopts, sopts.index(sp) if sp in sopts else 0,
                                           key=f"sp_{e.id}", label_visibility="collapsed")
                    else:
                        nsp = sp
                        c2.markdown("<span class='small-note'>output</span>", unsafe_allow_html=True)
                    dopts = in_pins(dc)
                    if pin_matters(dc) and dopts:
                        ndp = c3.selectbox("to pin", dopts, dopts.index(dp) if dp in dopts else 0,
                                           format_func=lambda p, k=dc["kind"]: PIN_HINT.get((k, p), p),
                                           key=f"dp_{e.id}", label_visibility="collapsed")
                    else:
                        ndp = dp
                    if (nsp, ndp) != (sp, dp):
                        ss.pins[e.id] = (nsp, ndp)
                        changed = True
                if changed:
                    push_state()
                    st.rerun()

    # ---- generated HDL
    st.divider()
    if not ss.comps:
        st.info("The canvas is empty. Add **Input port**, gates and **Output port** components from the "
                "left panel, then wire them together — or load a sample / open a module from the "
                "**HDL → Schematic** tab.", icon="✏️")
    else:
        mod = to_module(ss.ed_module.strip() or "top", ss.comps, wires())
        mod.params = dict(ss.ed_params)
        for w in mod.warnings:
            st.warning(w, icon="⚠️")
        gv, gh, gc, gp = st.tabs(["Verilog", "VHDL", "HLS C++ (Vivado HLS)",
                                  "Clean schematic preview"])
        try:
            v_code = to_verilog(mod)
            h_code = to_vhdl(mod)
        except Exception as exc:
            st.error(f"Could not generate code: {exc!r}")
            v_code = h_code = ""
        with gv:
            st.code(v_code, language="verilog")
            st.download_button("⬇️ Download .v", v_code, file_name=f"{mod.name}.v", key="dl_ev")
        with gh:
            st.code(h_code, language="vhdl")
            st.download_button("⬇️ Download .vhd", h_code, file_name=f"{mod.name}.vhd", key="dl_eh")
        with gc:
            hls_tab(mod, [mod], "dl_hls_draw")
        with gp:
            ed_ortho = SPLINES.get(ss.get("v_spl"), "ortho") == "ortho"
            zoomable_graphviz(to_dot(mod, splines="polyline" if ed_ortho else "spline",
                                     gate_style=GATE_STYLES.get(ss.get("v_gates"), "ansi")),
                              height=420, orthogonal=ed_ortho)

# ------------------------------------------------------------------ help
with tab_help:
    st.markdown("""
### What this app does
* **HDL → Schematic** parses synthesizable **Verilog** (`.v`, a little SystemVerilog) or **VHDL**
  (`.vhd`) and draws a gate-level schematic using IEC-style symbols
  (`&` AND, `≥1` OR, `=1` XOR, a small circle `○` marks an inverted output).
  It also translates the design to the other language (Verilog ⇄ VHDL).
* **High-level synthesis:** it also reads **Vivado HLS C++** (`ap_int.h`) and synthesizes it into
  RTL (Verilog / VHDL and a schematic), and turns any RTL design into Vivado HLS C++.
* **Schematic → HDL** lets you draw a circuit with ports, gates, arithmetic, multiplexers,
  flip-flops and submodule instances and generates **both Verilog and VHDL**.

### Code editor
* Syntax highlighting for Verilog and VHDL.
* **Enter** opens the new line at the right indentation; closing keywords
  (`end`, `endcase`, `end if`, `else`, `elsif`, `when`, `)`) snap back when you press Enter.
* **Ctrl+I** (or the *Format* button) re-indents the whole file. Only leading whitespace changes,
  and hand-aligned continuation lines keep their alignment.
* Tab / Shift+Tab indent or outdent the selection; Ctrl/Cmd+Enter applies the code immediately.

### Timing chart
* **Combinational modules:** zero-delay simulation; all input combinations (up to 8 input bits),
  random vectors, or your own vectors typed into a table.
* **Sequential modules** (single clock input): clocked simulation. Inputs change at the falling
  edge, registers update at the rising edge (dashed red lines), asynchronous resets act
  immediately. Registers start at 0 and reset inputs are asserted during the first cycle of the
  random stimulus. Internal registers (e.g. an FSM `state`) are shown in orange.
* Submodules are simulated too. Hover a bus segment to see its value.
* Zoom the time axis with **Ctrl/⌘ + wheel** (or pinch) or the + / − buttons; drag or Shift + wheel
  scrolls along time; *Fit* shows all steps, *1:1* the default size. Signal names stay in place.

### Schematic viewer
**Ctrl/⌘ + mouse wheel** (or a trackpad pinch) zooms around the pointer, dragging pans,
double-click (or *Fit*) shows the whole circuit; the plain wheel keeps scrolling the page. Under *View options* you can change the viewer height and choose the gate symbols:
**distinctive** (ANSI/IEEE shapes: D-shaped AND, curved OR, XOR with a double back line, triangle
for NOT/buffer, a bubble ○ for inverted outputs) or **rectangular** (IEC boxes with `&`, `≥1`, `=1`).
Distinctive shapes are used in the left → right layout.

Wires are drawn with **right angles only** by default (*Wire style*): vertical runs sit in the
space between columns of parts, branches of one net share a line, a dot ● marks each junction,
and feedback wires (e.g. a register's next-state logic) go around the parts on their own lane.
*Curved* and *Polyline* are available as alternatives.

### Schematic legend
| Symbol | Meaning |
|---|---|
| blue arrow box | input port |
| green arrow box | output port |
| thick blue wire, `/8` | 8-bit bus |
| red dashed wire | clock net |
| `DFF` with `▷` | rising-edge flip-flop (`▷○` = falling edge) |
| `MUX` pins `0` / `1` / `S` | data when select = 0 / 1, select |
| purple text | constant |

### Supported HDL subset
**Verilog:** `module` (ANSI & non-ANSI ports, parameters), `wire/reg/logic`, `assign`,
gate primitives (`and`, `or`, `xor`, `nand`, `nor`, `xnor`, `not`, `buf`), module instances
(named & positional), `always @(*)`, `always @(posedge clk [or posedge/negedge rst])`,
`if/else`, `case`, all common operators, part selects, concatenation and replication, `` `define ``.

**VHDL:** `entity` (generics, ports), `architecture`, signals/constants, concurrent assignments,
`when … else`, `with … select`, entity/component instantiation, clocked processes with
`rising_edge` / `falling_edge` (sync or async reset), combinational processes, `if/elsif`,
`case`, `numeric_std` conversions, `(others => '0')`.

**Not supported (skipped with a warning):** loops, `generate`, functions/tasks, memories, latches
are flagged.

### High-level synthesis (Xilinx Vivado HLS)
**HLS C++ → Verilog / VHDL.** Write a C++ function the way you would for Vivado HLS in the
**HLS C++ (Vivado HLS)** tab (next to the *Verilog* and *VHDL* tabs above the editor; each tab
keeps its own code). The generated Verilog / VHDL is under *Translated code* below the schematic.
The top function is the one with `#pragma HLS INTERFACE` (or `#pragma HLS TOP`), else the last
function that no other function calls.

| C++ | Hardware (Vivado HLS conventions) |
|---|---|
| scalar argument | input port |
| pointer / reference argument, written | output port + `x_ap_vld` (**ap_vld**, default) or plain (**ap_none**) |
| pointer read and written | `x_i`, `x_o`, `x_o_ap_vld` (**ap_ovld**) |
| return value | `ap_return` |
| block protocol **ap_ctrl_hs** (default) | `ap_start`, `ap_done`, `ap_idle`, `ap_ready` |
| `#pragma HLS INTERFACE ap_ctrl_none port=return` | no handshake ports |
| `static` variable / non-const global | register on `ap_clk`, loaded with its initial value by `ap_rst` (sync, active high) |
| `if`, `switch`, `?:` | multiplexers |
| `for` / `while` loop | fully unrolled (the trip count must be a compile-time constant or bounded by a variable's width) |
| array | completely partitioned (registers / constants); variable indexes become MUXes |
| function call | inlined |

Supported: `ap_uint<N>`, `ap_int<N>`, `bool`, C integer and `<stdint.h>` types, `typedef`, `using`,
`enum`, `#define`, `const` tables, `x[i]`, `x.range(h, l)`, `x(h, l)`, `(a, b)` concatenation,
`and_reduce()` / `or_reduce()` / `xor_reduce()`, `break` / `continue` / early `return`.
Arithmetic follows `ap_int` widths (`a + b` grows by one bit, `a << n` keeps the width of `a`).
The schedule has **latency 0** — one call is one clock cycle; `PIPELINE`, `UNROLL`,
`ARRAY_PARTITION`, `LATENCY`, `INLINE` pragmas are accepted (loops and arrays are always unrolled
/ partitioned). Not supported: floating point / `ap_fixed`, `hls::stream`, array arguments
(memory interfaces, AXI), recursion; signed values are treated as unsigned.

**Verilog / VHDL → HLS C++.** The *HLS C++ (Vivado HLS)* tab turns the netlist into a
cycle-accurate C++ model: one function call = one clock cycle, the clock becomes `ap_clk`,
registers become `static ap_uint<N>` variables (next values are computed first and committed
together), submodules are flattened, and `ap_ctrl_none` / `ap_none` pragmas keep the original port
names. Asynchronous resets are modelled as synchronous (a note says so).

### Drawing tips
* Add components from the left panel. Each gets a unique name used in the generated code.
* Drag from a component's **right** handle to another component's **left** handle to connect.
* For components where the input order matters (MUX, DFF, subtractor, comparators, shifts,
  submodules) pick the pin in **Pin assignment**.
* One wire per pair of components: to feed the same signal into two pins of one component,
  route it through a **Buffer**.
* Bus widths are inferred from the ports and constants; set port widths when you add them.
* Generated VHDL targets **VHDL-2008** (reading output ports, reduction operators).
""")
