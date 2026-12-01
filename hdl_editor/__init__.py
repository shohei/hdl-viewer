"""HDL code editor component (Ace): Verilog/VHDL highlighting, smart indent, Ctrl+I formatting."""
from __future__ import annotations

from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component(
    "hdl_code_editor", path=str(Path(__file__).parent / "frontend"))


def hdl_editor(value: str, rev: int, language: str = "Verilog", height: int = 430,
               key: str | None = None) -> str | None:
    """Show the editor. Returns the edited code, or None while the editor still shows `value`.

    `rev` identifies the text passed from Python: bump it whenever `value` is replaced from
    outside (example, upload) so the editor loads it. Edits typed by the user are returned with
    the same `rev`; results belonging to an older `rev` are ignored.
    """
    ret = _component(value=value, rev=rev, language=language.lower(), height=height,
                     key=key, default=None)
    if isinstance(ret, dict) and ret.get("rev") == rev and isinstance(ret.get("code"), str):
        return ret["code"]
    return None
