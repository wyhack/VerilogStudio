"""Static instance inventory. A found wrapper is only a candidate, never proof of a working IP."""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path

from .hdl import Index, clear_comments, inspect_file
from .i18n import tr
from .netlist import PRODUCT_SUFFIXES, STUB_SUFFIXES, is_netlist, netlist_note
from .project import HEADERS, IDENTIFIER, RTL, VHDL, natural
from .storage import read_source
from .vhdl import vhdl_entity, vhdl_names
from .wave_data import safe_cell

LABELS = {
    "missing": tr("未找到定义"),
    "ambiguous": tr("多个定义"),
    "blackbox": tr("仅有桩文件"),
    "excluded": tr("已排除"),
    "wrapper": tr("候选模型"),
    "vhdl": tr("VHDL 模型"),
    "netlist": tr("功能仿真网表"),
    "ip": tr("缺仿真模型"),
    "primitive": tr("厂商原语"),
    "rtl": tr("已加入 RTL"),
    "bound_vhdl": tr("已列入 XSim"),
}
PRIORITY = {tag: i for i, tag in enumerate(LABELS)}


@dataclass(frozen=True)
class Site:
    parent: str
    instance: str
    source: Path
    line: int


@dataclass
class Dependency:
    name: str
    state: str
    note: str
    definition: Path | None = None
    model: Path | None = None
    sites: list[Site] = field(default_factory=list)
    sources: list[Path] = field(default_factory=list)

    @property
    def attachable(self):
        if self.model is None:
            return False
        if self.state == "vhdl":
            return self.model.suffix.lower() in VHDL
        if self.state == "netlist":
            return is_netlist(self.model) and self.model.suffix.lower() in (RTL | VHDL)
        return self.state in ("wrapper", "excluded") and self.model.suffix.lower() in RTL

    @property
    def location(self):
        return self.model or self.definition or next(iter(self.sources), None)


def stub(path, text):
    if path.stem.lower().endswith(STUB_SUFFIXES):
        return True
    code = clear_comments(text)
    return bool(
        re.search(
            r"\(\*[^*]*\b(?:syn_black_box|black_box)\b(?:\s*=\s*(?:1|\"(?:true|yes|1)\"))?\s*(?:,|\*)",
            code,
            re.I,
        )
    )


def model_paths(project, name, suffixes=("",)):
    """Check exact output locations adjacent to known XCI/BD files. Never run generation scripts."""
    roots = []
    stems = {name.casefold() + s for s in suffixes}
    for p in project.files:
        if p.suffix.lower() in VHDL and p.stem.casefold() in stems:
            yield p
    for p in project.model_files:
        if p.stem.lower() != name.lower() and not (
            name.startswith(p.stem + "_") and p.suffix.lower() in (".xci", ".xcix")
        ):
            continue
        if p.suffix.lower() in VHDL:
            if p.stem.casefold() in stems:
                yield p
            continue
        roots.append(p.parent)
        if project.xpr:
            sources = project.root / (project.xpr.stem + ".srcs")
            if p.parent.is_relative_to(sources):
                roots.append(project.root / (project.xpr.stem + ".gen") / p.parent.relative_to(sources))
            cache = project.root / (project.xpr.stem + ".ip_user_files")
            roots.extend([cache / "ip" / name, cache / "bd" / name])
    for root in dict.fromkeys(roots):
        for folder in ("sim", "simulation", ""):
            base = root / folder
            if not base.is_dir():
                continue
            for suffix in suffixes:
                for ext in (".v", ".sv", ".vhd", ".vhdl"):
                    path = base / (name + suffix + ext)
                    if path.is_file():
                        yield path.resolve()


def library_primitive(tools, name):
    if not tools.xsim or not IDENTIFIER.fullmatch(name):
        return None
    root = Path(tools.xsim).parent.parent / "data" / "verilog" / "src"
    for folder in ("unisims", "unimacro", "retarget"):
        p = root / folder / (name + ".v")
        try:
            if (
                p.is_file()
                and p.stat().st_size <= 4 * 1024 * 1024
                and re.search(r"\bmodule\s+" + re.escape(name) + r"(?![\w$])", clear_comments(read_source(p)))
            ):
                return p
        except (OSError, ValueError):
            continue
    return None


