"""Quick navigation over project data already in memory. No filesystem search."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from heapq import nsmallest

KINDS = ("files", "modules", "symbols", "commands")
PREFIX = {"#": "modules", "@": "symbols", ">": "commands"}
POSITION = re.compile(r":([0-9]{1,9})(?::([0-9]{1,9}))?$")


@dataclass
class Entry:
    name: str
    detail: str
    target: object
    glyph: str
    badge: str = ""
    term: str = field(init=False)
    label: str = field(init=False)

    def __post_init__(self):
        self.label = self.name.casefold()
        self.term = (self.name + " " + self.detail + " " + self.badge).casefold().replace("\\", "/")


def parse_query(value, default="files"):
    """Return mode, text, line, column. Positions are one-based and never evaluated."""
    query = value.strip()
    if query[:1] in PREFIX:
        return PREFIX[query[:1]], query[1:].lstrip(), 0, 1
    if default == "files":
        found = POSITION.search(query)
        if found:
            line = int(found[1])
            column = int(found[2] or 1)
            if line > 0 and column > 0:
                return default, query[: found.start()].strip(), line, column
    return default, query, 0, 1


def _sequence(text, term):
    if not term or len(term) > len(text):
        return -1
    pos = text.find(term[0])
    if pos < 0:
        return -1
    first = pos
    for char in term[1:]:
        pos = text.find(char, pos + 1)
        if pos < 0:
            return -1
    return pos - first + 1 - len(term)


def rank(entries, query, limit=250):
    """Prefer an exact basename, a prefix or path, then independent terms and fuzzy names."""
    if limit < 1:
        return [], 0
    q = query.strip().casefold().replace("\\", "/")
    if not q:
        return entries[:limit], len(entries)
    words = q.split()
    fuzzy = len(words) == 1 and len(q) <= 64 and "/" not in q
    matches = []
    for i, value in enumerate(entries):
        name = value.label
        if name == q:
            level, distance = 0, 0
        elif name.startswith(q):
            level, distance = 1, len(name)
        elif q in name:
            level, distance = 2, name.index(q)
        elif q in value.term:
            level, distance = 3, value.term.index(q)
        elif len(words) > 1 and all(x in value.term for x in words):
            level, distance = 4, len(name)
        elif fuzzy:
            distance = _sequence(name, q)
            if distance < 0:
                continue
            level = 5
        else:
            continue
        matches.append((level, distance, i))
    return [entries[i] for _, _, i in nsmallest(limit, matches)], len(matches)
