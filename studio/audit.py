"""Read-only project review. Imported Vivado files are data, never command scripts."""

from __future__ import annotations

import csv
import io
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.etree.ElementTree import ParseError

from . import VERSION
from .dependencies import LABELS, Inventory, inventory
from .hdl import Index
from .i18n import tr
from .project import HEADERS, IDENTIFIER, RTL, VHDL, Project, natural, resource_paths
from .runner import Tools
from .storage import atomic_write, read_source, save_json
from .wave_data import safe_cell

LEGEND = {
    "missing": tr("路径失效"),
    "unsafe": tr("未检查路径"),
    "conflict": tr("存在同名文件"),
    "duplicate": tr("重复列入"),
    "available": tr("仅导出清单"),
    "vendor": tr("全局模块"),
    "active": tr("当前已列入"),
}
TAG_ORDER = {name: n for n, name in enumerate(LEGEND)}
TYPES = RTL | VHDL | HEADERS
KNOWN_LIBS = {"xil_defaultlib", "unisims_ver", "unimacro_ver", "secureip"}


@dataclass
class ExportRow:
    manifest: Path
    line: int
    language: str
    library: str
    reference: str
    path: Path | None
    state: str = ""
    candidates: list[Path] = field(default_factory=list)

    def view(self, project):
        return [
            LEGEND[self.state],
            self.language,
            self.library,
            self.reference,
            " | ".join(project.rel(x) for x in self.candidates),
            self.manifest.name,
            str(self.line),
        ]


@dataclass
class Audit:
    project: Project
    deps: Inventory
    when: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    manifests: list[Path] = field(default_factory=list)
    rows: list[ExportRow] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    current_only: list[Path] = field(default_factory=list)
    libraries: list[str] = field(default_factory=list)
    unready: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    partial: bool = False

    @property
    def missing(self):
        return sum(r.state == "missing" for r in self.rows)

    @property
    def pending(self):
        return [r for r in self.deps.rows if r.state not in ("rtl", "bound_vhdl")]

    @property
    def attention(self):
        return bool(
            self.partial
            or self.unready
            or self.deps.warnings
            or self.pending
            or any(r.state not in ("active", "vendor") for r in self.rows)
        )

    def summary(self):
        current = tr(
            "当前顶层 {0}   ·   依赖项 {1}   ·   待核对 {2}",
            self.deps.top,
            len(self.deps.rows),
            len(self.pending),
        )
        if not self.manifests:
            return current + tr("   ·   未找到同名 XSim 导出清单")
        return current + tr("   ·   导出记录 {0}   ·   路径失效 {1}", len(self.rows), self.missing)

    def data(self):
        rel = self.project.rel
        return {
            "format": "verilog-studio-audit-v1",
            "version": VERSION,
            "generated": self.when,
            "project": self.project.title,
            "top": self.deps.top,
            "engine": self.project.options.backend,
            "status": "review" if self.attention else "checked",
            "modified_buffers": self.modified,
            "current_inputs": len(self.project.sources) + len(self.project.options.vhdl),
            "dependencies": dict(Counter(x.state for x in self.deps.rows)),
            "pending": [
                {
                    "name": x.name,
                    "state": x.state,
                    "label": LABELS[x.state],
                    "note": x.note,
                    "location": rel(x.location) if x.location else "",
                    "sites": [
                        {"module": s.parent, "instance": s.instance, "file": rel(s.source), "line": s.line}
                        for s in x.sites
                    ],
                }
                for x in self.pending
            ],
            "warnings": self.project.warnings + self.deps.warnings + self.notes,
            "configuration": self.unready,
            "xsim": {
                "manifests": [rel(p) for p in self.manifests],
                "files": len(self.rows),
                "missing_paths": self.missing,
                "partial": self.partial,
                "libraries": self.libraries,
                "counts": dict(Counter(x.state for x in self.rows)),
                "current_only": [rel(x) for x in self.current_only],
                "rows": [
                    {
                        "manifest": rel(r.manifest),
                        "line": r.line,
                        "language": r.language,
                        "library": r.library,
                        "entry": r.reference,
                        "path": rel(r.path) if r.path else "",
                        "status": r.state,
                        "candidates": [rel(p) for p in r.candidates],
                    }
                    for r in self.rows
                ],
            },
        }

    def csv(self):
        stream = io.StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(
            [
                tr("清单状态"),
                tr("语言"),
                tr("逻辑库"),
                tr("原始条目"),
                tr("当前同名线索"),
                tr("导出清单"),
                tr("行号"),
            ]
        )
        for row in self.rows:
            writer.writerow(map(safe_cell, row.view(self.project)))
        for p in self.current_only:
            writer.writerow([tr("仅当前编译集"), "", "", safe_cell(self.project.rel(p)), "", "", ""])
        return stream.getvalue().encode("utf-8-sig")


