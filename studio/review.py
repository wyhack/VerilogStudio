"""Static, in-memory assessment of an explicit edit. No simulator or remote model is invoked."""

from __future__ import annotations

import re
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from .generate import validate_bench
from .hdl import Index, Issue, inspect_file
from .i18n import tr
from .project import HEADERS, RTL, Project
from .semantic import Analysis, analyze


def splice(text, start, end, replacement):
    """QTextCursor positions count UTF-16 code units, including astral characters."""
    raw = text.encode("utf-16-le")
    if not 0 <= start <= end <= len(raw) // 2:
        raise ValueError(tr("建议的位置已超出原始文档。"))
    try:
        return raw[: start * 2].decode("utf-16-le") + replacement + raw[end * 2 :].decode("utf-16-le")
    except UnicodeDecodeError as exc:
        raise ValueError(tr("选区切开了一个 Unicode 字符，请重新选择。")) from exc


def key(issue):
    return issue.path, issue.kind, issue.source, issue.message


def unmatched(first, second):
    """Do not mark a moved diagnostic as a new problem solely for line number drift."""
    remaining = Counter(key(x) for x in second)
    for item in first:
        k = key(item)
        if remaining[k]:
            remaining[k] -= 1
        else:
            yield item


@dataclass
class Assessment:
    before: Analysis | None
    after: Analysis
    new: list[Issue]
    gone: list[Issue]
    notes: list[str]

    @property
    def title(self):
        if self.before is None:
            return tr(
                "{0}   ·   {1} 个错误   ·   {2} 条其他提示",
                self.after.top,
                self.after.errors,
                len(self.after.issues) - self.after.errors,
            )
        return tr(
            "错误 {0} → {1}    ·    新增诊断 {2}    ·    未再报告 {3}",
            self.before.errors,
            self.after.errors,
            len(self.new),
            len(self.gone),
        )

    def render(self, project):
        def row(tag, item):
            place = f"{project.rel(item.path)}:{item.line}:{item.column}  " if item.path else ""
            return f"{tag}  {item.kind}  {place}{item.message}"

        if self.before is None:
            rows = [row(tr("候选"), i) for i in self.after.issues]
        else:
            rows = [row(tr("新增"), i) for i in self.new] + [row(tr("原文"), i) for i in self.gone]
            prior = list(unmatched(self.after.issues, self.new))
            rows.extend(row(tr("已有"), i) for i in prior)
        if not rows:
            rows = [tr("本次检查没有发现语义错误或规范提示。功能行为仍需用自检仿真核对。")]
        if len(rows) > 150:
            rows = rows[:150] + [tr("还有 {0} 条未显示。", len(rows) - 150)]
        rows.extend(self.notes)
        return "\n".join(rows)


@dataclass
class Proposal:
    project: Project
    top: str
    memory: dict[Path, str]
    path: Path
    start: int
    end: int
    dut: str = ""
    bench: str = ""

    def check(self, suggestion, cancel=lambda: False):
        if cancel():
            raise InterruptedError
        project = deepcopy(self.project)
        if project.list_changed():
            raise ValueError(tr("工程清单已更改，请重新载入后核对。"))
        if self.path.suffix.lower() not in RTL | HEADERS:
            raise ValueError(tr("本地语义预检适用于 Verilog、SystemVerilog 和相关头文件。"))
        if len(suggestion) > 1024 * 1024:
            raise ValueError(tr("单次预检建议的上限为 1 MiB。"))
        before = None
        path = self.path
        memory = dict(self.memory)
        idx = Index(project).scan(cancel)
        notes = []
        if self.bench:
            text = suggestion.rstrip() + "\n"
            validate_bench(text, self.dut, self.bench)
            top = self.bench
            path = project.root / "sim" / (self.bench + ".sv")
            if top in idx.modules or path in memory or path.exists():
                raise ValueError(tr("测试顶层或建议文件名已存在，请重新生成。"))
            project.add(path)
        else:
            top = self.top
            if not top or not project.sources:
                raise ValueError(tr("请先加入编译文件并选择仿真顶层。"))
            original = memory[path]
            text = splice(original, self.start, self.end, suggestion)
            # Never introduce a new include through a suggestion in this local preview.
            directives = lambda body: re.findall(r"`include\b[^\n]*", body)
            if directives(text) != directives(original):
                raise ValueError(tr("建议改动了 include。请先人工核对引用路径，再在编辑器中检查。"))
            snapshot = {}
            before = analyze(project, top, memory, idx, cancel, capture=snapshot)
            if path not in snapshot:
                raise ValueError(
                    tr("该文件没有参与当前顶层的分析。请检查文件勾选、头文件引用及独立测试隔离。")
                )
            before.issues.extend(
                i for i in inspect_file(project, path, original).issues if i.kind == tr("规范")
            )
            memory.update(snapshot)
        memory[path] = text
        snapshot = {}
        after = analyze(project, top, memory, idx, cancel, capture=snapshot)
        if path not in snapshot:
            raise ValueError(tr("建议应用后该文件不在当前分析范围，无法验证它。"))
        after.issues.extend(i for i in inspect_file(project, path, text).issues if i.kind == tr("规范"))
        if after.limited or (before and before.limited):
            notes.append(tr("诊断达到上限或发生严重错误，列表可能不完整。"))
        if project.options.vhdl:
            notes.append(tr("本次仅检查 Verilog 部分，VHDL 实体与库请在 XSim 中验证。"))
        if before:
            notes.append(
                tr("顶层 {0}。按文件、类别和消息内容配对，行号取自各自版本。原文项本次未再报告。", top)
            )
        previous = before.issues if before else []
        return Assessment(
            before,
            after,
            list(unmatched(after.issues, previous)),
            list(unmatched(previous, after.issues)),
            notes,
        )
