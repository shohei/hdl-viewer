"""HDL Schematic Studio core: Verilog/VHDL parsing, schematic rendering and code generation."""
from __future__ import annotations

import re

from .builder import HDLError
from .ir import Module, collapse_buffers, prune


HLS_MARKERS = re.compile(r"#\s*include|#\s*pragma\s+hls|\bap_u?int\s*<|^\s*(void|bool|int|unsigned)\s+\w+\s*\(",
                         re.I | re.M)


def detect_language(src: str) -> str:
    """'Verilog', 'VHDL' or 'HLS' (Vivado HLS C++)."""
    c = re.sub(r"/\*.*?\*/|//[^\n]*", "", src, flags=re.S)
    if HLS_MARKERS.search(c) and not re.search(r"\bendmodule\b|\bend\s+architecture\b|\bentity\s+\w+\s+is\b",
                                               c, re.I):
        return "HLS"
    s = re.sub(r"(--|//)[^\n]*", "", src).lower()
    if re.search(r"\bentity\s+\w+\s+is\b", s) or re.search(r"\barchitecture\b", s):
        return "VHDL"
    return "Verilog"


def parse_hdl(src: str, language: str = "Auto") -> list[Module]:
    if language == "Auto":
        language = detect_language(src)
    if language == "HLS":
        from .hls_parser import parse_hls
        mods = parse_hls(src)
    elif language == "VHDL":
        from .vhdl_parser import parse_vhdl
        mods = parse_vhdl(src)
    else:
        from .verilog_parser import parse_verilog
        mods = parse_verilog(src)
    for m in mods:
        prune(m)
        collapse_buffers(m)
    return mods


__all__ = ["HDLError", "Module", "detect_language", "parse_hdl"]
