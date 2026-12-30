"""Plan explicit, reviewable edits against one immutable version of each source."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from .hdl import Index, inspect_file, qt_column, syntax_tree
from .i18n import tr
from .project import HEADERS, IDENTIFIER, RTL, VHDL
from .semantic import analyze
from .storage import Document

MAX_EDITS = 5000
MAX_FILES = 64
MAX_SIZE = 24 * 1024 * 1024
HDL_GLOB = "*.v, *.sv, *.vh, *.svh, *.inc"
DEFAULT_EXCLUDES = "*_stub.*, *_sim_netlist.*, *_funcsim.*, *.gen/*, */ip_user_files/*"
TEXT_TYPES = RTL | HEADERS | VHDL | {".sdc", ".xdc", ".tcl", ".f", ".flist", ".filelist", ".md", ".txt"}
MASK = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\])*(?:"|\Z)', re.S)


@dataclass(frozen=True, slots=True)
class Edit:
    start: int
    end: int
    row: int
    col: int
    replacement: str
    label: str = tr("匹配")


@dataclass(frozen=True)
class Plan:
    path: Path
    text: str
    edits: tuple[Edit, ...]

    def apply(self, selected=None):
        selected = set(selected) if selected is not None else None
        parts = []
        prev = 0
        for i, item in enumerate(self.edits):
            if selected is not None and i not in selected:
                continue
            if not prev <= item.start < item.end <= len(self.text):
                raise ValueError(tr("替换范围发生重叠或超出源文件。"))
            parts.extend((self.text[prev : item.start], item.replacement))
            prev = item.end
        return "".join(parts) + self.text[prev:]


@dataclass
class ChangeSet:
    title: str
    plans: list[Plan]
    skipped: list[str]
    rename: bool = False

    @property
    def total(self):
        return sum(len(p.edits) for p in self.plans)


@dataclass(frozen=True)
class Search:
    find: str
    replace: str
    pattern: str = HDL_GLOB
    exclude: str = DEFAULT_EXCLUDES
    case: bool = True
    word: bool = False
    regex: bool = False
    code_only: bool = False


def _patterns(value):
    return [pattern.strip().replace("\\", "/").casefold() for pattern in value.split(",") if pattern.strip()]


def _match(name, filters):
    name = name.casefold()
    return any(
        fnmatchcase(name if "/" in pat else name.rsplit("/", 1)[-1], pat)
        or (pat.startswith("**/") and fnmatchcase(name, pat[3:]))
        for pat in filters
    )


def _check(plans):
    if len(plans) > MAX_FILES or sum(len(p.text.encode()) for p in plans) > MAX_SIZE:
        raise ValueError(tr("匹配文件超过 {0} 个或正文超过 24 MiB，请缩小筛选范围后再预览。", MAX_FILES))


def _regexp(spec):
    # Use Qt's PCRE2 engine (bounded backtracking). Match offsets use UTF-16.
    from PyQt5.QtCore import QRegularExpression as Regex

    if not spec.find or "\n" in spec.find:
        raise ValueError(tr("请输入单行查找内容。"))
    if len(spec.find) > 4096 or len(spec.replace) > 4096:
        raise ValueError(tr("查找和替换内容各自最多 4096 个字符。"))
    expr = spec.find if spec.regex else Regex.escape(spec.find)
    if spec.word:
        expr = r"(?<![\p{L}\p{N}_$])(?:" + expr + r")(?![\p{L}\p{N}_$])"
    r = Regex(expr)
    if not spec.case:
        r.setPatternOptions(Regex.CaseInsensitiveOption)
    if not r.isValid():
        raise ValueError(tr("正则表达式第 {0} 列  {1}", r.patternErrorOffset() + 1, r.errorString()))
    if spec.regex and any(int(x) > r.captureCount() for x in re.findall(r"(?<!\$)\$(\d+)", spec.replace)):
        raise ValueError(tr("替换内容包含不存在的分组。$0 表示原文，$1、$2 对应捕获分组。"))
    return r


def search_changes(project, memory, spec: Search, cancel=lambda: False):
    regex = _regexp(spec)
    include = _patterns(spec.pattern) or ["*"]
    exclude = _patterns(spec.exclude)
    skipped = []
    plans = []
    count = added = 0
    for path in dict.fromkeys(project.files):
        if cancel():
            raise InterruptedError()
        name = project.rel(path)
        suffix = path.suffix.lower()
        if suffix not in TEXT_TYPES or not _match(name, include) or _match(name, exclude):
            continue
        if spec.code_only and suffix not in RTL | HEADERS:
            skipped.append(name + tr("    仅检查 Verilog"))
            continue
        try:
            text = memory[path] if path in memory else Document.load(path).text
        except (OSError, ValueError) as exc:
            skipped.append(name + "    " + str(exc))
            continue
        if not spec.regex and spec.case and spec.find not in text:
            continue
        ignore = iter(MASK.finditer(text)) if spec.code_only else iter(())
        blocked = next(ignore, None)
        offset = 0
        changes = []
        for n, line in enumerate(text.split("\n"), 1):
            if n % 1024 == 0 and cancel():
                raise InterruptedError()
            if not spec.regex and spec.case and spec.find not in line:
                offset += len(line) + 1
                continue
            if len(line) > 500000:
                raise ValueError(tr("{0} 第 {1} 行超过 50 万字符，缩小文件范围后重试。", name, n))
            matches = regex.globalMatch(line)
            # Qt offsets count UTF-16 code units, source slices count code points.
            mapping = None
            if matches.hasNext() and not line.isascii() and any(ord(c) > 65535 for c in line):
                mapping = [i for i, c in enumerate(line) for _ in range(1 + (ord(c) > 65535))] + [len(line)]
            while matches.hasNext():
                m = matches.next()
                col, end = m.capturedStart(), m.capturedEnd()
                if end == col:
                    raise ValueError(tr("不支持零长度匹配，请让正则表达式至少包含一个字符。"))
                a = offset + (mapping[col] if mapping else col)
                b = offset + (mapping[end] if mapping else end)
                while blocked and blocked.end() <= a:
                    blocked = next(ignore, None)
                if blocked and blocked.start() < b:
                    continue

                def expand(group):
                    return "$" if group[0] == "$$" else m.captured(int(group[0][1:]))

                target = re.sub(r"\$(?:\$|[0-9]+)", expand, spec.replace) if spec.regex else spec.replace
                if text[a:b] == target:
                    continue
                changes.append(Edit(a, b, n, col + 1, target))
                count += 1
                added += len(target)
                if count > MAX_EDITS or added > 4_000_000:
                    raise ValueError(tr("预览超过 {0} 处改动或 400 万替换字符，请缩小范围。", MAX_EDITS))
            if not matches.isValid():
                raise ValueError(tr("正则表达式过于复杂或匹配异常，请简化规则。"))
            offset += len(line) + 1
        if changes:
            plans.append(Plan(path, text, tuple(changes)))
            _check(plans)
    return ChangeSet(tr("工程替换"), plans, skipped)


def _column_index(line, qtcol):
    if line.isascii():
        return qtcol - 1
    return len(line.encode("utf-16-le")[: 2 * (qtcol - 1)].decode("utf-16-le"))


def rename_changes(project, memory, path, line, column, old, new, cancel=lambda: False):
    """Conservative module-local syntax rename, including related named connections."""
    from pyslang.parsing import TokenKind
    from pyslang.syntax import SyntaxKind as K

    if not IDENTIFIER.fullmatch(new) or new == old or not IDENTIFIER.fullmatch(old):
        raise ValueError(tr("请输入不同的合法 Verilog 标识符。"))
    if inspect_file(project, path, f"module {new};\nendmodule\n").issues:
        raise ValueError(tr("目标名称可能是语言保留字，请另选名称。"))
    texts = {}
    index = Index(project)
    for p in dict.fromkeys(project.sources):
        if cancel():
            raise InterruptedError()
        try:
            value = memory[p] if p in memory else Document.load(p).text
        except (OSError, ValueError) as exc:
            raise ValueError(tr("不能核对 {0}。{1}", p.name, exc)) from exc
        texts[p] = value
        index.files[p] = inspect_file(project, p, value)
    index.rebuild()
    parent = index.at(path, line)
    if not parent or not parent.line <= line <= parent.last:
        raise ValueError(tr("把光标放在当前编译集模块的声明或引用上。"))
    link = parent.link_at(old, line, column)
    unit = index.modules.get(link.module) if link else parent
    if not unit or old not in unit.symbols:
        raise ValueError(tr("仅支持有源码的模块、端口、参数和模块级信号。"))
    if any(i.source == tr("索引") and tr("同名模块") in i.message for i in index.issues):
        raise ValueError(tr("当前编译集中存在同名模块，请先排除重复定义。"))
    is_module = unit.name == old
    if new in unit.symbols or new in index.modules or new.casefold() in index.models:
        raise ValueError(tr("{0} 已有定义，请使用其他名称。", new))
    if is_module and old in (project.options.top, project.options.design):
        raise ValueError(tr("该模块是配置中的顶层。请先切换工程顶层，避免配置和源码不一致。"))
    if not is_module and any(i.name == old for i in unit.instances):
        raise ValueError(tr("暂不改写实例名，需核对测试平台、波形和约束中的层次引用。"))
    is_port = any(port.name == old for port in unit.ports)
    is_parameter = old in unit.parameters
    entries = defaultdict(dict)
    touched = False
    offsets = {}

    def record(p, n, col, value, label):
        nonlocal touched
        if p not in offsets:
            lines = texts[p].split("\n")
            starts = []
            value_pos = 0
            for s in lines:
                starts.append(value_pos)
                value_pos += len(s) + 1
            offsets[p] = (lines, starts)
        lines, starts = offsets[p]
        if not 1 <= n <= len(lines):
            raise ValueError(tr("位置不属于主文件。"))
        a = starts[n - 1] + _column_index(lines[n - 1], col)
        if texts[p][a : a + len(old)] != old:
            raise ValueError(tr("标识符位置与原文不符，请检查宏、转义或包含文件。"))
        entries[p][a] = Edit(a, a + len(old), n, col, value, label)
        if p == path and n == line and col <= column <= col + len(old):
            touched = True

    buffers, tree = syntax_tree(unit.path, texts[unit.path], project.includes, project.options.defines)
    sm = buffers.manager
    declared = []

    def declaration(node):
        name = getattr(node, "name", None)
        if getattr(name, "valueText", "") in (old, new):
            declared.append(name.valueText)

    def module_info(node):
        if node.header.name.valueText != unit.name:
            return

        def token(t):
            if t.valueText != old or t.isMissing:
                return
            loc = t.location
            if sm.isIncludedFileLoc(loc) or sm.isMacroLoc(loc):
                raise ValueError(tr("标识符经宏或包含文件产生，请检查工程搜索结果。"))
            n = sm.getLineNumber(loc)
            s = (
                texts[unit.path].split("\n")[n - 1]
                if unit.path not in offsets
                else offsets[unit.path][0][n - 1]
            )
            col = qt_column(s, sm.getColumnNumber(loc))
            if is_module:
                if loc == node.header.name.location or re.search(
                    r"endmodule\s*:\s*$", s[: _column_index(s, col)]
                ):
                    record(unit.path, n, col, new, tr("模块"))
                return
            entry = unit.link_at(old, n, col)
            if entry:
                if entry.implicit:
                    record(unit.path, n, col, f"{old}({new})", tr("展开隐式本地信号"))
                return
            prefix = s[: _column_index(s, col)].rstrip()
            if prefix.endswith((".", ":", "\\")) and not prefix.endswith("?:"):
                if prefix.endswith((".", "::", "\\")):
                    raise ValueError(tr("第 {0} 行有层次、成员或转义标识符，无法唯一判定。", n))
            record(unit.path, n, col, new, tr("声明") if n == unit.symbols[old] else tr("模块内引用"))

        node.visit(lookup_table={TokenKind.Identifier: token, K.Declarator: declaration})

    tree.root.visit(lookup_table={K.ModuleDeclaration: module_info})
    if not is_module and (declared.count(old) > 1 or new in declared):
        raise ValueError(tr("模块内存在局部遮蔽或重复声明，不能可靠地自动重命名。"))
    for other in index.modules.values():
        if cancel():
            raise InterruptedError()
        instantiates = any(i.module == unit.name for i in other.instances)
        raw = texts[other.path]
        if (instantiates and is_port) or (other is unit and not is_module):
            if re.search(r"\.\s*\*", MASK.sub(" ", raw)):
                raise ValueError(tr("{0} 使用 .* 隐式连接，请先改为具名连接。", other.name))
        if not is_module and other is not unit and old in raw and "." in raw:
            stripped = MASK.sub(" ", raw)
            if re.search(r"\b[\w$]+\s*\.\s*" + re.escape(old) + r"(?![\w$])", stripped):
                raise ValueError(tr("{0} 可能存在层次引用 .{1}，请先核对。", other.path.name, old))
        for e in other.links:
            if e.module != unit.name or e.name != old:
                continue
            if not (
                (is_module and e.role == tr("例化"))
                or (is_port and e.role == tr("连接"))
                or (is_parameter and e.role == tr("传参"))
            ):
                continue
            replacement = f"{new}({old})" if e.implicit else new
            record(
                other.path, e.line, e.column, replacement, e.role if not e.implicit else tr("展开隐式端口")
            )
    if not touched or not entries.get(unit.path):
        raise ValueError(tr("未能将光标对应到直接书写的标识符。请移到声明处重试。"))
    plans = []
    for p, edits in entries.items():
        if cancel():
            raise InterruptedError()
        plan = Plan(p, texts[p], tuple(edits[k] for k in sorted(edits)))
        if any(
            i.kind == tr("错误")
            for i in index.files[p].issues + inspect_file(project, p, plan.apply()).issues
        ):
            raise ValueError(tr("{0} 修改前或修改后存在语法错误。", p.name))
        plans.append(plan)
    _check(plans)
    if sum(len(p.edits) for p in plans) > MAX_EDITS:
        raise ValueError(tr("改动过多，请缩小编译集。"))
    return ChangeSet(f"{unit.name}    ·    {old} → {new}", plans, [], True)


def check_preview(project, top, memory, changes, cancel=lambda: False):
    before = analyze(project, top, memory, cancel=cancel)
    after = analyze(project, top, {**memory, **changes}, cancel=cancel)
    counts = Counter((i.kind, i.path, i.message) for i in before.issues)
    new = []
    for item in after.issues:
        key = item.kind, item.path, item.message
        if counts[key]:
            counts[key] -= 1
        else:
            new.append(item)
    return before, after, new
