"""Conservative, instance-aware RTL clock crossing triage using the elaborated slang AST."""

from __future__ import annotations

import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from pyslang import ast as a

from .i18n import tr
from .insights import grid, page, write_pack
from .semantic import analyze
from .storage import digest

K = a.SymbolKind
E = a.ExpressionKind
LIMIT = 30000
TIPS = {
    tr("多处驱动"): tr("按同一寄存器汇总写入。请核实切片、数组与生成块，确认每个寄存器只由一个时序块写入。"),
    tr("直接采样"): tr("未发现独占的后级同步寄存器。核对时钟关系和脉冲宽度，窄脉冲要检查握手或事件传递。"),
    tr("首级多扇出"): tr("同步首级还被其他逻辑读取，检查分叉、同步链独占与多路径汇聚。"),
    tr("存储阵列"): tr("检查独立读写时钟、读写碰撞、地址同步和空满判定，并核对推断的存储原语。"),
    tr("多位数据"): tr("检查各位的一致性与稳定窗口。对照握手、异步 FIFO 或格雷编码及其约束。"),
    tr("组合路径"): tr("信号经过运算或选择逻辑后被异域采样，检查毛刺、控制条件和源端寄存。"),
    tr("同步链候选"): tr("结构上存在同一接收时钟的连续两级采样。请核对 ASYNC_REG、脉宽、时钟关系与布局。"),
    tr("异步控制"): tr("寄存器输出进入另一时钟域的异步控制端，检查复位解除策略和恢复、移除时序。"),
    tr("相反边沿"): tr("同一时钟的不同边沿，核对占空比及半周期的建立保持时间。"),
    tr("外部输入"): tr("输入没有可追溯的内部发起寄存器，需结合器件接口和输入延时约束判断来源。"),
}


@dataclass(frozen=True)
class Site:
    file: str = ""
    line: int = 0

    def title(self):
        return f"{self.file}:{self.line}" if self.file else "—"


@dataclass(frozen=True)
class Finding:
    level: str
    kind: str
    src: str
    dst: str
    source_clock: str
    target_clock: str
    width: int
    source: Site
    target: Site
    via: tuple[str, ...] = ()
    note: str = ""

    @property
    def tip(self):
        return TIPS[self.kind]


@dataclass
class Review:
    top: str
    files: dict = field(default_factory=dict)
    domains: dict = field(default_factory=dict)
    results: list[Finding] = field(default_factory=list)
    gaps: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    other_errors: list[str] = field(default_factory=list)
    instances: int = 0
    registers: int = 0
    limited: bool = False

    @property
    def high(self):
        return sum(f.level == tr("优先") for f in self.results)

    @property
    def cross(self):
        return sum(f.kind not in (tr("多处驱动"), tr("外部输入"), tr("相反边沿")) for f in self.results)

    @property
    def description(self):
        status = tr("    ·    结果有缺口") if self.limited or self.gaps or self.errors else ""
        return (
            tr(
                "{0}    ·    {1} 个采样边沿    ·    {2} 个寄存器对象    ·    跨域 {3}    ·    优先 {4}",
                self.top,
                len(self.domains),
                self.registers,
                self.cross,
                self.high,
            )
            + status
        )


@dataclass
class Write:
    name: str
    width: int
    block: int
    site: Site
    clock: str = ""
    edge: str = ""
    reset: set = field(default_factory=set)
    inputs: set = field(default_factory=set)
    direct: set = field(default_factory=set)
    complex: set = field(default_factory=set)
    attrs: bool = False
    partial: bool = False
    array: bool = False
    shift: str = ""

    @property
    def domain(self):
        return self.clock + " " + self.edge if self.clock else tr("组合逻辑")


def scalar(expr):
    while isinstance(expr, a.ConversionExpression) and expr.type.bitWidth == expr.operand.type.bitWidth:
        expr = expr.operand
    if isinstance(expr, a.ValueExpressionBase) and isinstance(expr.symbol, (a.VariableSymbol, a.NetSymbol)):
        return expr.symbol.hierarchicalPath
    return ""


