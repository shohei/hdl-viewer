"""HDL Schematic Studio core: Verilog/VHDL parsing, schematic rendering and code generation."""
from __future__ import annotations

import re

from .builder import HDLError
from .ir import Module, collapse_buffers, prune


def detect_language(src: str) -> str:
    s = re.sub(r"(--|//)[^\n]*", "", src).lower()
    if re.search(r"\bentity\s+\w+\s+is\b", s) or re.search(r"\barchitecture\b", s):
        return "VHDL"
    return "Verilog"


def parse_hdl(src: str, language: str = "Auto") -> list[Module]:
    if language == "Auto":
        language = detect_language(src)
    if language == "VHDL":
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
