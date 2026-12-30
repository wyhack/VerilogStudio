"""Offline Vivado text report reader. No project scripts, Tcl or Vivado processes."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .i18n import tr
from .storage import decode, digest

NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
SUMMARY_KEYS = (
    "WNS",
    "TNS",
    "setup_failed",
    "setup_total",
    "WHS",
    "THS",
    "hold_failed",
    "hold_total",
    "WPWS",
    "TPWS",
    "pulse_failed",
    "pulse_total",
)
TITLES = (tr("建立 / 恢复"), tr("保持 / 移除"), tr("脉宽"))
LIMIT = 128 * 1024 * 1024
CHECKS = {
    "no_clock": tr("检查寄存器的时钟来源与生成时钟约束。"),
    "constant_clock": tr("确认时钟引脚接常量是否符合预期。"),
    "pulse_width_clock": tr("复核时钟波形、高低电平宽度与器件要求。"),
    "unconstrained_internal_endpoints": tr("存在无最大延时约束的内部端点。先补充或核实约束，再评价裕量。"),
    "no_input_delay": tr("核对输入口外部器件的发起时钟、输出延时和板级延时。"),
    "no_output_delay": tr("核对输出口外部器件的采样时钟、建立保持要求和板级延时。"),
    "multiple_clock": tr("检查时钟选择关系、传播路径与约束定义。"),
    "generated_clocks": tr("核对派生时钟的源引脚、主时钟、分频与倍频关系。"),
    "loops": tr("逐处检查组合反馈环路和被切断的时序弧。"),
    "partial_input_delay": tr("核对输入最小与最大延时，双沿接口还需检查两条边。"),
    "partial_output_delay": tr("核对输出最小与最大延时，双沿接口还需检查两条边。"),
    "latch_loops": tr("检查锁存器的反馈及时间借用。"),
}


@dataclass
class Source:
    name: str
    sha256: str
    kind: str
    tool: str = ""
    design: str = ""
    device: str = ""
    speed: str = ""
    stage: str = ""
    date: str = ""
    command: str = ""


@dataclass
class TimingPath:
    line: int
    state: str
    slack: float | None
    launch: str = ""
    capture: str = ""
    start: str = ""
    end: str = ""
    group: str = ""
    kind: str = ""
    corner: str = ""
    requirement: float | None = None
    delay: float | None = None
    logic: float | None = None
    route: float | None = None
    ratio: float | None = None
    levels: int | None = None
    skew: float | None = None
    uncertainty: float | None = None
    fanout: int | None = None
    net: str = ""

    @property
    def failed(self):
        return self.state == "VIOLATED" or (self.slack is not None and self.slack < 0)

    @property
    def tip(self):
        hints = []
        if self.kind in ("Recovery", "Removal"):
            hints.append(tr("检查异步控制信号的释放时刻、同步器和复位树。"))
        if self.launch and self.capture and self.launch != self.capture:
            hints.append(tr("起止时钟不同，先核查时钟关系及跨域协议。"))
        if self.kind in ("Hold", "Removal"):
            hints.append(tr("复核最小延时、时钟偏差及例外约束。"))
        elif self.ratio is not None and self.ratio >= 70:
            hints.append(tr("布线占比较高，检查物理跨度、扇出和拥塞。"))
        elif self.levels and self.levels >= 6:
            hints.append(tr("定位长组合链，评估增加流水级及对应的有效信号对齐。"))
        return " ".join(hints) or tr("检查路径要求、时钟不确定度与数据延时明细。")


@dataclass
class Report:
    sources: list[Source] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    checks: dict = field(default_factory=dict)
    groups: list[dict] = field(default_factory=list)
    clocks: list[dict] = field(default_factory=list)
    paths: list[TimingPath] = field(default_factory=list)
    resources: list[dict] = field(default_factory=list)
    rules: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    declares_failure: bool = False

    @property
    def violated(self):
        return (
            self.declares_failure
            or any(p.failed for p in self.paths)
            or any(
                (v < 0 if k.isupper() else k.endswith("_failed") and v > 0)
                for row in [self.summary, *self.groups]
                for k, v in row.items()
                if k in SUMMARY_KEYS and v is not None
            )
        )

    @property
    def verdict(self):
        if self.violated:
            return tr("存在时序违例")
        if not self.summary or any(self.summary.get(k) is None for k in SUMMARY_KEYS):
            return tr("汇总不完整")
        if not self.checks or any(self.checks.values()) or self.warnings:
            return tr("汇总未见负裕量，仍需核对")
        return tr("汇总未见负裕量")

    def export(self):
        return {"verdict": self.verdict, "violated": self.violated, **asdict(self)}


def number(token):
    value = token.strip().replace(",", "")
    if not re.fullmatch(NUM, value) or len(value) > 32:
        return None
    return float(value) if "." in value else int(value)


def display(value, places=3, signed=False):
    if value is None:
        return "—"
    return f"{value:+.{places}f}" if signed else f"{value:.{places}f}"


def rtl_term(pin):
    """Best effort search term, never pretend synthesized names are source locations."""
    names = pin.strip().split("/")
    name = names[-2] if len(names) > 1 else names[-1]
    name = re.sub(r"\[[^]]+\]", "", name.rsplit(".", 1)[-1])
    return re.sub(r"_reg(?:_replica)?(?:_\d+)?$", "", name)


def metadata(file, raw, lines):
    info = {}
    for s in lines[:30]:
        match = re.match(r"^\|\s*([\w ]+?)\s*:\s*(.*)", s)
        if match:
            info[match[1].strip()] = match[2].strip()
    cmd = info.get("Command", "")
    kind = cmd.split(" ", 1)[0]
    if not kind:
        prefix = "\n".join(lines[:200]).lower()
        for needle, tag in (
            ("timing summary", "report_timing_summary"),
            ("site type", "report_utilization"),
            ("slack (", "report_timing"),
            ("report methodology", "report_methodology"),
            ("report drc", "report_drc"),
            ("report cdc", "report_cdc"),
        ):
            if needle in prefix:
                kind = tag
                break
    stage = info.get("Design State", "")
    if not stage:
        m = re.search(r"_(routed|placed|synth|synthesized|opted)(?:\.|_)", file.name, re.I)
        stage = m[1].lower() + tr("（按文件名）") if m else ""
    return Source(
        file.name,
        digest(raw),
        kind,
        info.get("Tool Version", "").split(" Build")[0],
        info.get("Design", ""),
        info.get("Device", ""),
        info.get("Speed File", "").split(" ")[0],
        stage,
        info.get("Date", ""),
        cmd[:1024],
    )


def _tables(lines, report, section, start):
    # The clock tables have empty cells. Only consume them when the printed
    # dash ruler lets us recover column boundaries, including hold-only rows.
    n = {
        "Design Timing Summary": 0,
        "Intra Clock Table": 1,
        "Inter Clock Table": 2,
        "Other Path Groups Table": 3,
    }[section]
    head = lines[start]
    if "WNS(ns)" not in head or "TNS(ns)" not in head or start + 2 >= len(lines):
        return
    count = 12 if "WPWS(ns)" in head else 8 if "WHS(ns)" in head else 4
    spans = [m.span() for m in re.finditer(r"-{2,}", lines[start + 1])]
    first = start + 2 if spans else start + 1
    for line in lines[first : first + 10001]:
        if not line.strip() or line.startswith("|") or len(report.groups) >= 10000:
            return
        fields = line.split()
        if n and len(spans) == n + count:
            # Vivado aligns clock names to the left and numeric values to the
            # right. Long names and negative numbers can extend past the dashes.
            edge = max(spans[n - 1][1], spans[n][0] - 3)
            bounds = [s[0] for s in spans[:n]] + [edge] + [s[1] for s in spans[n:]]
            fields = [line[a:b].strip() for a, b in zip(bounds, bounds[1:])]
            if " ".join(fields).split() != line.split() or any(len(v.split()) > 1 for v in fields[n:]):
                fields = line.split()
        if len(fields) != n + count or (n and not fields[0]):
            if n:
                if tr("时钟表存在无法识别的行。") not in report.warnings:
                    report.warnings.append(tr("时钟表存在无法识别的行。"))
                continue
            return
        row = dict(zip(SUMMARY_KEYS, map(number, fields[n:])))
        if not any(v is not None for v in row.values()):
            continue
        if not n:
            report.summary = row
            return
        report.groups.append(
            dict(
                launch=fields[0 if n == 1 else n - 2],
                capture=fields[n - 1],
                group=fields[0] if n == 3 else "",
                **row,
            )
        )


_SLACK = re.compile(r"^Slack\s*(?:\(([^)]+)\))?\s*:\s*(\S*)", re.I)
_CLOCK = re.compile(r"\bclocked by (.*?)\s*(?:\{|$)")
_DELAY = re.compile(rf"logic\s+({NUM})ns.*?route\s+({NUM})ns\s*\(\s*({NUM})%")
_NET = re.compile(r"net\s+\(fo=([\d,]+)[^)]*\)\s+.*\s(\S+)$")
_CLOCK_ROW = re.compile(rf"^(.+?)\s+\{{([^}}]*)\}}\s+({NUM})\s+({NUM})\s*$")
_CHECK = re.compile(r"^\d+\.\s+checking\s+(\w+)\s+\((\d{1,12})\)", re.I)


def _details(report, lines, cancelled):
    p = None
    section = ""
    launch = capture = ""
    at = ""
    datapath = False
    for i, text in enumerate(lines, 1):
        if i % 1024 == 0 and cancelled():
            raise InterruptedError
        line = text.strip()
        if not line:
            continue
        if line.startswith("| ") and not line[2:].lstrip().startswith("---"):
            section = line[2:].strip()
        if "checking " in line and (m := _CHECK.match(line)):
            report.checks[m[1]] = max(report.checks.get(m[1], 0), int(m[2]))
        if line.lower().startswith("timing constraints are not met"):
            report.declares_failure = True
        if "WNS(ns)" in line and section in (
            "Design Timing Summary",
            "Intra Clock Table",
            "Inter Clock Table",
            "Other Path Groups Table",
        ):
            _tables(lines, report, section, i - 1)
        if section == "Clock Summary" and (m := _CLOCK_ROW.match(line)) and len(report.clocks) < 10000:
            report.clocks.append(dict(clock=m[1], waveform=m[2], period=number(m[3]), frequency=number(m[4])))
        if line.startswith("From Clock:"):
            launch = line.partition(":")[2].strip()
            capture = ""
            p = None
        if line.startswith("To Clock:"):
            capture = line.partition(":")[2].strip()
        if m := _SLACK.match(line):
            if len(report.paths) >= 30000:
                report.warnings.append(tr("路径明细超过 30,000 条，仅保留前 30,000 条。"))
                break
            p = TimingPath(i, (m[1] or "UNKNOWN").upper(), number(m[2].removesuffix("ns")), launch, capture)
            report.paths.append(p)
            at, datapath = "", False
            continue
        if p is None:
            continue
        if line.startswith("data arrival time"):
            p = None
            continue
        if datapath and (
            (p.end and line.endswith(" " + p.end)) or (p.fanout is not None and line.startswith("---"))
        ):
            p = None
            continue
        if p.start and line.endswith(" " + p.start):
            datapath = True
        if datapath and "(fo=" in line:
            if m := _NET.search(line):
                count = number(m[1])
                if count is not None and (p.fanout is None or p.fanout < count):
                    p.fanout, p.net = count, m[2]
            continue
        if "clocked by " in line and at and (m := _CLOCK.search(line)):
            setattr(p, at, m[1])
            at = ""
        if ":" not in line:
            continue
        key, _, content = line.partition(":")
        content = content.strip()
        if not content:
            continue
        token = content.split()[0].removesuffix("ns")
        if key == "Source":
            p.start, at = content, "launch"
        elif key == "Destination":
            p.end, at = content, "capture"
        elif key == "Path Group":
            p.group = content
        elif key == "Path Type":
            p.kind, _, p.corner = content.partition(" (")
            p.corner = p.corner.rstrip(")")
            if " at " in p.kind:
                p.corner, p.kind = p.kind, p.kind.split(" at ", 1)[0]
        elif key == "Requirement":
            p.requirement = number(token)
        elif key == "Data Path Delay":
            p.delay = number(token)
            if m := _DELAY.search(content):
                p.logic, p.route, p.ratio = map(number, m.groups())
        elif key == "Logic Levels":
            p.levels = number(token)
        elif key == "Clock Path Skew":
            p.skew = number(token)
        elif key == "Clock Uncertainty":
            p.uncertainty = number(token)
    report.paths.sort(key=lambda v: (v.slack is None, v.slack or 0))


def _supplement(report, source, lines):
    headers = []
    added = 0
    for i, text in enumerate(lines, 1):
        line = text.strip()
        if not line.startswith("|") or not line.endswith("|"):
            continue
        cols = [c.strip() for c in line[1:-1].split("|")]
        keys = [c.lower().strip().replace(" ", "") for c in cols]
        if ("used" in keys and "available" in keys) or "severity" in keys:
            headers = keys
            continue
        if not headers or len(cols) != len(headers):
            continue
        data = dict(zip(headers, cols))
        if "used" in data:
            used, capacity = number(data["used"]), number(data["available"])
            if capacity is None or used is None:
                continue
            percent = data.get("util%", data.get("utilization%", ""))
            if not percent and capacity > 0:
                percent = f"{100 * used / capacity:.2f}"
            report.resources.append(
                dict(
                    name=cols[0].rstrip("*"),
                    used=used,
                    capacity=capacity,
                    percent=percent,
                    file=source.name,
                    line=i,
                )
            )
        else:
            code = next((c for c in cols if re.fullmatch(r"[\w.-]+-\d+", c)), None)
            if not code:
                continue
            amount = next(
                (
                    number(data[k])
                    for k in ("violations", "count", "endpoints", "total", "paths")
                    if k in data
                ),
                None,
            )
            description = next(
                (data[k] for k in ("description", "cdcdescription", "ruledescription") if k in data), ""
            )
            report.rules.append(
                dict(
                    code=code,
                    severity=data["severity"],
                    count=amount,
                    detail=description or " · ".join(cols),
                    file=source.name,
                    line=i,
                )
            )
        added += 1
        if added >= 20000:
            report.warnings.append(source.name + tr(" 行数过多，已截取 20,000 条。"))
            break
    if not added:
        msg = tr("未识别表格，请检查报告格式。")
        if any("violations found: 0" in s.lower() for s in lines[:100]):
            msg = tr("报告列出 0 项违规。")
        report.warnings.append(f"{source.name}  {msg}")


def discover(root):
    """Explicitly suggested reports only, never recurse into user trees."""
    root = Path(root)
    options = [root]
    if root.is_dir():
        options.extend(d for d in root.glob("*.runs/impl_*") if d.is_dir() and not d.is_symlink())
    return sorted(
        (file for d in options[:60] for file in d.glob("*timing_summary*.rpt") if file.is_file()),
        key=lambda f: f.stat().st_mtime_ns,
        reverse=True,
    )[:100]


def adjacent(file):
    file = Path(file)
    prefix = file.name.split("_timing_summary")[0]
    if prefix == file.name or not prefix:
        return []
    result = []
    for name in ("utilization", "methodology", "drc", "cdc"):
        matches = sorted(
            (
                p
                for p in file.parent.glob("*.rpt")
                if p.name.startswith(f"{prefix}_{name}_") or p.name == f"{prefix}_{name}.rpt"
            ),
            key=lambda p: ("routed" in p.name, p.stat().st_mtime_ns),
            reverse=True,
        )
        if matches:
            result.append(matches[0])
    return result


def read_bundle(file, extras=(), cancelled=lambda: False):
    file = Path(file)
    if file.is_dir():
        paths = [x for x in discover(file) if x.parent == file]
        if len(paths) != 1:
            raise ValueError(tr("目录中须有一份 *_timing_summary*.rpt，或请直接选择时序报告。"))
        file = paths[0]
        extras = [*adjacent(file), *extras]
    report = Report()
    inputs = list(dict.fromkeys(Path(x).resolve() for x in [file, *extras]))
    if len(inputs) > 12:
        raise ValueError(tr("一次最多读取 12 份报告。"))
    for i, item in enumerate(inputs):
        if cancelled():
            raise InterruptedError
        if not item.is_file() or item.stat().st_size > LIMIT:
            raise ValueError(item.name + tr(" 无法读取或超过 128 MiB。请缩小报告范围。"))
        with item.open("rb") as f:
            raw = f.read(LIMIT + 1)
        if len(raw) > LIMIT or raw.count(b"\n") > 1_500_000:
            raise ValueError(item.name + tr(" 超出 128 MiB 或 150 万行。"))
        lines = decode(raw)[0].splitlines()
        if any(len(s) > 16384 for s in lines):
            raise ValueError(item.name + tr(" 存在超长行，请选择未损坏的纯文本报告。"))
        meta = metadata(item, raw, lines)
        del raw
        if i == 0:
            _details(report, lines, cancelled)
            if not (report.summary or report.paths):
                raise ValueError(
                    tr(
                        "未识别到时序汇总或路径，请选择 Vivado 英文版 report_timing_summary 或 report_timing 文本。"
                    )
                )
            if not report.checks:
                report.warnings.append(tr("缺少 check_timing 汇总，请另查无约束端点和输入输出延时。"))
            if any(report.summary.get(k) is None for k in SUMMARY_KEYS):
                report.warnings.append(tr("部分汇总项缺失，空白未作为零处理。"))
            if any(p.slack is None or not (p.start and p.end) for p in report.paths):
                report.warnings.append(tr("部分路径缺少起点、终点或裕量，可能未约束或报告被截断。"))
            if " -cells " in meta.command or " -from " in meta.command or " -to " in meta.command:
                report.warnings.append(tr("报告按对象限制了分析范围，请核实是否覆盖完整设计。"))
        else:
            if meta.design and report.sources[0].design and meta.design != report.sources[0].design:
                raise ValueError(tr("{0} 与当前时序报告的设计顶层不同，已停止合并。", item.name))
            if meta.kind not in {"report_methodology", "report_drc", "report_cdc", "report_utilization"}:
                raise ValueError(item.name + tr(" 不是可识别的资源、方法学、DRC 或 CDC 附加报告。"))
            _supplement(report, meta, lines)
        report.sources.append(meta)
        del lines
    return report


def differences(report, previous):
    if not previous:
        return [], []
    a, b = report.sources[0], previous.sources[0]
    caveats = []
    for key, name in [
        ("design", tr("顶层")),
        ("device", tr("器件")),
        ("speed", tr("速度等级")),
        ("stage", tr("阶段")),
        ("tool", tr("工具版本")),
    ]:
        x, y = getattr(a, key), getattr(b, key)
        if not x or not y:
            caveats.append(name + tr("未能核对"))
        elif x != y:
            caveats.append(tr("{0}不同（{1} → {2}）", name, y, x))
    rows = []
    for i, k in enumerate(SUMMARY_KEYS):
        x, y = report.summary.get(k), previous.summary.get(k)
        delta = round(x - y, 6) if x is not None and y is not None else None
        rows.append(dict(metric=k, current=x, previous=y, change=delta))
        if i % 4 == 3 and delta:
            caveats.append(TITLES[i // 4] + tr("的端点数变化"))
    if report.clocks != previous.clocks:
        caveats.append(tr("时钟列表或波形有变化"))
    return rows, caveats
