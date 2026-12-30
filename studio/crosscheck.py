"""Conservative comparison of two independently recorded simulation runs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .i18n import tr
from .runner import STATUS, Result
from .storage import json_data, save_json
from .vcd import Difference, compare, load_vcd


@dataclass
class CrossCheck:
    icarus: Result
    xsim: Result
    rows: list[Difference] = field(default_factory=list)
    state: str = "unknown"
    note: str = ""
    duration_a: str = ""
    duration_b: str = ""
    top_count: int = 0

    @property
    def points(self):
        return sum(d.checked for d in self.rows)

    @property
    def title(self):
        diff = sum(d.differences for d in self.rows)
        label = {
            "matched": tr("所选波形一致"),
            "unchecked": tr("波形一致 · 无完整自检"),
            "unknown": tr("未完成核对"),
            "different": tr("波形有差异"),
            "incomplete": tr("核对范围不完整"),
            "failed": tr("仿真失败"),
        }[self.state]
        if self.rows:
            return tr(
                "{0}    ·    {1} 根信号    ·    {2:,} 个采样点    ·    {3:,} 个差异点",
                label,
                len(self.rows),
                self.points,
                diff,
            )
        return label

    def write(self):
        save_json(
            self.xsim.folder / "crosscheck.json",
            {
                "top": self.icarus.top,
                "icarus": self.icarus.folder.name,
                "xsim": self.xsim.folder.name,
                "state": self.state,
                "summary": self.title,
                "note": self.note,
                "duration_icarus": self.duration_a,
                "duration_xsim": self.duration_b,
                "signals": [asdict(r) for r in self.rows],
                "top_signals": self.top_count,
            },
        )


def inputs(result):
    data = json_data(result.folder / "snapshot.json")
    if not data.get("sha256_utf8_lf") or not data.get("sources") or not isinstance(data.get("options"), dict):
        return None
    data["options"].pop("backend", None)
    data["options"].pop("timeout", None)
    return data


def crosscheck(first: Result, second: Result, cancel=lambda: False, selected=None):
    """Compare only if the RTL, tracked includes, runtime data and run options agree."""
    report = CrossCheck(first, second)
    if first.backend != "Icarus" or second.backend != "XSim" or first.top != second.top:
        report.note = tr("请选择同一顶层的 Icarus 和 XSim 仿真记录。")
        return report
    if any(r.status not in ("passed", "complete") for r in (first, second)):
        report.state = (
            "failed" if any(r.status in ("failed", "timeout") for r in (first, second)) else "unknown"
        )
        report.note = tr(
            "Icarus {0}，XSim {1}。请查看对应运行日志。", STATUS[first.status], STATUS[second.status]
        )
        return report
    left, right = inputs(first), inputs(second)
    if not left or not right or left != right:
        report.note = tr("两次运行的源码快照、数据文件或参数不同，或缺少清单。请保存后重新核对。")
        return report
    if not first.wave or not second.wave:
        report.note = tr("缺少一侧的 VCD 输出，请检查测试文件的波形设置和结束条件。")
        return report
    try:
        trace = load_vcd(first.wave, cancel=cancel)
        other = load_vcd(second.wave, cancel=cancel)
        report.duration_a, report.duration_b = trace.exact(trace.end), other.exact(other.end)
        notes = []
        roots = {
            s.path
            for t in (trace, other)
            for s in t.signals
            if s.path.startswith(first.top + ".") and s.path.count(".") == 1
        }
        if not roots:
            roots = {s.path for s in trace.defaults() + other.defaults()}
            notes.append(tr("无直接顶层信号，使用两份波形的默认信号。"))
        report.top_count = len(roots)
        if selected is None:
            priors = [s.path for s in trace.defaults() + other.defaults() if s.path in roots]
            selected = list(dict.fromkeys(priors + sorted(roots)))[:128]
            if len(roots) > len(selected):
                notes.append(tr("仅核对 {0} 根顶层信号中的前 {1} 根。", len(roots), len(selected)))
        if not selected:
            report.note = tr("没有可核对的信号。")
            return report
        report.rows = compare(trace, other, selected, cancel)
        report.rows.sort(key=lambda d: (d.first_fs is None, d.first_fs or 0, not d.detail))
        for row in report.rows:
            row.detail = row.detail.replace(tr("当前"), "Icarus ").replace(tr("参考"), "XSim ")
        durations_match = trace.end * trace.ticks_fs == other.end * other.ticks_fs
        if not durations_match:
            notes.append(tr("时长不同，仅比较共同范围。"))
        if any(d.differences for d in report.rows):
            report.state = "different"
        elif any(d.detail or not d.checked for d in report.rows) or not durations_match:
            report.state = "incomplete"
        elif first.status == "passed" and second.status == "passed":
            report.state = "matched"
            notes.append(tr("两侧自检通过。"))
        else:
            report.state = "unchecked"
            notes.append(tr("至少一侧未打印自检通过标记。"))
        report.note = "".join(notes)
    except (ValueError, OSError) as exc:
        if isinstance(exc, InterruptedError):
            raise
        report.note = tr("无法完成波形核对。") + str(exc)
    return report