def refs(expr):
    if expr is None:
        return set()
    direct = scalar(expr)
    if direct:
        return {direct}
    found = set()

    def take(e):
        if key := scalar(e):
            found.add(key)

    expr.visit(lookup_table={E.NamedValue: take, E.HierarchicalValue: take})
    return found


def targets(expr):
    if isinstance(expr, a.ConcatenationExpression):
        for item in expr.operands:
            yield from targets(item)
        return
    sels = set()
    part = False
    while isinstance(expr, (a.ElementSelectExpression, a.RangeSelectExpression, a.MemberAccessExpression)):
        if isinstance(expr, a.ElementSelectExpression):
            sels.update(refs(expr.selector))
        elif isinstance(expr, a.RangeSelectExpression):
            sels |= refs(expr.left) | refs(expr.right)
        part = True
        expr = expr.value
    if scalar(expr) and isinstance(expr, a.ValueExpressionBase):
        yield expr.symbol, sels, part


def first_guards(stmt):
    while True:
        if isinstance(stmt, a.BlockStatement):
            stmt = stmt.body
        elif isinstance(stmt, a.StatementList) and len(stmt.list) == 1:
            stmt = stmt.list[0]
        elif isinstance(stmt, a.ConditionalStatement):
            return set().union(*(refs(c.expr) for c in stmt.conditions))
        else:
            return set()


def writers(stmt, guards=frozenset()):
    if stmt is None:
        return
    if isinstance(stmt, a.BlockStatement):
        yield from writers(stmt.body, guards)
    elif isinstance(stmt, a.StatementList):
        for child in stmt.list:
            yield from writers(child, guards)
    elif isinstance(stmt, a.ConditionalStatement):
        active = guards.union(*(refs(c.expr) for c in stmt.conditions))
        yield from writers(stmt.ifTrue, active)
        yield from writers(stmt.ifFalse, active)
    elif isinstance(stmt, a.CaseStatement):
        active = guards | refs(stmt.expr)
        for item in stmt.items:
            more = active.union(*(refs(e) for e in item.expressions))
            yield from writers(item.stmt, more)
        yield from writers(stmt.defaultCase, active)
    elif isinstance(stmt, a.ForLoopStatement):
        yield from writers(stmt.body, guards | refs(stmt.stopExpr))
    elif isinstance(stmt, a.ExpressionStatement) and isinstance(stmt.expr, a.AssignmentExpression):
        yield stmt.expr, guards
    elif not isinstance(stmt, (a.EmptyStatement, a.ExpressionStatement)):
        yield None, guards