def export_paths(project, top, chosen):
    if chosen:
        chosen = Path(chosen).resolve()
        if not chosen.is_file() or chosen.suffix.lower() != ".prj":
            raise ValueError(tr("请选择 Vivado XSim 导出的 .prj 文件。"))
        yield chosen
        match = re.fullmatch(r"(.+)_(vlog|vhdl)\.prj", chosen.name, re.I)
        if match:
            other = "vhdl" if match[2].lower() == "vlog" else "vlog"
            sibling = chosen.with_name(match[1] + "_" + other + ".prj")
            if sibling.is_file():
                yield sibling
        return
    if not project.xpr or not IDENTIFIER.fullmatch(top):
        return
    sim = project.simset or "sim_1"
    if not re.fullmatch(r"[\w][\w.-]*", sim):
        return
    folder = project.root / (project.xpr.stem + ".sim") / sim / "behav" / "xsim"
    if not folder.resolve().is_relative_to(project.root):
        return
    for suffix in ("_vlog.prj", "_vhdl.prj"):
        file = folder / (top + suffix)
        if file.is_file() and file.resolve().is_relative_to(project.root):
            yield file.resolve()


def literal_path(value, parent):
    """Never expand environment tokens, command fragments or UNC/network shares."""
    raw = value.replace("\\", "/")
    if not raw or len(raw) > 4096 or raw.startswith(("//", "~")) or re.search(r"[`$%<>\x00-\x1f*?|]", raw):
        return None
    if ":" in raw[2:] or re.match(r"^[A-Za-z]:(?!/)", raw):
        return None
    try:
        path = (parent / Path(raw)).resolve()
        return path if not path.as_posix().startswith("//") else None
    except (OSError, RuntimeError, ValueError):
        return None


def entries(file, audit, cancel):
    if file.stat().st_size > 4 * 1024 * 1024:
        raise ValueError(tr("导出清单 {0} 超过 4 MiB。", file.name))
    lang = lib = ""
    carry = False

    def warn(n, message):
        audit.partial = True
        if len(audit.notes) < 60:
            audit.notes.append(tr("{0} 第 {1} 行  {2}", file.name, n, message))

    for n, line in enumerate(read_source(file).splitlines(), 1):
        if cancel():
            raise InterruptedError
        raw = line.strip()
        if not raw or raw.startswith(("#", "//")):
            continue
        if raw.lower() == "nosort":
            carry = False
            continue
        if raw.count('"') % 2:
            warn(n, tr("引号不完整，已跳过该行。"))
            carry = False
            continue
        tokens = re.findall(r'"[^"]*"|[^\s"]+', raw)
        if tokens[0].lower() in {"verilog", "sv", "vhdl", "vhdl2008", "vhdl2019"}:
            if len(tokens) < 2 or not IDENTIFIER.fullmatch(tokens[1]):
                warn(n, tr("缺少有效逻辑库名。"))
                carry = False
                continue
            lang, lib = tokens[0].lower(), tokens[1]
            tokens = tokens[2:]
        elif not carry:
            warn(n, tr("未识别的清单语句，未执行任何命令。"))
            continue
        carry = bool(tokens and tokens[-1] == "\\")
        if carry:
            tokens.pop()
        pos = 0
        while pos < len(tokens):
            token = tokens[pos]
            pos += 1
            if token.startswith(("#", "//")):
                break
            if token in ("--include", "-i", "-I", "--define", "-d", "-D", "--work"):
                if pos >= len(tokens):
                    warn(n, tr("导出选项缺少参数。"))
                pos += 1
                continue
            if token.startswith(("--include=", "--define=", "+incdir+", "+define+")):
                continue
            if token.startswith("-"):
                warn(n, tr("忽略未识别的选项。"))
                continue
            rawpath = token.strip('"')
            if Path(rawpath).suffix.lower() not in TYPES:
                warn(n, tr("忽略非 HDL 条目。"))
                continue
            yield ExportRow(file, n, lang, lib, rawpath, literal_path(rawpath, file.parent))


def libraries(folder, top):
    """Only read a literal xelab line for this exact top. Do not run or source a script."""
    for script in ("elaborate.bat", "elaborate.sh"):
        path = folder / script
        if not path.is_file() or path.stat().st_size > 512 * 1024 or path.resolve().parent != folder:
            continue
        source = read_source(path)
        for line in source.splitlines():
            if not re.match(r"^\s*@?(?:call\s+)?xelab(?:\.(?:bat|exe))?\s", line, re.I):
                continue
            if re.search(r"[&|;`<>%]", line) or not re.search(
                r'(?:^|\s)"?xil_defaultlib\.' + re.escape(top) + r'"?(?=\s|$)', line
            ):
                continue
            # Use a lookahead so adjacent flags share the whitespace separator.
            values = re.findall(r'(?:^|\s)-L\s+"?([a-zA-Z_][a-zA-Z_0-9]*)"?(?=\s|$)', line)
            return list(dict.fromkeys(v for v in values if v not in KNOWN_LIBS))
    return []


