# HDL Schematic Studio

A Streamlit app that

* **HDL → Schematic**: parses **Verilog** or **VHDL** and draws a gate-level schematic
  (IEC 60617-style symbols, buses, clock nets, registers, submodule instances), and
  translates the design to the other language (Verilog ⇄ VHDL).
  The source editor has syntax highlighting, auto-indent on Enter and **Ctrl+I** to re-indent the
  whole file. The viewer also draws a **timing chart** — zero-delay for combinational modules,
  clocked (single clock) for sequential ones such as counters, shift registers and FSMs.
* **High-level synthesis (Xilinx Vivado HLS)**: synthesizes **Vivado HLS C++** (`ap_int.h`,
  `#pragma HLS INTERFACE`, `static` registers, unrolled loops) into a netlist — so it gets a
  schematic, a timing chart and **Verilog / VHDL** — and turns any Verilog / VHDL design into a
  cycle-accurate **Vivado HLS C++** function (one call = one clock cycle).
* **Schematic → HDL**: lets you draw a circuit on a canvas (ports, gates, arithmetic,
  comparators, MUX, constants, slices/concatenation, D flip-flops, submodules) and generates
  **both Verilog and VHDL**.

## Run

```bash
python3.12 -m venv .venv            # Python 3.10–3.13
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run app.py
```

No Graphviz installation is needed — Streamlit renders the schematic in the browser.
The code editor ([Ace](https://ace.c9.io)) and the zoomable schematic view (Graphviz-WASM) are
loaded from cdn.jsdelivr.net, so the browser needs internet access.

## Tests

```bash
.venv/bin/pip install pytest
PYTHONPATH=. .venv/bin/python -m pytest -q tests   # the indenter test also needs node
```

The tests include a small netlist simulator that checks that every example stays
behaviourally identical after Verilog → VHDL, VHDL → Verilog, HDL → HLS C++ → HDL and
HDL → canvas → HDL round trips.

## Project layout

| Path | Purpose |
|---|---|
| `app.py` | Streamlit UI |
| `hdlviz/verilog_parser.py` | Verilog (synthesizable subset) → netlist |
| `hdlviz/vhdl_parser.py` | VHDL (synthesizable subset) → netlist |
| `hdlviz/builder.py` | expressions / always-blocks / processes → cells, register inference |
| `hdlviz/ir.py` | language-neutral netlist, width inference |
| `hdlviz/render.py` | netlist → Graphviz DOT schematic |
| `hdlviz/hls_parser.py` | Vivado HLS C++ → netlist (high-level synthesis, latency 0) |
| `hdlviz/hls_codegen.py` | netlist → Vivado HLS C++ (cycle-accurate model) |
| `hdlviz/codegen.py` | netlist → Verilog / VHDL-2008 |
| `hdlviz/editor.py` | canvas components & wires ⇄ netlist |
| `hdlviz/sim.py` | combinational and clocked simulation (hierarchy is flattened) |
| `hdlviz/wave.py` | timing chart (SVG) |
| `zoom_view.py` | zoomable schematic view (Graphviz-WASM in the browser) |
| `hdl_editor/` | Ace-based code editor component; `frontend/hdl_indent.js` is the indenter |
| `hdlviz/examples.py` | built-in examples |

## Limitations

* Synthesizable subset only. `generate`, loops, functions/tasks, memories and
  `casez`/`casex` wildcards are skipped or simplified (a warning is shown).
* Values are treated as unsigned; `signed` arithmetic is not modelled.
* HLS C++: integer types only (no `ap_fixed`, floats, `hls::stream`, array/AXI interfaces). The
  schedule always has latency 0 (one call = one clock cycle): loops are fully unrolled, arrays
  completely partitioned, functions inlined. Generated HLS C++ models asynchronous resets as
  synchronous.
* Generated VHDL targets VHDL-2008 (reads output ports, uses reduction operators).
* On the canvas, only one wire can connect a given pair of components; route a second
  connection through a Buffer.
