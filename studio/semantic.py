"""Optional in-memory elaboration of the active top. No code or simulator is executed."""

from __future__ import annotations

from dataclasses import dataclass

import pyslang as slang

from .buffers import Buffers
from .hdl import Index, Issue, inspect_file, qt_column, select_sources
from .i18n import tr
from .project import HEADERS, RTL

DESCRIPTIONS = {
    "WidthTruncate": tr("赋值会截断高位"),
    "WidthExpand": tr("赋值发生位宽扩展"),
    "PortWidthTruncate": tr("端口连接会截断高位"),
    "PortWidthExpand": tr("端口连接发生位宽扩展"),
    "PortDoesNotExist": tr("端口名不存在"),
    "ImplicitNet": tr("出现隐式连线，请检查拼写和声明"),
    "UndeclaredIdentifier": tr("标识符未声明"),
    "UnconnectedOutputPort": tr("输出端口未连接"),
    "UnconnectedInputPort": tr("输入端口未连接"),
    "SignConversion": tr("有符号与无符号类型转换"),
    "ArithOpMismatch": tr("算术操作数类型不一致"),
    "UnknownModule": tr("缺少模块定义或仿真模型"),
    "MissingTimeScale": tr("时间单位未统一"),
    "MultipleAlwaysAssigns": tr("多个过程驱动同一个信号"),
    "InvalidSelectIndex": tr("选择的位超出范围"),
    "IndexOOB": tr("索引超出范围"),
}


@dataclass
class Analysis:
    top: str
    files: int
    issues: list[Issue]
    skipped: list[str]
    limited: bool = False

    @property
    def errors(self):
        return sum(i.kind == tr("错误") for i in self.issues)

    @property
    def summary(self):
        limit = tr(" · 已限量") if self.limited else ""
        return (
            tr(
                "语义检查  {0}    ·    {1} 错误    ·    {2} 警告",
                self.top,
                self.errors,
                len(self.issues) - self.errors,
            )
            + limit
        )


def analyze(project, top, memory=None, index=None, cancel=lambda: False, *, capture=None, on_elaborated=None):
    from pyslang.ast import Compilation, CompilationOptions
    from pyslang.syntax import SyntaxTree

    def check():
        if cancel():
            raise InterruptedError()

    check()
    memory = memory or {}
    inputs = {p: t for p, t in memory.items() if p.suffix.lower() in RTL | HEADERS}
    idx = Index(project)
    if index:
        idx.files = dict(index.files)
    else:
        idx.scan(cancel)
    for path, text in inputs.items():
        check()
        idx.files[path] = inspect_file(project, path, text)
    idx.rebuild()
    order, skipped = select_sources(project, top, idx, inputs)
    if not top or not order:
        raise ValueError(tr("请先选择顶层并加入参与编译的设计文件。"))
    buffers = Buffers(project.includes, inputs, cancel)
    opts = buffers.options(project.options.defines)
    elaboration = CompilationOptions()
    elaboration.topModules = {top}
    if on_elaborated:
        from pyslang.ast import CompilationFlags

        # Analyses that retain hierarchical paths require a distinct body per instance.
        elaboration.flags |= CompilationFlags.DisableInstanceCaching
    elaboration.errorLimit = 250
    opts.compilationOptions = elaboration
    manager = buffers.manager
    compiler = Compilation(opts)
    # Assign the entire set first so even a nested include sees the unsaved buffer.
    texts = buffers.texts
    for path in order:
        check()
        buffers.add(path)
    for path in order:
        check()
        compiler.addSyntaxTree(SyntaxTree.fromBuffer(buffers.files[path], manager, opts))
    engine = slang.DiagnosticEngine(manager)
    issues = []
    seen = set()
    limited = False
    cache = {}
    check()
    for diagnostic in compiler.getAllDiagnostics():
        check()
        code = str(diagnostic.code).removeprefix("DiagCode(").removesuffix(")")
        if code == "NewlineEOF":
            continue
        location = manager.getFullyExpandedLoc(diagnostic.location)
        path = None
        line, col = 0, 1
        if location and location.buffer:
            path = buffers.path(location.buffer)
            if path:
                line = max(1, manager.getLineNumber(location))
                col = max(1, manager.getColumnNumber(location))
                if path in texts:
                    if path not in cache:
                        cache[path] = texts[path].split("\n")
                    if line <= len(cache[path]):
                        col = qt_column(cache[path][line - 1], col)
        reason = buffers.message(engine.formatMessage(diagnostic))
        if code in DESCRIPTIONS:
            reason = DESCRIPTIONS[code] + "  ·  " + reason
        issue = Issue(
            tr("错误") if diagnostic.isError() else tr("警告"), path, line, reason, col, tr("语义检查")
        )
        if issue not in seen:
            seen.add(issue)
            issues.append(issue)
        if len(issues) >= 1000:
            limited = True
            break
    check()
    if capture is not None:
        capture.update(texts)
    if on_elaborated and not compiler.hasFatalErrors:
        on_elaborated(compiler, buffers)
    return Analysis(top, len(order), issues, skipped, limited or compiler.hasFatalErrors)