def inspect(project, top, tools=None, memory=None, chosen=None, cancel=lambda: False):
    tools = tools or Tools.discover()
    memory = memory or {}
    report = Audit(project, inventory(project, top, tools, memory, cancel))
    report.unready.extend(msg for msg in project.warnings if tr("引用文件缺失") in msg)
    for p, body in memory.items():
        if cancel():
            raise InterruptedError
        if p.suffix.lower() in TYPES and (
            not p.is_file() or p.stat().st_size > 16 * 1024 * 1024 or read_source(p) != body
        ):
            report.modified.append(project.rel(p))
    try:
        tools.validate(project.options.backend, project.options)
    except ValueError as exc:
        report.unready.append(str(exc))
    for path in project.options.includes:
        if not project.path(path).is_dir():
            report.unready.append(tr("包含目录不存在  ") + path)
    for source, destination in resource_paths(project.options.resources):
        path = project.path(source)
        if not path.is_relative_to(project.root) or not path.is_file():
            report.unready.append(tr("附加数据缺失或位于工程外  ") + source + " => " + destination)
    for path in project.options.vhdl + project.options.extras:
        if not project.path(path).is_file():
            report.unready.append(tr("附加输入缺失  ") + path)
    if project.list_changed():
        report.unready.append(tr("编译清单已有变化，请刷新工程。"))
    report.manifests = list(export_paths(project, top, chosen))
    if not report.manifests:
        return report
    known = set(project.sources) | {project.path(s) for s in project.options.vhdl}
    by_name = defaultdict(set)
    for source in [*project.files, *(row.model for row in report.deps.rows if row.model)]:
        if source.suffix.lower() in TYPES:
            by_name[source.name.casefold()].add(source)
    found = set()
    for file in report.manifests:
        if chosen and file.stem.casefold() not in {top.casefold() + "_vhdl", top.casefold() + "_vlog"}:
            report.notes.append(tr("所选清单文件名与当前顶层不一致，请核对导出版本。"))
            report.partial = True
        for item in entries(file, report, cancel):
            if len(report.rows) >= 20000:
                raise ValueError(tr("导出源条目超过 20,000 条，请拆分清单。"))
            path = item.path
            if not path:
                item.state = "unsafe"
            else:
                item.candidates = sorted(by_name[path.name.casefold()] - {path}, key=natural)
                if not path.is_file():
                    item.state = "missing"
                elif path in found:
                    item.state = "duplicate"
                elif path in known:
                    item.state = "active"
                elif path.name.casefold() == "glbl.v":
                    item.state = "vendor"
                elif item.candidates:
                    item.state = "conflict"
                else:
                    item.state = "available"
                if path.is_file():
                    found.add(path)
            report.rows.append(item)
    if not report.rows:
        report.partial = True
        report.notes.append(tr("没有可核对的 HDL 文件条目。"))
    report.current_only = sorted(known - found, key=natural)
    report.rows.sort(key=lambda x: (TAG_ORDER[x.state], x.manifest.name, x.line))
    try:
        report.libraries = libraries(report.manifests[0].parent, top)
    except (ValueError, OSError):
        report.notes.append(tr("未能读取同目录的展开库名。"))
    return report


def command(location, folder, top="", chosen=None):
    folder = Path(folder).resolve()

    def say(msg):
        if sys.stdout:
            print(msg)

    try:
        folder.mkdir(parents=True, exist_ok=True)
        outputs = [
            folder / name for name in ("audit.json", "audit.html", "dependencies.csv", "xsim-paths.csv")
        ]
        if any(p.exists() or p.is_symlink() for p in outputs):
            raise ValueError(tr("已有同名报告，请选择新的输出目录。"))
        project = Project.open(Path(location))
        top = top or project.options.top or Index(project).scan().default_top()
        result = inspect(project, top, chosen=chosen)
        from .audit_page import render

        atomic_write(outputs[1], render(result))
        atomic_write(outputs[2], result.deps.csv(project))
        atomic_write(outputs[3], result.csv())
        info = result.data()
        code = 3 if result.attention else 0
        info["exit_code"] = code
        save_json(outputs[0], info)
        say(result.summary())
        return code
    except (ValueError, OSError, RuntimeError, ParseError) as exc:
        say(str(exc))
        return 2