@dataclass
class Inventory:
    top: str
    rows: list[Dependency]
    warnings: list[str]

    def summary(self):
        counts = Counter(x.state for x in self.rows)
        return "    ·    ".join(f"{LABELS[k]} {counts[k]}" for k in LABELS if counts[k])

    def csv(self, project):
        data = io.StringIO(newline="")
        writer = csv.writer(data)
        writer.writerow(
            [
                tr("顶层"),
                tr("模块"),
                tr("状态"),
                tr("父模块"),
                tr("实例"),
                tr("引用文件"),
                tr("行"),
                tr("定义或候选模型"),
                tr("相关 IP"),
                tr("说明"),
            ]
        )
        for row in self.rows:
            for site in row.sites or [None]:
                values = [
                    self.top,
                    row.name,
                    LABELS[row.state],
                    site.parent if site else "",
                    site.instance if site else "",
                    project.rel(site.source) if site else "",
                    str(site.line) if site else "",
                    project.rel(row.location) if row.location else "",
                    " | ".join(project.rel(p) for p in row.sources),
                    row.note,
                ]
                writer.writerow(map(safe_cell, values))
        return data.getvalue().encode("utf-8-sig")


def inventory(project, top, tools, memory=None, cancel=lambda: False, *, cache=None, extra=None):
    if not top or not IDENTIFIER.fullmatch(top):
        raise ValueError(tr("请先选择要检查的仿真顶层。"))

    def check():
        if cancel():
            raise InterruptedError

    check()
    memory = memory or {}
    # A binding plan may expand the same top several times, caching only within this scan.
    cache = {} if cache is None else cache
    indexed = cache.setdefault("index", {})
    raw = cache.setdefault("raw", {})
    pending = cache.setdefault("pending", {})
    boxes = cache.setdefault("stubs", {})
    notes = cache.setdefault("notes", {})

    def content(path):
        if path not in raw:
            raw[path] = memory[path] if path in memory else read_source(path)
        return raw[path]

    def indexed_path(path):
        if path not in indexed:
            indexed[path] = inspect_file(project, path, raw.get(path, memory.get(path)))
        return indexed[path]

    index = Index(project)
    for path in project.files:
        check()
        if path.suffix.lower() in RTL | HEADERS:
            index.files[path] = indexed_path(path)
    index.rebuild()
    active = set(project.sources)
    defined = defaultdict(list)
    for path, data in index.files.items():
        if path.suffix.lower() in RTL:
            for m in data.modules:
                defined[m.name].append(m)
    warnings = [i.message for i in index.issues if i.kind == tr("错误") or i.source == tr("索引")]

    mapped = defaultdict(list)
    names = cache.setdefault("entities", {})
    for path in dict.fromkeys(project.path(item) for item in project.options.vhdl):
        check()
        try:
            if path not in names:
                names[path] = list(vhdl_names(content(path)))
            for name in names[path]:
                mapped[name].append(path)
        except (OSError, ValueError):
            warnings.append(tr("无法读取配置中的 VHDL 文件  ") + project.rel(path))

    def blackbox(m):
        key = (m.path, m.line, m.last)
        if key not in boxes:
            text = content(m.path)
            boxes[key] = stub(m.path, "\n".join(text.splitlines()[max(0, m.line - 3) : m.last]))
        return boxes[key]

    def matching(name, suffixes, stubs):
        candidates = []
        paths = list(model_paths(project, name, suffixes))
        if extra and suffixes == ("",):
            paths.extend(extra.get(name.casefold(), ()))
        for path in dict.fromkeys(paths):
            check()
            try:
                if not path.is_file():
                    continue
                if path.stat().st_size > 8 * 1024 * 1024:
                    warnings.append(tr("候选文件超过 8 MiB，已跳过  ") + project.rel(path))
                    continue
                text = content(path)
                if path.suffix.lower() in RTL:
                    if not any(m.name == name for m in indexed_path(path).modules):
                        continue
                elif not vhdl_entity(text, name):
                    continue
                if stub(path, text):
                    stubs.append(path)
                else:
                    candidates.append(path)
            except (OSError, ValueError):
                warnings.append(tr("候选模型未读取  ") + project.rel(path))
        return candidates

    def classify(name):
        sources = [p for p in project.model_files if p.stem.lower() == name.lower()]
        found = [m for m in defined[name] if m.path in active]
        options = [m for m in defined[name] if m.path not in active and not blackbox(m)]
        entities = mapped[name.casefold()]
        if len(found) + len(entities) > 1:
            paths = [m.path for m in found] + entities
            return Dependency(
                name,
                "ambiguous",
                tr("编译集中存在多个同名定义，请核对文件勾选、模型和编译顺序。"),
                paths[0],
                sources=paths,
            )
        if entities:
            return Dependency(
                name,
                "bound_vhdl",
                tr("已列入 XSim。请按 F7 检查实际绑定，静态检查不展开 VHDL 内部。"),
                entities[0],
                sources=sources,
            )
        if found:
            m = found[0]
            if blackbox(m):
                return Dependency(
                    name,
                    "blackbox",
                    tr("当前定义看起来是综合用的占位模块，请检查仿真行为。"),
                    m.path,
                    sources=sources,
                )
            note = tr("已列入编译，定义在第 {0} 行。", m.line)
            if is_netlist(m.path):
                if m.path not in notes:
                    notes[m.path] = netlist_note(m.path, content(m.path))
                note += notes[m.path]
            return Dependency(name, "rtl", note, m.path, sources=sources)
        if len(options) > 1:
            return Dependency(
                name,
                "ambiguous",
                tr("发现多个已排除的同名模块，请手动选择。"),
                sources=[m.path for m in options],
            )
        if options:
            if is_netlist(options[0].path):
                path = options[0].path
                return Dependency(
                    name,
                    "netlist",
                    tr("当前已排除。") + netlist_note(path, content(path)),
                    model=path,
                    sources=sources,
                )
            return Dependency(
                name,
                "excluded",
                tr("工程中有同名定义，但已排除在编译集之外。"),
                model=options[0].path,
                sources=sources,
            )
        if IDENTIFIER.fullmatch(name):
            stubs = []
            candidates = matching(name, ("",), stubs)
            rtl = [p for p in candidates if p.suffix.lower() in RTL]
            if len(rtl) > 1 or (not rtl and len(candidates) > 1):
                return Dependency(
                    name, "ambiguous", tr("多个仿真模型包含同名定义，需核对版本。"), sources=rtl or candidates
                )
            if rtl:
                return Dependency(
                    name,
                    "wrapper",
                    tr("已找到同名模块。加入后仍需核对下层模块、初始化文件和厂商库。"),
                    model=rtl[0],
                    sources=sources,
                )
            if candidates:
                return Dependency(
                    name,
                    "vhdl",
                    tr("发现同名 VHDL 实体。加入后使用 XSim，须核对模型版本、编译顺序和所需库。"),
                    model=candidates[0],
                    sources=sources,
                )
            products = matching(name, PRODUCT_SUFFIXES, stubs)
            if products:
                groups = {p.with_suffix("") for p in products}
                rtl = [p for p in products if p.suffix.lower() in RTL]
                if len(groups) > 1 or len(rtl) > 1 or len(products) - len(rtl) > 1:
                    return Dependency(
                        name,
                        "ambiguous",
                        tr("多个功能网表定义同名模块，请先核对生成目录和版本。"),
                        sources=products + sources,
                    )
                path = (rtl or products)[0]
                note = netlist_note(path, content(path))
                if len(products) > 1:
                    note += tr("同目录有配对的 VHDL 网表，仅预选 Verilog 版本。")
                return Dependency(
                    name,
                    "netlist",
                    note,
                    model=path,
                    sources=sources + [item for item in products if item != path],
                )
            matching(name, STUB_SUFFIXES, stubs)
            if stubs:
                return Dependency(
                    name,
                    "blackbox",
                    tr("只发现同名综合桩，缺少可用的仿真行为。请核对 IP 输出。"),
                    definition=stubs[0],
                    sources=sources + stubs[1:],
                )
            if sources:
                return Dependency(
                    name, "ip", tr("检测到 IP 或 BD 引用，未发现可直接加入的同名仿真文件。"), sources=sources
                )
            primitive = library_primitive(tools, name)
            if primitive:
                return Dependency(
                    name,
                    "primitive",
                    tr("本机 Vivado 有同名原语。请用 XSim 检查库绑定，Icarus 需另备相应模型。"),
                    definition=primitive,
                )
        return Dependency(
            name, "missing", tr("编译集内没有同名模块。请复核条件编译、工程源文件、IP 输出与库绑定。")
        )

    rows = {}
    todo = deque([(top, None)])
    while todo:
        check()
        name, site = todo.popleft()
        if name not in rows:
            if name not in defined and name.casefold() not in mapped and name in pending:
                row = pending[name]
                row = Dependency(
                    row.name, row.state, row.note, row.definition, row.model, sources=list(row.sources)
                )
            else:
                row = classify(name)
                if not defined.get(name) and not mapped.get(name.casefold()):
                    pending[name] = row
            rows[name] = row
            mod = index.modules.get(name)
            if mod and row.state == "rtl":
                for item in mod.instances:
                    todo.append((item.module, Site(name, item.name, mod.path, item.line)))
        if site:
            rows[name].sites.append(site)
    return Inventory(top, sorted(rows.values(), key=lambda x: (PRIORITY[x.state], natural(x.name))), warnings)
