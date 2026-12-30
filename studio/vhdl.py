"""Basic VHDL design units used for XSim navigation. Binding still belongs to XSim."""

from __future__ import annotations

import re
from bisect import bisect_right

_MASK = re.compile(r'"(?:[^"\r\n]|"")*(?:"|$)|--[^\n]*|/\*.*?(?:\*/|\Z)', re.M | re.S)
ENTITY = re.compile(r"(?im)^[ \t]*entity\s+([a-zA-Z]\w*)\s+is\b")
_GROUP = re.compile(
    r"(?im)(?:\b(?:port|generic)\s*\(|;|^)\s*(?:(?:signal|constant|variable|file)\s+)?([a-z]\w*(?:\s*,\s*[a-z]\w*)*)\s*:(?!=)\s*(?:(?:inout|in|out|buffer|linkage)\b\s*)?[a-z]"
)


def clear(text):
    return _MASK.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), text)


def vhdl_names(text):
    return [m[1].casefold() for m in ENTITY.finditer(clear(text))]


def vhdl_entity(text, name):
    return name.casefold() in vhdl_names(text)


def declarations(text):
    """Locate simple entity interfaces and common local declarations, preserving line numbers."""
    code = clear(text)
    offsets = [m.start() for m in re.finditer("\n", code)]
    units = list(ENTITY.finditer(code))
    for n, entry in enumerate(units):
        stop = units[n + 1].start() if n + 1 < len(units) else len(code)
        name = entry[1]
        first = bisect_right(offsets, entry.start(1)) + 1
        last = bisect_right(offsets, stop - 1) + 1
        symbols = {name.casefold(): first}
        for group in _GROUP.finditer(code, entry.end(), stop):
            for token in re.finditer(r"[a-zA-Z]\w*", group[1]):
                pos = group.start(1) + token.start()
                symbols.setdefault(token[0].casefold(), bisect_right(offsets, pos) + 1)
        yield name, first, last, symbols
