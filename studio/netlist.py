"""Recognize functional simulation products without executing or editing vendor files."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .hdl import clear_comments
from .i18n import tr
from .project import RTL
from .storage import digest

PRODUCT_SUFFIXES = ("_sim_netlist", "_funcsim")
STUB_SUFFIXES = ("_stub", "_blackbox", "_bb")
DECLARATION = re.compile(r"\bmodule\s+(?:(?:automatic|static)\s+)?glbl(?=\s|;|\()")
GUARDED = re.compile(
    r"(?m)^[ \t]*`ifndef[ \t]+GLBL[ \t]*\n\s*`define[ \t]+GLBL[ \t]*\n"
    r"\s*`timescale[ \t]+[^\r\n]+\n\s*module\s+glbl\s*(?:\(\s*\)\s*)?;\s*"
    r"[^`]*?\bendmodule\b\s*`endif[ \t]*\s*\Z"
)
INIT_FILE = re.compile(r'"([^"\r\n]{1,255}\.(?:mem|hex|dat|mif|coe))"', re.I)


def is_netlist(path):
    return path.stem.lower().endswith(PRODUCT_SUFFIXES)


@dataclass(frozen=True)
class GlobalBlock:
    signature: str
    guarded: bool


def global_block(text):
    """Conservatively accept only a standalone trailing GLBL guard with a local timescale."""
    if "glbl" not in text:
        return None
    clean = clear_comments(text)
    code = re.sub(r'"(?:\\.|[^"\\])*"', lambda m: " " * len(m[0]), clean)
    matches = list(DECLARATION.finditer(code))
    if not matches:
        return None
    m = GUARDED.search(code)
    if len(matches) != 1 or not m or m.start() > matches[0].start():
        return GlobalBlock("", False)
    if len(re.findall(r"\bendmodule\b", m[0])) != 1:
        return GlobalBlock("", False)
    if re.search(r"(?m)^\s*`(?:ifn?def|define|undef|elsif)\s+GLBL\b|`GLBL\b|`include\b", code[: m.start()]):
        return GlobalBlock("", False)
    # Keep the entire code including string literals for the equality test. Comments are irrelevant.
    return GlobalBlock(digest(clean[m.start() :].encode("utf8")), True)


def netlist_note(path, text):
    kinds = "Verilog" if path.suffix.lower() in RTL else "VHDL"
    info = [tr("{0} 功能仿真网表，请核对 IP 版本、器件原语和库映射。", kinds)]
    block = global_block(text) if path.suffix.lower() in RTL else None
    if block:
        info.append(
            tr("内含带 GLBL 保护的 glbl。")
            if block.guarded
            else tr("内含 glbl，未确认标准保护，避免重复定义。")
        )
    data = sorted(set(INIT_FILE.findall(clear_comments(text))))
    if data:
        info.append(
            tr("检测到初始化文件名，请核对仿真工作目录和激励与数据设置。")
            + "、".join(data[:5])
            + (tr(" 等") if len(data) > 5 else "")
        )
    return "".join(info)
