"""Build a reviewable XSim input plan from existing files. Never execute Tcl or mutate the XPR."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .audit import export_paths, libraries
from .dependencies import LABELS, inventory
from .hdl import clear_comments
from .i18n import tr
from .netlist import INIT_FILE, global_block, is_netlist
from .project import RTL, VHDL, natural, resource_paths
from .runner import Tools
from .storage import digest, file_digest, json_data, read_source, save_json

MODEL_KINDS = {"Verilog", "VHDL", tr("功能网表"), tr("恢复编译"), tr("MIG 仿真")}
IMPLICIT_LIBRARIES = {
    "xil_defaultlib",
    "work",
    "ieee",
    "std",
    "unisim",
    "unisims_ver",
    "unimacro",
    "unimacro_ver",
    "secureip",
}


def mapped_libraries(tools):
    if not tools.xsim:
        return {}
    base = Path(tools.xsim).resolve().parent.parent / "data"
    ini = base / "xsim/xsim.ini"
    if not ini.is_file() or ini.stat().st_size > 4_194_304:
        return {}
    result = {}
    for line in read_source(ini).splitlines():
        name, _, value = line.strip().partition("=")
        name = name.strip()
        value = value.strip().strip('"')
        if not re.fullmatch(r"[a-zA-Z_]\w*", name, re.ASCII):
            continue
        if not value.startswith("$RDI_DATADIR/"):
            continue
        path = (base / value[len("$RDI_DATADIR/") :]).resolve()
        if path.is_relative_to(base) and path.is_dir():
            result[name.casefold()] = name
    return result


def library_graph(tools, installed, roots, cancel=lambda: False):
    """Follow simulation view componentRefs only in the selected local Vivado installation."""
    from xml.etree import ElementTree as ET

    if not tools.xsim:
        return {}, []
    base = Path(tools.xsim).resolve().parent.parent / "data" / "ip" / "xilinx"
    if not base.is_dir():
        return {}, []
    edges = defaultdict(set)
    notes = []
    queue = list(dict.fromkeys(x.lower() for x in roots))
    seen = set()
    while queue:
        if cancel():
            raise InterruptedError
        name = queue.pop(0)
        if name in seen:
            continue
        if len(seen) >= 512:
            notes.append(tr("已到 512 个本地 IP 组件的追踪上限。"))
            break
        seen.add(name)
        match = re.fullmatch(r"([a-z][a-z0-9_]*)_v(\d+)_(\d+)_(\d+)", name)
        if not match or name not in installed:
            continue
        loc = (base / name.rsplit("_", 1)[0] / "component.xml").resolve()
        if not loc.is_relative_to(base.resolve()) or not loc.is_file():
            continue
        try:
            if loc.stat().st_size > 12 * 1024 * 1024:
                raise ValueError(tr("元数据超过 12 MiB"))
            root = ET.parse(loc).getroot()
            if (
                root.findtext("{*}vendor") != "xilinx.com"
                or root.findtext("{*}library") != "ip"
                or root.findtext("{*}name", "").lower() != match[1]
                or root.findtext("{*}version") != match[2] + "." + match[3]
                or root.findtext(".//{*}coreRevision") != match[4]
            ):
                notes.append(name + tr(" 的组件版本与映射不一致，未自动扩展。"))
                continue
            for files in root.findall(".//{*}fileSet"):
                view = files.findtext("{*}name", "").lower()
                if "behavioralsimulation" not in view:
                    continue
                for ref in files.findall(".//{*}componentRef"):
                    d = {k.rsplit("}", 1)[-1]: v for k, v in ref.attrib.items()}
                    if d.get("vendor") != "xilinx.com" or d.get("library") != "ip":
                        continue
                    if (
                        not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", d.get("name", ""))
                        or not re.fullmatch(r"\d+\.\d+", d.get("version", ""))
                        or not re.fullmatch(r"\d+", d.get("coreRevision", ""))
                    ):
                        continue
                    refname = (
                        d["name"] + "_v" + d["version"].replace(".", "_") + "_" + d["coreRevision"]
                    ).lower()
                    if refname not in installed:
                        notes.append(tr("{0} 的仿真视图引用 {1}，未找到此版本的本机映射。", name, refname))
                        continue
                    if refname == name:
                        continue
                    edges[installed[refname]].add(installed[name])
                    if refname not in seen:
                        queue.append(refname)
        except (ET.ParseError, OSError, ValueError) as exc:
            notes.append(tr("未能核对 {0} 的组件元数据  {1}", name, exc))
    return dict(edges), list(dict.fromkeys(notes))


def _roots(p, item):
    yield item.parent
    if p.xpr:
        sources = p.root / (p.xpr.stem + ".srcs")
        if item.parent.is_relative_to(sources):
            yield p.root / (p.xpr.stem + ".gen") / item.parent.relative_to(sources)


def _catalog(p, cancel):
    """Include only IP products under declared XCI / BD roots. Avoid unrelated builds and examples."""
    roots = set()
    nested = []

    def safe_files(folder, depth):
        if (
            not folder.is_dir()
            or depth < 0
            or folder.is_symlink()
            or getattr(folder, "is_junction", lambda: False)()
        ):
            return
        for file in folder.iterdir():
            if cancel():
                raise InterruptedError
            if file.is_symlink():
                continue
            if file.is_dir() and file.name.casefold() not in (
                "example_design",
                "synth",
                "doc",
                "testbench",
                "stub",
            ):
                yield from safe_files(file, depth - 1)
            elif file.suffix.lower() in RTL | VHDL and file.is_file():
                yield file.resolve()

    for item in p.model_files:
        if cancel():
            raise InterruptedError
        if item.suffix.lower() not in (".bd", ".xci", ".xcix"):
            continue
        for folder in _roots(p, item):
            if item.suffix.lower() == ".bd":
                for xci in folder.glob("ip/*/*.xci"):
                    if xci.resolve().is_relative_to(folder):
                        nested.append(xci.resolve())
                roots.add(folder / "ipshared")
            else:
                roots.add(folder / item.stem / "user_design/rtl")
                roots.add(folder / "user_design/rtl")
    for xci in nested:
        if xci not in p.block_files:
            p.block_files.append(xci)
        for folder in _roots(p, xci):
            roots.add(folder / xci.stem / "user_design/rtl")
            roots.add(folder / "user_design/rtl")
    result = defaultdict(list)
    count = 0
    for folder in sorted(roots, key=natural):
        for f in safe_files(folder, 7):
            count += 1
            if count > 8000:
                raise ValueError(tr("IP 附属源超过 8000 个，请缩小工程或按模型手动选择。"))
            if is_netlist(f) or f.stem.lower().endswith(("_stub", "_bb", "_blackbox")):
                continue
            stem = f.stem.casefold()
            if stem.endswith("_mig_sim") and folder.name == "rtl":
                stem = stem[:-4]
            elif stem.endswith("_mig") and folder.name == "rtl" and f.with_name(f.stem + "_sim.v").is_file():
                continue
            result[stem].append(f)
    return result


@dataclass(frozen=True)
class Choice:
    category: str
    name: str
    source: str
    reason: str
    chosen: bool = True
    sha256: str = ""

    @property
    def key(self):
        return self.category, self.source


def _join(p, item):
    cfg = p.options
    rel = item.source
    if item.category in MODEL_KINDS:
        path = p.path(rel)
        if path.suffix.lower() in VHDL:
            if rel not in cfg.vhdl:
                cfg.vhdl.append(rel)
            if path not in p.files:
                p.files.append(path)
        else:
            p.add(path)
            cfg.excluded = [x for x in cfg.excluded if p.path(x) != path]
            if rel not in cfg.extras:
                cfg.extras.append(rel)
    elif item.category == tr("逻辑库"):
        if rel not in cfg.xsim_libraries:
            cfg.xsim_libraries.append(rel)
    elif item.category == tr("数据"):
        mapping = rel + " => " + item.name if rel != item.name else rel
        if mapping not in cfg.resources:
            cfg.resources.append(mapping)
    elif item.category == tr("全局模块"):
        cfg.xsim_glbl = True


def _config_identity(project):
    return digest(json.dumps(asdict(project.options), sort_keys=True).encode())


@dataclass
class BindingPlan:
    top: str
    config: str
    choices: list[Choice] = field(default_factory=list)
    review: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    depth: int = 0
    modules: int = 0
    counts: dict = field(default_factory=dict)
    signatures: dict = field(default_factory=dict)

    @property
    def selected(self):
        return [i for i, c in enumerate(self.choices) if c.chosen]

    def summary(self):
        kinds = Counter(c.category for c in self.choices if c.chosen)
        model_count = sum(kinds[x] for x in MODEL_KINDS)
        return tr(
            "{0}    ·    模型 {1}    ·    库 {2}    ·    数据 {3}    ·    待核对 {4}",
            self.top,
            model_count,
            kinds[tr("逻辑库")],
            kinds[tr("数据")],
            len(self.review),
        )

    def apply(self, project, selected=None, *, cancel=lambda: False):
        if self.config != _config_identity(project) or project.list_changed():
            raise ValueError(tr("工程选项或清单已变化，请重新扫描。"))
        updated = deepcopy(project)
        for source, stamp in self.signatures.items():
            if cancel():
                raise InterruptedError()
            path = updated.path(source)
            if not path.is_file() or file_digest(path, cancel) != stamp:
                raise ValueError(tr("扫描后的工程输入已变化，请重新扫描。{0}", source))
        for idx in self.selected if selected is None else sorted(set(selected)):
            if cancel():
                raise InterruptedError()
            item = self.choices[idx]
            if item.sha256 and file_digest(project.path(item.source), cancel) != item.sha256:
                raise ValueError(tr("{0} 在预览后已变化，请重新扫描。", item.name))
            _join(updated, item)
        updated.options.backend = "XSim"
        updated.options.top = self.top
        updated.options.validate()
        return updated

    def export(self):
        return {"schema": "VerilogStudio.BindingPlan/1", **asdict(self)}


def _data_candidates(p, path, leaf):
    dirs = [path.parent, path.parent.parent, path.parent / "sim", p.root]
    if p.xpr:
        dirs.extend(
            [
                p.root / (p.xpr.stem + ".ip_user_files") / "mem_init_files",
                p.root / (p.xpr.stem + ".sim") / (p.simset or "sim_1") / "behav/xsim",
            ]
        )
    seen = set()
    for folder in dirs:
        f = (folder / leaf).resolve()
        if f in seen or not f.is_relative_to(p.root) or not f.is_file():
            continue
        seen.add(f)
        yield f


def propose(project, top, tools=None, cancel=lambda: False, progress=lambda *_: None):
    """Evaluate the entire selected closure on a copy. No project settings are saved."""
    tools = tools or Tools.discover()
    p = deepcopy(project)
    result = BindingPlan(top, _config_identity(p))
    progress(tr("查找已生成的 XCI、BD 和用户 IP 输出…"))
    if project.list_changed():
        raise ValueError(tr("清单已改变，请刷新工程。"))
    for src in dict.fromkeys(
        [
            *p.sources,
            *[p.path(v) for v in p.options.vhdl],
            *[f for f in p.files if f.suffix.lower() in (".vh", ".svh", ".inc")],
            *([p.xpr] if p.xpr else []),
        ]
    ):
        if cancel():
            raise InterruptedError()
        if src.is_file():
            result.signatures[p.rel(src)] = file_digest(src, cancel)
    candidates = _catalog(p, cancel)
    installed = mapped_libraries(tools)
    if not installed:
        result.review.append(tr("未检测到本机 Vivado 的 XSim 库映射，无法验证逻辑库。"))
    ids = set()

    def push(item):
        key = item.key if item.category != tr("数据") else (tr("数据"), item.name)
        if key in ids:
            return
        ids.add(key)
        result.choices.append(item)
        if item.chosen:
            _join(p, item)

    cache = {}
    extra_libs = defaultdict(set)
    original_sources = set(p.sources)
    selected_vhdl = {p.path(s) for s in p.options.vhdl}
    resource_spec = resource_paths(p.options.resources)
    supplied = {Path(dest).as_posix().casefold(): src for src, dest in resource_spec}
    report = None
    for phase in range(1, 33):
        if cancel():
            raise InterruptedError()
        progress(tr("第 {0} 轮    ·    从 {1} 追踪下层例化", phase, top))
        report = inventory(p, top, tools, cancel=cancel, cache=cache, extra=candidates)
        result.depth = phase
        before = len(result.choices)
        for row in report.rows:
            if not row.attachable:
                continue
            source = row.model
            if row.state == "excluded":
                push(
                    Choice(
                        tr("恢复编译"),
                        row.name,
                        p.rel(source),
                        tr("此文件被主动排除，默认保留原选择。"),
                        False,
                        file_digest(source, cancel),
                    )
                )
                continue
            kind = (
                tr("功能网表")
                if row.state == "netlist"
                else ("VHDL" if source.suffix.lower() in VHDL else "Verilog")
            )
            note = tr("定义与模块名匹配，来自已声明的 IP 或 BD 路径。")
            if source.stem.lower().endswith("_mig_sim"):
                kind = tr("MIG 仿真")
                note = tr("选用 user_design/rtl 下的 _mig_sim.v，跳过同名综合版本。请核对仿真参数。")
            if row.state == "netlist":
                note = row.note
            if source not in original_sources and source not in selected_vhdl:
                push(Choice(kind, row.name, p.rel(source), note, True, file_digest(source, cancel)))
        if len(result.choices) > 1500:
            raise ValueError(tr("发现超过 1500 项模型，需按子系统核对。"))
        if len(result.choices) == before:
            break
    else:
        result.review.append(tr("已到 32 层静态扩展上限，请复核余下依赖。"))

    def require(name, why):
        key = name.casefold()
        if key in IMPLICIT_LIBRARIES or key in {n.casefold() for n in project.options.xsim_libraries}:
            return
        if key in installed:
            extra_libs[installed[key]].add(why)
        else:
            result.review.append(tr("未核实逻辑库 {0}    ·    {1}", name, why))

    progress(tr("核对仿真库、全局模块和初始化文件…"))
    result.counts = dict(Counter(r.state for r in report.rows))
    result.modules = len(report.rows)
    glob = False
    linked = set()
    protected = set()
    active_files = set()
    need_data = defaultdict(list)
    for dep in report.rows:
        if cancel():
            raise InterruptedError()
        if dep.state == "primitive":
            glob = True
        elif dep.state in ("bound_vhdl", "rtl"):
            if dep.definition:
                active_files.add(dep.definition)
        elif dep.state == "missing":
            low = dep.name.casefold()
            lib = next(
                (
                    x
                    for x in sorted(installed, key=len, reverse=True)
                    if (low == x or low.startswith(x + "_")) and re.search(r"_v\d+_\d+_\d+$", x)
                ),
                None,
            )
            if not lib and low.startswith("xpm_") and "xpm" in installed:
                lib = "xpm"
            if lib:
                require(lib, tr("引用 ") + dep.name)
                linked.add(dep.name)
            elif dep.sites and all(
                is_netlist(site.source)
                and "`pragma protect begin_protected" in cache["raw"].get(site.source, "")
                for site in dep.sites
            ):
                protected.add(dep.name)
                result.review.append(
                    tr("{0} 在含受保护内容的网表中被引用，静态不可见，需由 XSim 展开确认。", dep.name)
                )
            else:
                result.review.append(
                    tr("未定位 {0}    ·    {1}", dep.name, dep.sites[0].parent if dep.sites else tr("顶层"))
                )
        else:
            result.review.append(f"{LABELS[dep.state]}    {dep.name}    ·    {dep.note}")
    result.counts["library_candidates"] = len(linked)
    result.counts["protected_references"] = len(protected)
    result.counts["unresolved_modules"] = result.counts.get("missing", 0) - len(linked) - len(protected)
    for path in sorted(active_files, key=natural):
        if cancel():
            raise InterruptedError()
        if path.stat().st_size > 8 * 1024 * 1024:
            result.notes.append(tr("未单独核对大文件的初始化引用  {0}", path.name))
            continue
        source = cache["raw"][path] if path in cache["raw"] else read_source(path)
        if path.suffix.lower() in VHDL:
            plain = re.sub(r"--[^\n]*", " ", source)
            for lib in re.findall(r"(?im)^\s*library\s+([\w,\s]+);", plain):
                for name in lib.split(","):
                    require(name.strip(), path.name)
        else:
            plain = clear_comments(source)
            if global_block(source):
                glob = True
        for value in INIT_FILE.findall(plain):
            if any(ch in value for ch in "%{}$"):
                result.review.append(tr("{0} 的文件名 {1} 依赖运行参数，请手动加入数据。", path.name, value))
            elif re.fullmatch(r"[\w .+-]+\.(?:mif|mem|dat|hex|coe)", value, re.I):
                need_data[value].append(path)
            else:
                result.notes.append(tr("请核实数据的实际读取路径  {0}    ·    {1}", value, path.name))
    if glob and not p.options.xsim_glbl:
        push(
            Choice(
                tr("全局模块"),
                "glbl",
                "glbl",
                tr("发现全局模块或厂商原语，编译准备阶段继续核对 glbl 定义与重复保护。"),
            )
        )
    more, trace_notes = library_graph(
        tools, installed, [*project.options.xsim_libraries, *extra_libs], cancel
    )
    result.counts["indirect_libraries"] = sum(
        lib not in extra_libs and lib not in project.options.xsim_libraries for lib in more
    )
    for lib, parents in more.items():
        require(lib, tr("本机 component.xml 仿真视图引用  ") + "、".join(sorted(parents)[:6]))
    result.notes.extend(trace_notes)
    for lib, reason in sorted(extra_libs.items()):
        push(Choice(tr("逻辑库"), lib, lib, tr("本机 xsim.ini 映射存在。") + "、".join(sorted(reason)[:8])))
    paths = list(export_paths(p, top, None))
    if paths:
        try:
            prior = libraries(paths[0].parent, top)
        except (ValueError, OSError):
            prior = []
        for lib in prior:
            if lib.casefold() in installed and lib not in p.options.xsim_libraries:
                push(
                    Choice(
                        tr("逻辑库"), lib, lib, tr("仅来自同顶层的历史导出记录，未根据当前依赖确认。"), False
                    )
                )
    for name, owners in sorted(need_data.items()):
        existing = supplied.get(name.casefold())
        if existing:
            if not p.path(existing).is_file():
                result.review.append(tr("数据映射的输入不存在  {0}", existing))
            continue
        hits = list(dict.fromkeys(f for path in owners for f in _data_candidates(p, path, name)))
        if not hits:
            result.review.append(
                tr("未找到文件名 {0}    ·    来自 {1}，请区分初始化属性和实际读文件。", name, owners[0].name)
            )
            continue
        versions = {f: file_digest(f, cancel) for f in hits}
        hashes = set(versions.values())
        if len(hashes) > 1:
            result.review.append(
                tr("存在同名但不同内容的数据，请手动选择  ")
                + name
                + "\n"
                + "\n".join(
                    f"{f.stat().st_size:,} B    SHA256 {sig[:16]}    {p.rel(f)}"
                    for f, sig in versions.items()
                )
            )
            for f, sig in versions.items():
                note = tr("同一目标只能选择一项。{0:,} B    SHA256 {1}…", f.stat().st_size, sig[:16])
                result.choices.append(Choice(tr("数据"), name, p.rel(f), note, False, sig))
            continue
        note = tr(
            "{0} 引用该文件名。找到 {1} 份内容一致的候选，复制到运行根目录。", owners[0].name, len(hits)
        )
        if any(
            re.search(r"\$\w+\s*\([^;\n]*\w+\s*\(\s*" + re.escape('"' + name + '"'), read_source(f))
            for f in owners
        ):
            note = tr("通过函数构造路径，需手动确认运行目录。") + note
            result.review.append(tr("{0} 通过函数拼接目录，未默认复制。", name))
            automatic = False
        else:
            automatic = True
        push(Choice(tr("数据"), name, p.rel(hits[0]), note, automatic, next(iter(hashes))))
    result.notes.extend(w for w in report.warnings if not w.startswith(tr("同名模块 glbl ")))
    result.notes.extend(
        [
            tr(
                "按选中建议扫描 {0} 轮，共识别 {1} 个依赖名，其中 {2} 个需通过预编译库进一步核实。",
                result.depth,
                result.modules,
                len(linked),
            ),
            tr("候选结果仅用于配置。编译、展开和行为验证请分别检查 F7、F5 的实际结果。"),
        ]
    )
    result.notes = list(dict.fromkeys(result.notes))
    result.review = list(dict.fromkeys(result.review))
    return result


def commit(project, updated):
    """Save only a Verilog Studio configuration and keep an undo record bound to that exact result."""
    if project.location != updated.location:
        raise ValueError(tr("工程已切换，不能应用其他工程的配置。"))
    if _config_identity(type(project).open(project.location)) != _config_identity(project):
        raise ValueError(tr("工程设置在扫描后已变化，请刷新后重试。"))
    backup = project.folder / "before-binding.json"
    save_json(backup, {"format": 1, "after": _config_identity(updated), "before": asdict(project.options)})
    updated.save()


def revert(project):
    payload = json_data(project.folder / "before-binding.json")
    if payload.get("format") != 1 or payload.get("after") != _config_identity(project):
        raise ValueError(tr("没有对应当前选项的绑定记录。后续手动配置将被保留。"))
    if not isinstance(payload.get("before"), dict):
        raise ValueError(tr("无效的模型配置还原记录。"))
    saved = type(project).open(project.location)
    if _config_identity(saved) != _config_identity(project):
        raise ValueError(tr("磁盘中的工程选项已变化，请刷新工程。"))
    previous = deepcopy(project)
    previous.options.update(payload["before"])
    previous.save()
    return type(project).open(project.location)


def plan_command(location, dest, top=""):
    from .batch import line
    from .hdl import Index
    from .project import Project

    try:
        p = Project.open(Path(location))
        plan = propose(p, top or p.options.top or Index(p).scan().default_top(), progress=line)
        output = Path(dest)
        if output.suffix.lower() != ".json":
            raise ValueError(tr("请选择新的 JSON 文件。"))
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as out:
            json.dump(plan.export(), out, ensure_ascii=False, indent=2)
        line(plan.summary())
        return 3 if plan.review else 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        line(str(exc))
        return 2