class Circuit:
    def __init__(self, project, top, cancel):
        self.project = project
        self.cancel = cancel
        self.review = Review(top)
        self.inputs = {}
        self.outputs = set()
        self.locations = {}
        self.drivers = defaultdict(list)
        self.regs = defaultdict(list)
        self.links = defaultdict(dict)
        self.blocks = 0
        self.depth = 0
        self.operations = 0

    def gap(self, name):
        r = self.review
        r.gaps[name] = r.gaps.get(name, 0) + 1

    def check(self):
        if self.cancel():
            raise InterruptedError
        if self.blocks > 180000 or len(self.drivers) > 240000:
            raise ValueError(tr("所选顶层的时序块或连接规模过大。请缩小设计顶层后分模块检查。"))

    def site(self, loc):
        mgr = self.buffers.manager
        loc = mgr.getFullyExpandedLoc(loc)
        if not loc or not loc.buffer:
            return Site()
        key = loc.buffer.id
        if key not in self.locations:
            path = self.buffers.path(loc.buffer)
            self.locations[key] = self.project.rel(path) if path else ""
        return Site(self.locations[key], max(1, mgr.getLineNumber(loc)))

    def connect(self, dst, values, direct=""):
        for key in values:
            if key != dst:
                # If one route contains logic, do not collapse it into a wire alias.
                self.links[dst][key] = self.links[dst].get(key, True) and key == direct

    def instance(self, o):
        self.site(o.definition.location)
        self.check()
        self.review.instances += 1
        if self.review.instances > 50000:
            raise ValueError(tr("实例数量超过 50,000。请在更小的设计顶层运行。"))
        if o.hierarchicalPath == self.review.top:
            for port in o.body.portList:
                if isinstance(port, a.PortSymbol) and port.internalSymbol:
                    name = port.internalSymbol.hierarchicalPath
                    if port.direction == a.ArgumentDirection.In:
                        self.inputs[name] = (self.site(port.location), port.type.bitWidth)
                    elif port.direction == a.ArgumentDirection.Out:
                        self.outputs.add(name)
        for connection in o.portConnections:
            port = connection.port
            expr = connection.expression
            if expr is None:
                continue
            if not isinstance(port, a.PortSymbol) or port.internalSymbol is None:
                self.gap(tr("接口端口或复合端口"))
                continue
            child = port.internalSymbol.hierarchicalPath
            if port.direction == a.ArgumentDirection.In:
                self.connect(child, refs(expr), scalar(expr))
            elif port.direction == a.ArgumentDirection.Out:
                while isinstance(expr, a.ConversionExpression):
                    expr = expr.operand
                if not isinstance(expr, a.AssignmentExpression):
                    self.gap(tr("非简单的输出连接"))
                    continue
                for target, sel, part in targets(expr.left):
                    self.connect(
                        target.hierarchicalPath,
                        {child} | sel,
                        child if not part and scalar(expr.left) else "",
                    )
            else:
                self.gap(tr("双向端口"))

    def procedural(self, proc):
        self.check()
        self.blocks += 1
        if proc.procedureKind in (a.ProceduralBlockKind.Initial, a.ProceduralBlockKind.Final):
            return a.VisitAction.Skip
        if proc.procedureKind == a.ProceduralBlockKind.AlwaysLatch:
            self.gap(tr("锁存器过程"))
            return a.VisitAction.Skip
        clock = edge = ""
        reset = set()
        body = proc.body
        if isinstance(body, a.TimedStatement):
            control = body.timing
            body = body.stmt
            if not isinstance(control, (a.SignalEventControl, a.EventListControl, a.ImplicitEventControl)):
                self.gap(tr("非边沿延时或过程控制"))
                return a.VisitAction.Skip
            events = control.events if isinstance(control, a.EventListControl) else [control]
            active = [e for e in events if isinstance(e, a.SignalEventControl) and e.edge != a.EdgeKind.None_]
            if active:
                if len(active) > 1:
                    reset = first_guards(body) & {scalar(e.expr) for e in active}
                    active = [e for e in active if scalar(e.expr) not in reset]
                if (
                    len(active) != 1
                    or not scalar(active[0].expr)
                    or active[0].edge not in (a.EdgeKind.PosEdge, a.EdgeKind.NegEdge)
                    or active[0].iffCondition is not None
                ):
                    self.gap(tr("复合时钟或无法区分时钟与异步复位"))
                    return a.VisitAction.Skip
                clock = scalar(active[0].expr)
                edge = "↑" if active[0].edge == a.EdgeKind.PosEdge else "↓"
        elif proc.procedureKind in (a.ProceduralBlockKind.AlwaysFF, a.ProceduralBlockKind.Always):
            self.gap(tr("未识别时序块的边沿"))
            return a.VisitAction.Skip
        entries = {}
        for stmt, guards in writers(body):
            if stmt is None:
                self.gap(tr("未展开的过程语句"))
                continue
            self.assignment(entries, stmt, guards, clock, edge, reset)
        self.complete(entries)
        return a.VisitAction.Skip

    def assignment(self, entries, stmt, guards, clock, edge, reset):
        rhs = refs(stmt.right)
        direct = scalar(stmt.right)
        for sym, selectors, part in targets(stmt.left):
            key = sym.hierarchicalPath
            loc = self.site(stmt.left.sourceRange.start)
            if key not in entries:
                attrs = self.comp.getAttributes(sym)
                mark = any(
                    attr.name.upper() == "ASYNC_REG"
                    and (
                        str(attr.value.convertToStr()).strip('"').upper() == "TRUE"
                        or str(attr.value) in ("1", "1'b1", "32'd1")
                    )
                    for attr in attrs
                )
                typ = sym.type
                while typ.isUnpackedArray and typ.arrayElementType is not None:
                    typ = typ.arrayElementType
                entries[key] = Write(
                    key,
                    typ.bitWidth,
                    self.blocks,
                    loc,
                    clock,
                    edge,
                    reset,
                    attrs=mark,
                    array=sym.type.isUnpackedArray,
                )
            w = entries[key]
            if rhs:
                w.site = loc
                if (
                    w.attrs
                    and w.width == 2
                    and not w.array
                    and not part
                    and isinstance(stmt.right, a.ConcatenationExpression)
                    and len(stmt.right.operands) == 2
                ):
                    bits = stmt.right.operands
                    for n, end in enumerate([sym.type.fixedRange.right, sym.type.fixedRange.left]):
                        tap, src = bits[n], bits[1 - n]
                        if (
                            isinstance(tap, a.ElementSelectExpression)
                            and scalar(tap.value) == key
                            and tap.selector.constant is not None
                            and str(tap.selector.constant) == str(end)
                            and src.type.bitWidth == 1
                            and scalar(src)
                        ):
                            w.shift = scalar(src)
            w.partial |= part
            control = (selectors | guards) - reset
            w.inputs.update(rhs | control)
            if direct and not part and not control and scalar(stmt.left) and stmt.op is None:
                w.direct.add(direct)
            else:
                w.complex.update(rhs)
            w.complex.update(control)

    def complete(self, entries):
        for key, w in entries.items():
            self.drivers[key].append(w)
            if w.clock:
                self.regs[key].append(w)
            else:
                simple = next(iter(w.direct)) if len(w.inputs) == 1 and w.direct and not w.complex else ""
                self.connect(key, w.inputs, simple)

    def continuous(self, node):
        self.check()
        self.blocks += 1
        stmt = node.assignment
        if isinstance(stmt, a.AssignmentExpression):
            entries = {}
            self.assignment(entries, stmt, set(), "", "", set())
            self.complete(entries)
        else:
            self.gap(tr("未识别的连续赋值"))
        return a.VisitAction.Skip

    def net(self, sym):
        if sym.initializer is not None:
            self.connect(sym.hierarchicalPath, refs(sym.initializer), scalar(sym.initializer))

    def collect(self, comp, buffers):
        self.comp = comp
        self.buffers = buffers
        try:
            selected = next((s for s in comp.getRoot().topInstances if s.name == self.review.top), None)
            if selected is None:
                raise ValueError(tr("未能展开所选顶层。请检查拼写、编译顺序和宏定义。"))
            selected.visit(
                lookup_table={
                    K.Instance: self.instance,
                    K.ProceduralBlock: self.procedural,
                    K.ContinuousAssign: self.continuous,
                    K.Net: self.net,
                    K.GenerateBlock: lambda g: a.VisitAction.Skip if g.isUninstantiated else None,
                    K.PrimitiveInstance: lambda s: self.gap(tr("原语内部路径")),
                }
            )
            for path, body in buffers.texts.items():
                self.review.files[self.project.rel(path)] = digest(body.encode("utf-8"))
        finally:
            self.comp = self.buffers = None

    def root_net(self, key):
        seen = set()
        while key not in seen and key not in self.regs:
            seen.add(key)
            ls = self.links.get(key)
            if not ls or len(ls) != 1 or not next(iter(ls.values())):
                break
            key = next(iter(ls))
        return key

    def origins(self, key):
        stack = [(key, (), False)]
        visited = set()
        while stack:
            obj, path, logic = stack.pop()
            if (obj, logic) in visited:
                continue
            visited.add((obj, logic))
            self.operations += 1
            if self.operations > 3_000_000:
                self.review.limited = True
                return
            if len(visited) > 4096 or len(path) > 48:
                self.gap(tr("组合追踪超过 48 跳或 4096 个节点"))
                return
            if obj in self.regs or obj in self.inputs:
                yield obj, path, logic
                continue
            for name, direct in self.links.get(obj, {}).items():
                stack.append((name, (*path, obj), logic or not direct))

    def perform(self):
        r = self.review
        r.registers = len(self.regs)
        for name, drivers in self.drivers.items():
            for w in drivers:
                if not w.clock:
                    continue
                w.clock = self.root_net(w.clock)
                r.domains[w.domain] = r.domains.get(w.domain, 0) + 1
            if len(drivers) > 1 and name in self.regs:
                first = drivers[0]
                for w in drivers[1:]:
                    if len(r.results) >= LIMIT:
                        r.limited = True
                        return
                    r.results.append(
                        Finding(
                            tr("优先"),
                            tr("多处驱动"),
                            name,
                            name,
                            first.domain,
                            w.domain,
                            w.width,
                            first.site,
                            w.site,
                            note=tr("涉及不同切片或数组时需逐项确认。") if w.partial or first.partial else "",
                        )
                    )
        pending = []
        external = []
        sinks = defaultdict(dict)
        for name in sorted(self.outputs):
            for origin, path, logic in self.origins(name):
                sinks[origin]["@output " + name] = None
        for values in self.regs.values():
            self.check()
            for w in values:
                if self.operations > 3_000_000 or len(pending) >= 70000:
                    r.limited = True
                    break
                found = {}
                for dep in sorted(w.inputs | w.reset):
                    for origin, path, logic in self.origins(dep):
                        if origin == w.name:
                            continue
                        logic |= dep not in w.direct or dep in w.complex or len(w.inputs) > 1
                        reset = dep in w.reset
                        key = (origin, reset)
                        if key not in found or (logic and not found[key][1]):
                            found[key] = (path, logic)
                for (origin, reset), (path, logic) in found.items():
                    if origin in self.inputs:
                        if not reset:
                            if len(external) < LIMIT:
                                loc, width = self.inputs[origin]
                                external.append(
                                    Finding(
                                        tr("来源待定"),
                                        tr("外部输入"),
                                        origin,
                                        w.name,
                                        tr("顶层输入"),
                                        w.domain,
                                        width,
                                        loc,
                                        w.site,
                                        tuple(reversed(path)),
                                    )
                                )
                            else:
                                r.limited = True
                        continue
                    sinks[origin][w.name] = w if not logic and not reset and w.width == 1 else None
                    for prior in self.regs[origin]:
                        if prior.domain == w.domain:
                            continue
                        pending.append((prior, w, path, logic, reset))
        for prev, w, path, logic, reset in pending:
            if len(r.results) >= LIMIT:
                r.limited = True
                break
            notes = []
            level = tr("优先")
            next_nodes = sinks.get(w.name, {})
            chain = [v for v in next_nodes.values() if v and v.domain == w.domain and v.name != w.name]
            if reset:
                kind = tr("异步控制")
            elif w.clock == prev.clock:
                kind, level = tr("相反边沿"), tr("复核")
            elif prev.array or w.array:
                kind = tr("存储阵列")
                notes.append(tr("按数组元素计位宽。发起端 {0} 位，接收端 {1} 位。", prev.width, w.width))
            elif w.shift and prev.width == 1 and self.root_net(w.shift) == prev.name:
                kind, level = tr("同步链候选"), tr("复核")
                notes.append(tr("检测到带 ASYNC_REG 的两位移位同步结构。检查首级位是否还被其他逻辑读取。"))
            elif w.width != 1 or prev.width != 1:
                kind = tr("多位数据")
                if logic:
                    notes.append(tr("涉及组合运算、选择或控制条件。"))
                notes.append(
                    tr("发起对象 {0} 位，接收对象 {1} 位。切片按整个对象统计。", prev.width, w.width)
                )
            elif logic:
                kind = tr("组合路径")
            elif len(next_nodes) > 1:
                kind = tr("首级多扇出")
                notes.append(tr("首级扇出涉及 {0} 个接收对象或输出端口。", len(next_nodes)))
            elif len(chain) == 1 and len(self.drivers[w.name]) == len(self.drivers[chain[0].name]) == 1:
                kind, level = tr("同步链候选"), tr("复核")
                notes.append(tr("第二级  ") + chain[0].name + "  " + chain[0].site.title())
                notes.append(
                    tr("两级均检测到 ASYNC_REG。")
                    if w.attrs and chain[0].attrs
                    else tr("未能确认两级都有 ASYNC_REG。")
                )
            else:
                kind = tr("直接采样")
            r.results.append(
                Finding(
                    level,
                    kind,
                    prev.name,
                    w.name,
                    prev.domain,
                    w.domain,
                    prev.width,
                    prev.site,
                    w.site,
                    tuple(reversed(path)),
                    " ".join(notes),
                )
            )
        if len(external) + len(r.results) > LIMIT:
            r.limited = True
        r.results.extend(external[: max(0, LIMIT - len(r.results))])
        order = {tr("优先"): 0, tr("复核"): 1, tr("来源待定"): 2}
        r.results.sort(key=lambda f: (order[f.level], f.kind, f.source_clock, f.target_clock, f.dst, f.src))


