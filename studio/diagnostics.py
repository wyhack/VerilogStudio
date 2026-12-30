"""Persist bounded, grouped local diagnostics with paths relative to the active project."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from .hdl import Issue
from .i18n import display_label, stored_label, tr
from .storage import json_data, save_json

LIMIT = 4096
MAX_TEXT = 3200
SCHEMA = "VerilogStudio.issues.1"
CODE = re.compile(r"\[([A-Za-z0-9_ ]{1,32}\s+\d{1,5}-\d{1,8})\]")


@dataclass
class Collection:
    counts: dict[Issue, int] = field(default_factory=dict)
    omitted: int = 0

    def add(self, issue, copies=1):
        if len(issue.message) > MAX_TEXT:
            issue = replace(issue, message=issue.message[:MAX_TEXT] + "…")
        if issue in self.counts:
            self.counts[issue] += copies
        elif len(self.counts) < LIMIT or (issue.kind == tr("错误") and len(self.counts) < LIMIT + 256):
            self.counts[issue] = copies
        else:
            self.omitted += copies

    def merge(self, other):
        for item, n in other.counts.items():
            self.add(item, n)
        self.omitted += other.omitted

    @property
    def total(self):
        return sum(self.counts.values()) + self.omitted

    def persist(self, folder, project):
        def pack(i, count):
            return {
                "kind": stored_label(i.kind),
                "path": project.rel(i.path) if i.path else "",
                "line": i.line,
                "column": i.column,
                "source": stored_label(i.source),
                "message": i.message,
                "occurrences": count,
            }

        save_json(
            folder / "diagnostics.json",
            {
                "format": SCHEMA,
                "omitted": self.omitted,
                "items": [pack(issue, n) for issue, n in self.counts.items()],
            },
        )

    @classmethod
    def read(cls, folder, project):
        p = folder / "diagnostics.json"
        if not p.is_file() or p.is_symlink() or p.stat().st_size > 64 * 1024 * 1024:
            raise ValueError(tr("这次记录缺少可读的诊断快照。"))
        data = json_data(p)
        raw = data.get("items")
        if data.get("format") != SCHEMA or not isinstance(raw, list) or len(raw) > LIMIT + 256:
            raise ValueError(tr("诊断快照格式不正确。"))

        def number(value, limit=10**9):
            if type(value) != int or not 0 <= value <= limit:
                raise ValueError(tr("诊断记录数值不正确。"))
            return value

        items = cls(omitted=number(data.get("omitted", 0)))
        active = {project.rel(f): f for f in project.files}
        for row in raw:
            if not isinstance(row, dict) or not all(
                isinstance(row.get(k), str) for k in ("path", "kind", "message", "source")
            ):
                raise ValueError(tr("诊断快照缺少字段。"))
            path = active.get(row["path"])
            msg = row["message"]
            if not path and row["path"]:
                name = Path(row["path"])
                if (
                    not name.anchor
                    and ".." not in name.parts
                    and len(row["path"]) <= 2048
                    and not any(x in row["path"] for x in (":", "\x00"))
                    and not name.is_reserved()
                    and name.suffix.lower()
                    in (".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl", ".inc", ".xdc", ".sdc")
                ):
                    target = project.path(name)
                    if target.is_relative_to(project.root):
                        path = target
                if not path:
                    msg = f"{row['path']}    {msg}"
            copies = number(row.get("occurrences", 1))
            if not copies or len(row["kind"]) > 24 or len(row["source"]) > 120:
                raise ValueError(tr("诊断内容或出现次数无效。"))
            items.add(
                Issue(
                    display_label(row["kind"]),
                    path,
                    number(row.get("line")),
                    msg,
                    number(row.get("column", 1)),
                    display_label(row["source"]),
                ),
                copies,
            )
        return items


PRIORITY = {tr("错误"): 0, tr("警告"): 1, tr("规范"): 2, tr("提示"): 3}
RULE_HINTS = {
    "VRFC 10-3283": (
        tr("索引越界"),
        tr("核对信号实际声明范围，逐个代入参数、生成分支及上下限。越界读可能产生未知值。"),
    ),
    "VRFC 10-3380": (
        tr("声明顺序"),
        tr("检查信号的声明顺序与作用域，尤其要核对先引用后声明和同名隐式网络。"),
    ),
    "VRFC 10-8389": (
        tr("端口位宽"),
        tr("核对 VHDL 实体的端口范围和 Verilog 连接的位数、符号与端序。检查是否有隐含截断或扩展。"),
    ),
    "VRFC 10-2938": (tr("隐式声明"), tr("先核对信号拼写和声明顺序，确认隐式网络是否影响位宽或驱动来源。")),
    "VRFC 10-5021": (tr("未连接端口"), tr("先确认输入是否悬空。刻意忽略输出时可显式写空连接，并记录理由。")),
    "VRFC 10-2553": (
        tr("文件未打开"),
        tr("核对模型引用的初始化文件名、运行目录和数据映射，尤其留意同名但内容不同的文件。"),
    ),
    "VRFC 10-2991": (tr("层次名称"), tr("核对测试台使用的完整层次名、仿真宏、替代模型和当前编译清单。")),
    "XSIM 43-4099": (
        tr("时间单位"),
        tr("核对仿真文件时间单位与精度。避免不同编译批次继承到不同的时间设置。"),
    ),
    "XSIM 43-3409": (
        tr("生成代码编译失败"),
        tr(
            "仿真器未能编译由设计生成的 C 文件。先定位 xelab.log 中更早的报错，核对临时目录、磁盘和内存。可保留相同输入，调低 XSim 优化等级或并行度复测。此项本身无法定位到某条 RTL 语句。"
        ),
    ),
    "XSIM 43-3915": (
        tr("展开中止"),
        tr("先查找同一日志中较早出现的具体错误，区分源文件、工具运行环境和生成代码编译阶段。"),
    ),
    "XSIM 43-3322": (tr("展开中止"), tr("此项通常是展开失败的汇总。优先查找同一日志内更早出现的具体错误。")),
}


def rule_id(issue):
    tag = CODE.search(issue.message)
    if tag:
        return tag[1].strip()
    return str(issue.source or "studio") + "." + issue.kind


def hint_for(issue):
    code = rule_id(issue)
    if code in RULE_HINTS:
        return RULE_HINTS[code]
    msg = issue.message.lower()
    if "out of bound" in msg or "out of range" in msg:
        return RULE_HINTS["VRFC 10-3283"]
    if "implicit definition of wire" in msg:
        return RULE_HINTS["VRFC 10-2938"]
    if "port" in msg and ("expects" in msg or "width" in msg):
        return RULE_HINTS["VRFC 10-8389"]
    if "unknown module" in msg or "module" in msg and "not found" in msg:
        return tr("缺少模块"), tr("检查编译清单、同名模块与依赖关系，必要时核对仿真 IP 输出和逻辑库。")
    return "", ""


@dataclass(frozen=True)
class Row:
    issue: Issue
    now: int
    previous: int | None

    @property
    def state(self):
        if self.previous is None:
            return tr("当前")
        if not self.now:
            return tr("本次未见")
        if not self.previous:
            return tr("新增")
        if self.now == self.previous:
            return tr("仍有")
        return tr("次数增加") if self.now > self.previous else tr("次数减少")


def compare(collection, previous=None):
    refs = previous.counts if previous else {}
    ordered = list(collection.counts)
    if refs:
        ordered.extend(issue for issue in refs if issue not in collection.counts)
    rows = [
        Row(issue, collection.counts.get(issue, 0), refs.get(issue, 0) if previous else None)
        for issue in ordered
    ]

    def order(r):
        return (
            r.now == 0,
            PRIORITY.get(r.issue.kind, 4),
            r.state not in (tr("新增"), tr("次数增加")),
            hint_for(r.issue)[0]
            not in (tr("索引越界"), tr("端口位宽"), tr("隐式声明"), tr("声明顺序"), tr("缺少模块")),
            -r.now,
        )

    return sorted(rows, key=order)


def display_path(project, i):
    if not i.path:
        return ""
    return project.rel(i.path) if i.path.is_relative_to(project.root) else i.path.name


def csv_data(rows, project):
    import csv
    from io import StringIO

    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            tr("状态"),
            tr("级别"),
            tr("编号"),
            tr("类别"),
            tr("来源"),
            tr("文件"),
            tr("行"),
            tr("列"),
            tr("本次"),
            tr("基准"),
            tr("说明"),
            tr("核对方向"),
        ]
    )
    for row in rows:
        i = row.issue
        kind, hint = hint_for(i)
        fields = [
            row.state,
            i.kind,
            rule_id(i),
            kind,
            i.source,
            display_path(project, i),
            i.line or "",
            i.column if i.line else "",
            row.now,
            row.previous,
            i.message,
            hint,
        ]
        writer.writerow(
            [
                "'" + s if isinstance(s, str) and s.lstrip().startswith(("=", "+", "-", "@")) else s
                for s in fields
            ]
        )
    return output.getvalue().encode("utf-8-sig")


def sarif_data(rows, project):
    """Produce a local SARIF 2.1.0 report. Files outside the project don't acquire navigable URIs."""
    import json
    from urllib.parse import quote

    from . import VERSION

    findings = []
    rules = {}
    for row in rows:
        i = row.issue
        code = rule_id(i)
        tag, hint = hint_for(i)
        if code not in rules:
            rules[code] = {"id": code, "shortDescription": {"text": tag or code}}
            if hint:
                rules[code]["help"] = {"text": hint}
        result = {
            "ruleId": code,
            "level": {tr("错误"): "error", tr("警告"): "warning"}.get(i.kind, "note"),
            "message": {"text": i.message.replace("{", "{{").replace("}", "}}") or code},
            "properties": {"source": i.source, "occurrences": row.now},
        }
        if row.previous is not None:
            result["baselineState"] = (
                "absent"
                if not row.now
                else "new"
                if not row.previous
                else "unchanged"
                if row.now == row.previous
                else "updated"
            )
            result["properties"]["previousOccurrences"] = row.previous
        if i.path and i.path.is_relative_to(project.root):
            location = {"artifactLocation": {"uri": quote(project.rel(i.path), safe="/")}}
            if i.line > 0:
                location["region"] = {"startLine": i.line, "startColumn": max(1, i.column)}
            result["locations"] = [{"physicalLocation": location}]
        findings.append(result)
    payload = {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {
                    "driver": {"name": "Verilog Studio", "version": VERSION, "rules": list(rules.values())}
                },
                "columnKind": "utf16CodeUnits",
                "results": findings,
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2).encode()
