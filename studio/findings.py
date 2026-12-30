"""AI replies can point only into present, previously supplied project excerpts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .context import Sources
from .i18n import display_label, tr
from .storage import digest


@dataclass(frozen=True)
class Span:
    path: Path
    first: int
    source: str = field(repr=False)

    @property
    def stop(self):
        return self.first + self.source.count("\n") - int(self.source.endswith("\n"))


@dataclass(frozen=True)
class Finding:
    path: Path
    first: int
    last: int
    fingerprint: str
    line: int
    severity: str
    title: str

    def resolve(self, sources):
        if not isinstance(sources, Sources) or self.path not in sources.allowed:
            raise ValueError(tr("此条建议的源文件已不在当前工程。"))
        source, _ = sources.source(self.path)
        current = "\n".join(source.split("\n")[self.first - 1 : self.last])
        if digest(current.encode()) != self.fingerprint:
            raise ValueError(tr("该段代码在预览后已变化，请重新分析再定位。"))
        return self.path, self.line, 1


LINE = re.compile(
    r"^\s*(?:[-+*]|\d{1,3}[.)、])?\s*[*`]{0,2}(?:定位|Location)[*`]{0,2}\s*[|｜]\s*(严重|重要|建议|Critical|Major|Suggestion)\s*[|｜]\s*`?([^:：|｜`]{1,480})[:：](\d{1,9})`?\s*[|｜]\s*(.{1,500})$"
)


def findings(response, project, spans, prompt):
    if not spans or not project:
        return []
    allowed = Sources(project).allowed
    known = {}
    for span in spans:
        if span.path not in allowed or span.source not in prompt or not span.source.strip():
            continue
        for name in {span.path.name, project.rel(span.path)}:
            known.setdefault(name.replace("\\", "/").casefold(), []).append(span)
    if not known:
        return []
    result = []
    seen = set()
    fenced = False
    for line in response[:240000].splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or len(line) > 1200:
            continue
        m = LINE.fullmatch(line)
        if not m:
            continue
        sev, name, row, title = m.groups()
        sev = display_label(sev)
        key = name.strip().replace("\\", "/").casefold()
        matches = known.get(key, ())
        if len({span.path for span in matches}) != 1:
            continue
        n = int(row)
        target = next((span for span in matches if span.first <= n <= span.stop), None)
        if not target:
            continue
        unique = (target.path, n, sev, title)
        if unique in seen:
            continue
        seen.add(unique)
        fingerprint = digest(target.source.removesuffix("\n").encode())
        result.append(Finding(target.path, target.first, target.stop, fingerprint, n, sev, title.strip()))
        if len(result) >= 80:
            break
    return result