def inspect(project, top, memory=None, index=None, cancel=lambda: False):
    circuit = Circuit(project, top, cancel)
    report = circuit.review
    info = analyze(project, top, memory, index, cancel, on_elaborated=circuit.collect)
    seen_files = set(circuit.locations.values())
    for i in info.issues:
        if i.kind != tr("错误"):
            continue
        name = project.rel(i.path) if i.path else ""
        dst = report.errors if not name or name in seen_files or not seen_files else report.other_errors
        dst.append(f"{name}:{i.line}  {i.message}")
    report.limited |= info.limited
    circuit.perform()
    if not report.registers:
        circuit.gap(tr("未识别到边沿触发寄存器"))
    return report


CAVEAT = tr(
    "基于展开后的 Verilog / SystemVerilog 追踪。未读取 XDC 和板级时序，时钟名不同不一定异步。按寄存器对象汇总，切片、RAM、原语、IP 黑盒及函数内部依赖需另查。同步链候选仍需核对协议与物理实现。"
)


def export(root, r):
    warnings = [CAVEAT]
    if r.errors or r.other_errors:
        warnings.append(
            tr(
                "追踪实例文件中有 {0} 项展开错误，编译集其他文件中有 {1} 项错误。请检查分析范围。",
                len(r.errors),
                len(r.other_errors),
            )
        )
    if r.gaps:
        warnings.append("  ·  ".join(f"{k} × {n}" for k, n in r.gaps.items()))
    if r.limited:
        warnings.append(tr("结果达到分析上限，请分子模块复查。"))
    head = [
        tr("级别"),
        tr("类型"),
        tr("发起时钟"),
        tr("捕获时钟"),
        tr("源位宽"),
        tr("发起对象"),
        tr("接收对象"),
        tr("源位置"),
        tr("目标位置"),
        tr("经过"),
        tr("说明"),
        tr("排查建议"),
    ]
    rows = [
        [
            v.level,
            v.kind,
            v.source_clock,
            v.target_clock,
            v.width,
            v.src,
            v.dst,
            v.source.title(),
            v.target.title(),
            " → ".join(v.via),
            v.note,
            v.tip,
        ]
        for v in r.results
    ]
    view = page(
        tr("RTL 时钟域检查"),
        r.top,
        [r.description],
        warnings,
        [
            grid(tr("时钟域"), [tr("采样边沿"), tr("写入数")], r.domains.items()),
            grid(
                tr("编译集中的其他错误"),
                [tr("未映射到已追踪实例文件的诊断")],
                [[msg] for msg in r.other_errors],
            ),
            grid(tr("展开错误"), [tr("错误与位置")], [[msg] for msg in r.errors]),
            grid(tr("发现的路径"), head, rows, lambda row: row[0] == tr("优先")),
            grid(tr("分析输入"), [tr("相对路径"), tr("规范化文本 SHA-256")], r.files.items()),
        ],
        tr("请在确认时钟关系和传递协议后再决定是否修改设计。"),
    )
    return write_pack(
        root,
        "cdc",
        dict(format="VerilogStudio.cdc.1", **asdict(r), tips=TIPS, scope=CAVEAT),
        view,
        head,
        rows,
    )


def command(path, out, top):
    from .project import Project

    try:
        project = Project.open(Path(path))
        top = top or project.options.design
        if not top:
            raise ValueError(tr("请选择设计顶层 --top MODULE。"))
        r = inspect(project, top)
        file = export(out, r)
        if sys.stdout:
            print(r.description, file)
        return 1 if r.high else 3 if (r.gaps or r.errors or r.other_errors or r.limited or r.results) else 0
    except (OSError, ValueError) as exc:
        if sys.stderr:
            print(exc, file=sys.stderr)
        return 2
