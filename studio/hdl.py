"""Lightweight immutable HDL index built from slang syntax trees."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import pyslang as slang

from .buffers import Buffers
from .i18n import tr
from .project import HEADERS, RTL, VHDL, Project, tb_name
from .storage import read_source
from .vhdl import declarations


@dataclass(frozen=True)
class Issue:
    kind: str
    path: Path | None
    line: int
    message: str
    column: int = 1
    source: str = tr("语法")


@dataclass(frozen=True)
class Port:
    name: str
    direction: str
    width: str
    signed: bool
    line: int
    unpacked: str = ""
    dtype: str = ""


@dataclass(frozen=True)
class Instance:
    module: str
    name: str
    line: int


@dataclass(frozen=True, slots=True)
class Link:
    """Named connection in the parent referring to a declaration in another module."""

    module: str
    name: str
    line: int
    column: int
    role: str
    implicit: bool = False


@dataclass
class Module:
    name: str
    path: Path
    line: int
    last: int
    ports: list[Port] = field(default_factory=list)
    parameters: dict[str, str] = field(default_factory=dict)
    instances: list[Instance] = field(default_factory=list)
    symbols: dict[str, int] = field(default_factory=dict)
    unsupported: list[str] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)

    def link_at(self, name, line, column):
        return next(
            (
                l
                for l in self.links
                if l.name == name and l.line == line and l.column <= column <= l.column + len(name)
            ),
            None,
        )

    @property
    def vhdl(self):
        return self.path.suffix.lower() in VHDL

    def lookup(self, name):
        return self.symbols.get(name.casefold() if self.vhdl else name)

    @property
    def bench(self):
        return tb_name(self.name) or (not self.ports and bool(self.instances))


@dataclass
class FileInfo:
    modules: list[Module] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def clear_comments(raw):
    return re.sub(
        r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or " ", raw, flags=re.S
    ).strip()


def clean(item):
    return clear_comments(str(item)) if item is not None else ""


def parts(items):
    return (x for x in items if hasattr(x, "getFirstToken"))


def syntax_tree(path, text, includes=(), defines=()):
    from pyslang.syntax import SyntaxTree

    buffers = Buffers([path.parent, *includes])
    buffers.add(path, text)
    tree = SyntaxTree.fromBuffer(buffers.files[path.resolve()], buffers.manager, buffers.options(defines))
    return buffers, tree


def qt_column(line, byte_column):
    if line.isascii():
        return byte_column
    prefix = line.encode("utf-8")[: max(0, byte_column - 1)].decode("utf-8", "ignore")
    return len(prefix.encode("utf-16-le")) // 2 + 1


def parse(path: Path, text: str, includes=(), defines=()) -> FileInfo:
    from pyslang.syntax import SyntaxKind as K

    res = FileInfo()
    buffers, tree = syntax_tree(path, text, includes, defines)
    sm = buffers.manager
    lines = text.split("\n")
    engine = slang.DiagnosticEngine(sm)

    def line(node):
        loc = node.location if hasattr(node, "location") else node.getFirstToken().location
        return max(1, sm.getLineNumber(sm.getFullyExpandedLoc(loc)))

    for diag in tree.diagnostics:
        if len(res.issues) >= 100:
            break
        loc = sm.getFullyExpandedLoc(diag.location)
        target = path
        if sm.isIncludedFileLoc(loc):
            target = buffers.path(loc.buffer) or path
        row = max(1, sm.getLineNumber(loc))
        col = max(1, sm.getColumnNumber(loc))
        if target == path and row <= len(lines):
            col = qt_column(lines[row - 1], col)
        res.issues.append(
            Issue(
                tr("错误") if diag.isError() else tr("警告"),
                target,
                row,
                buffers.message(engine.formatMessage(diag)),
                col,
                "slang",
            )
        )

    def module_info(node):
        h = node.header
        if not h.name.valueText:
            return
        mod = Module(h.name.valueText, path, line(h.name), max(line(node.getLastToken()), line(h.name)))
        res.modules.append(mod)
        mod.symbols[mod.name] = mod.line
        drivers = defaultdict(dict)
        port_map = {}
        direction, width, signed, dtype = "input", "", False, ""

        def add_port(header, decl):
            nonlocal direction, width, signed, dtype
            if clean(header):
                direct = clean(getattr(header, "direction", None))
                if direct:
                    direction = direct
                data = getattr(header, "dataType", None)
                dtype = clean(data)
                width = "".join(clean(i) for i in getattr(data, "dimensions", []))
                signed = bool(re.search(r"\bsigned\b", dtype))
                if not hasattr(header, "direction"):
                    mod.unsupported.append(tr("接口端口 {0}", clean(decl)))
            name = decl.name.valueText
            if not name:
                return
            unpacked = "".join(clean(i) for i in decl.dimensions)
            port_map[name] = Port(name, direction, width, signed, line(decl.name), unpacked, dtype)
            mod.symbols[name] = line(decl.name)

        def parameter(param):
            if clean(getattr(param, "keyword", None)) == "localparam":
                return
            if param.kind == K.TypeParameterDeclaration:
                mod.unsupported.append(tr("类型参数"))
                return
            for d in parts(getattr(param, "declarators", [])):
                if not hasattr(d, "name"):
                    continue
                name = d.name.valueText
                mod.parameters[name] = clean(d.initializer.expr) if d.initializer else ""
                mod.symbols[name] = line(d.name)

        if h.parameters:
            for item in parts(h.parameters.declarations):
                parameter(item)

        order = []
        if h.ports:
            for port in parts(getattr(h.ports, "ports", [])):
                if port.kind == K.ImplicitAnsiPort:
                    add_port(port.header, port.declarator)
                elif port.kind == K.ImplicitNonAnsiPort:
                    order.append(clean(port.expr))
                else:
                    mod.unsupported.append(tr("复杂端口 ") + clean(port)[:60])
        for item in node.members:
            if item.kind == K.PortDeclaration:
                for decl in parts(item.declarators):
                    add_port(item.header, decl)
            elif item.kind == K.ParameterDeclarationStatement:
                if not h.parameters:
                    parameter(item.parameter)
                for d in parts(getattr(item.parameter, "declarators", [])):
                    if hasattr(d, "name"):
                        mod.symbols[d.name.valueText] = line(d.name)
            elif item.kind in (K.NetDeclaration, K.DataDeclaration):
                for d in parts(item.declarators):
                    if hasattr(d, "name"):
                        mod.symbols.setdefault(d.name.valueText, line(d.name))
        if order:
            mod.ports = [port_map[x] for x in order if x in port_map]
            if len(order) != len(mod.ports):
                mod.unsupported.append(tr("非 ANSI 端口声明不完整"))
        else:
            mod.ports = list(port_map.values())

        def on_instance(item):
            def link(token, role, implicit=False):
                loc = token.location
                if not token.valueText or sm.isMacroLoc(loc) or sm.isIncludedFileLoc(loc):
                    return
                row = line(token)
                if row <= len(lines):
                    col = qt_column(lines[row - 1], sm.getColumnNumber(loc))
                    mod.links.append(Link(item.type.valueText, token.valueText, row, col, role, implicit))

            link(item.type, tr("例化"))
            if item.parameters:
                for parameter in parts(item.parameters.parameters):
                    if parameter.kind == K.NamedParamAssignment:
                        link(parameter.name, tr("传参"))
            for inst in parts(item.instances):
                if inst.decl:
                    name = inst.decl.name.valueText
                    mod.instances.append(Instance(item.type.valueText, name, line(inst.decl.name)))
                    mod.symbols[name] = line(inst.decl.name)
                for port in parts(inst.connections):
                    if port.kind == K.NamedPortConnection:
                        link(port.name, tr("连接"), not bool(port.openParen))

        def on_net(item):
            if clean(item.netType) != "wire":
                return
            for decl in parts(item.declarators):
                if getattr(decl, "initializer", None):
                    res.issues.append(
                        Issue(
                            tr("规范"),
                            path,
                            line(decl.name),
                            tr("wire {0} 在声明时赋值，建议先声明，再单独 assign。", decl.name.valueText),
                            source=tr("编码规范"),
                        )
                    )

        def on_always(block):
            block_line = line(block)

            def record(expr):
                left = clean(expr.left)
                match = re.fullmatch(r"([a-zA-Z_]\w*)\s*(?:\[[^;\]]*\]\s*)*", left)
                if match:
                    drivers[match[1]].setdefault(
                        block.getFirstToken().location.offset, (block_line, line(expr))
                    )

            block.visit(
                lookup_table={K.AssignmentExpression: record, K.NonblockingAssignmentExpression: record}
            )

        node.visit(
            lookup_table={
                K.HierarchyInstantiation: on_instance,
                K.NetDeclaration: on_net,
                K.AlwaysBlock: on_always,
                K.AlwaysFFBlock: on_always,
                K.AlwaysCombBlock: on_always,
                K.AlwaysLatchBlock: on_always,
            }
        )
        for signal, writers in drivers.items():
            if len(writers) > 1:
                locations = "、".join(str(v[0]) for v in writers.values())
                res.issues.append(
                    Issue(
                        tr("规范"),
                        path,
                        list(writers.values())[1][1],
                        tr(
                            "{0} 被多个 always 块赋值（第 {1} 行），请核对分支、位选或存储器写口。",
                            signal,
                            locations,
                        ),
                        source=tr("驱动检查"),
                    )
                )

    tree.root.visit(lookup_table={K.ModuleDeclaration: module_info})
    masked = re.sub(
        r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S
    )
    for n, raw in enumerate(masked.splitlines(), 1):
        if re.search(r"(?<![\w$])\$?clog2\s*\(", raw):
            res.issues.append(
                Issue(
                    tr("规范"),
                    path,
                    n,
                    tr("请填写实际整数位宽，并注释范围、终值、数量和位数依据。"),
                    source=tr("编码规范"),
                )
            )
    return res


def inspect_file(project, path, text=None):
    try:
        if text is None:
            if path.stat().st_size > 8 * 1024 * 1024:
                return FileInfo(
                    [],
                    [
                        Issue(
                            tr("提示"),
                            path,
                            1,
                            tr("超过 8 MiB，仅作为仿真输入，跳过索引。"),
                            source=tr("索引"),
                        )
                    ],
                )
            text = read_source(path)
        if path.suffix.lower() in VHDL:
            return FileInfo(
                [
                    Module(name, path, first, last, symbols=symbols)
                    for name, first, last, symbols in declarations(text)
                ]
            )
        return parse(path, text, project.includes, project.options.defines)
    except Exception as exc:
        return FileInfo([], [Issue(tr("警告"), path, 1, tr("解析失败，{0}", exc), source=tr("索引"))])


def select_sources(project, top, index, overlays=None):
    """Omit independent zero-port benches, retaining packages, helpers and referenced tops."""
    overlays = overlays or {}
    active = project.sources
    if not project.options.isolate_tests or top not in index.modules:
        return active, []
    referenced = {inst.module for mod in index.modules.values() for inst in mod.instances}
    keep, skipped = [], []
    for path in active:
        data = index.files.get(path)
        test_only = bool(
            data
            and data.modules
            and all(
                not m.ports
                and m.name != top
                and m.name not in referenced
                and (tb_name(m.name) or (project.is_tb(path) and m.bench))
                for m in data.modules
            )
        )
        if test_only:
            text = overlays[path] if path in overlays else read_source(path)
            if not re.search(r"\b(?:package|interface|primitive|class)\s+\w+", text):
                skipped.append(project.rel(path))
                continue
        keep.append(path)
    return keep, skipped


class Index:
    def __init__(self, project: Project):
        self.project = project
        self.files: dict[Path, FileInfo] = {}
        self.modules: dict[str, Module] = {}
        self.models: dict[str, Module] = {}
        self.issues: list[Issue] = []
        self.module_hints = None

    def scan(self, cancelled=lambda: False):
        selected = {self.project.path(s) for s in self.project.options.vhdl}
        for p in self.project.files:
            if cancelled():
                break
            if p.suffix.lower() in RTL | HEADERS or p in selected:
                self.files[p] = inspect_file(self.project, p)
        self.rebuild()
        return self

    def rebuild(self):
        # Invalidate display hints even if the module names did not change.
        # A new declaration can have a different path or a renamed port.
        self.module_hints = None
        self.modules.clear()
        self.models.clear()
        self.issues.clear()
        sources = set(self.project.sources)
        selected = {self.project.path(s) for s in self.project.options.vhdl}
        entities = defaultdict(list)
        for file, entry in self.files.items():
            if file in selected and file.suffix.lower() in VHDL:
                self.issues.extend(entry.issues)
                for unit in entry.modules:
                    entities[unit.name.casefold()].append(unit)
                continue
            if file not in sources and file.suffix.lower() not in HEADERS:
                continue
            self.issues.extend(entry.issues)
            for mod in entry.modules:
                if mod.name in self.modules:
                    prior = self.modules[mod.name]
                    self.issues.append(
                        Issue(
                            tr("警告"),
                            file,
                            mod.line,
                            tr("同名模块 {0} 亦见 {1} 第 {2} 行。", mod.name, prior.path.name, prior.line),
                            source=tr("索引"),
                        )
                    )
                else:
                    self.modules[mod.name] = mod
        for key, items in entities.items():
            if len(items) == 1:
                self.models[key] = items[0]
            else:
                self.issues.append(
                    Issue(
                        tr("警告"),
                        items[-1].path,
                        items[-1].line,
                        tr("多个已配置的 VHDL 实体同名  {0}。请核对模型。", items[-1].name),
                        source=tr("索引"),
                    )
                )

    def unit(self, name):
        return self.modules.get(name) or self.models.get(name.casefold())

    def at(self, path, line):
        mods = self.files.get(path, FileInfo()).modules
        return next((m for m in mods if m.line <= line <= m.last), mods[0] if len(mods) == 1 else None)

    def benches(self):
        return [
            m.name for m in self.modules.values() if m.bench or (not m.ports and self.project.is_tb(m.path))
        ]

    def default_top(self, design=False):
        option = self.project.options.design if design else self.project.options.top
        if option:
            return option
        if not design and self.benches():
            return self.benches()[0]
        candidates = [m for m in self.modules.values() if not m.bench]
        children = {i.module for m in candidates for i in m.instances}
        return next((m.name for m in candidates if m.name not in children), next(iter(self.modules), ""))

    def definition(self, name, path, line, column=None):
        mod = self.at(path, line)
        if mod and column is not None:
            link = mod.link_at(name, line, column)
            if link:
                origin = self.unit(link.module)
                if origin and origin.lookup(name):
                    return origin.path, origin.lookup(name)
                return None
            if mod.lookup(name):
                return mod.path, mod.lookup(name)
        if target := self.unit(name):
            return target.path, target.line
        if mod and mod.lookup(name):
            return mod.path, mod.lookup(name)
        return None
