"""Static folder and XPR import. Never evaluate Tcl or execute a project on open."""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .i18n import tr
from .storage import digest, disk_version, save_json

RTL = {".v", ".sv"}
HEADERS = {".vh", ".svh", ".inc"}
TEXT = {".xdc", ".tcl", ".sdc", ".txt", ".md", ".json", ".f", ".prj", ".mem", ".hex", ".coe", ".mif", ".dat"}
FILELISTS = {".f", ".flist", ".filelist"}
VHDL = {".vhd", ".vhdl"}
VISIBLE = RTL | HEADERS | TEXT | FILELISTS | VHDL | {".vcd"}
IGNORE = {
    ".verilog-studio",
    "__pycache__",
    "node_modules",
    "dist",
    "build",
    "ip_user_files",
    "xsim.dir",
    "venv",
    "work",
}
MAX_FILES = 8000
IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z_0-9$]*\Z")


def tb_name(name):
    return bool(
        re.search(r"(^tb(?:_|[A-Z]|\d)|_tb$|^test_?bench|_tb_|^sim_|_testbench$)", name)
        or name.lower() in ("tb", "test", "sim")
        or name.lower().startswith(("tb_", "testbench"))
    )


def natural(value):
    return tuple((1, int(x)) if x.isdigit() else (0, x.casefold()) for x in re.split(r"(\d+)", str(value)))


def norm(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def resource_paths(entries):
    """Map project data inputs to explicit run-relative targets, preserving old plain-path entries."""
    pairs = {}
    for entry in entries:
        source, arrow, destination = entry.partition("=>")
        source = source.strip()
        target = destination.strip() if arrow else source
        for raw in (source, target):
            p = Path(raw)
            if (
                not raw
                or p.anchor
                or ".." in p.parts
                or p.suffix.lower() not in TEXT | {".csv", ".bin", ".raw", ".vec", ".rom", ".data"}
                or re.search(r'[<>:"|?*\x00-\x1f]', raw)
                or any(part.endswith((".", " ")) or Path(part).is_reserved() for part in p.parts)
            ):
                raise ValueError(tr("数据输入与运行目标都须使用有效的相对文件路径，禁止上级路径。") + entry)
        key = Path(target).as_posix().casefold()
        if key in pairs and Path(pairs[key][0]) != Path(source):
            raise ValueError(tr("多个仿真输入映射到同一目标 {0}，请更换运行目录中的文件名。", target))
        pairs[key] = (source, target)
    return list(pairs.values())


@dataclass
class Options:
    top: str = ""
    design: str = ""
    backend: str = "Icarus"
    language: str = "2012"
    timeout: int = 60
    wave: bool = True
    isolate_tests: bool = True
    defines: list[str] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    extras: list[str] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    plusargs: list[str] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)
    vhdl: list[str] = field(default_factory=list)
    xsim_libraries: list[str] = field(default_factory=list)
    vhdl_2008: bool = False
    xsim_glbl: bool = False
    xsim_dialect: str = "auto"
    xsim_relax: bool = False
    xsim_opt: int = -1
    xsim_mt: int = 0

    def validate_backend(self, backend):
        if backend != "XSim" and (self.vhdl or self.xsim_libraries or self.xsim_glbl):
            raise ValueError(
                tr(
                    "已指定 XSim 专用模型、库或 glbl。请切换引擎为 XSim，或在工程设置中移除这些输入后再运行 Icarus 或双引擎。"
                )
            )

    def validate(self):
        for key in ("top", "design"):
            value = getattr(self, key)
            if value and not IDENTIFIER.fullmatch(value):
                raise ValueError(tr("非法模块名 {0!r}", value))
        if self.backend not in ("Icarus", "XSim") or self.language not in ("2005", "2005-sv", "2012"):
            raise ValueError(tr("仿真器或语言设置无效"))
        if self.xsim_dialect not in ("auto", "extension", "language"):
            raise ValueError(tr("XSim 文件语言选择无效。"))
        if type(self.xsim_opt) is not int or self.xsim_opt not in (-1, 0, 1, 2, 3):
            raise ValueError(tr("XSim 优化等级请选择默认或 0～3。"))
        if type(self.xsim_mt) is not int or not 0 <= self.xsim_mt <= 64:
            raise ValueError(tr("XSim 并行编译请选择自动、关闭或 2～64。"))
        if not 1 <= self.timeout <= 86400:
            raise ValueError(tr("超时范围为 1～86400 秒"))
        for d in self.defines:
            if not IDENTIFIER.fullmatch(d.split("=", 1)[0]) or any(c in d for c in "\r\n\x00"):
                raise ValueError(tr("无效宏 {0!r}，请使用 NAME 或 NAME=VALUE", d))
        for arg in self.plusargs:
            if not re.fullmatch(r"\+[a-zA-Z0-9_./:=,+-]+", arg):
                raise ValueError(tr("仿真参数需以 + 开头，示例 +SEED=1，当前为 {0!r}", arg))
        resource_paths(self.resources)
        for item in self.vhdl:
            if Path(item).suffix.lower() not in VHDL or any(c in item for c in "\n\r\x00"):
                raise ValueError(tr("XSim 补充模型只接受 .vhd 或 .vhdl 文件。"))
        for name in self.xsim_libraries:
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", name):
                raise ValueError(tr("无效的 XSim 逻辑库名 {0!r}，请只填写已映射的库名。", name))

    def update(self, source):
        for prop in fields(self):
            if prop.name not in source:
                continue
            item = source[prop.name]
            default = getattr(self, prop.name)
            if type(default) != type(item) or (
                isinstance(item, list) and not all(isinstance(x, str) for x in item)
            ):
                raise ValueError(tr("配置字段类型错误 {0}", prop.name))
            setattr(self, prop.name, item)
        self.validate()


def walk_folder(root: Path):
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(
            [
                d
                for d in dirs
                if not d.startswith(".")
                and d.lower() not in IGNORE
                and not d.lower().endswith((".gen", ".runs", ".cache", ".sim", ".hw", ".ip_user_files"))
                and not (Path(folder) / d).is_symlink()
                and not getattr(Path(folder) / d, "is_junction", lambda: False)()
            ],
            key=natural,
        )
        for f in sorted(files, key=natural):
            p = Path(folder) / f
            if not f.startswith(".") and p.suffix.lower() in VISIBLE and not p.is_symlink():
                yield p


@dataclass
class Project:
    root: Path
    files: list[Path] = field(default_factory=list)
    options: Options = field(default_factory=Options)
    xpr: Path | None = None
    warnings: list[str] = field(default_factory=list)
    sim_files: set[Path] = field(default_factory=set)
    ip_files: list[Path] = field(default_factory=list)
    block_files: list[Path] = field(default_factory=list)
    simset: str = ""
    filelist: Path | None = None
    manifests: dict[Path, str] = field(default_factory=dict)
    list_defaults: dict = field(default_factory=dict)
    xpr_dialects: dict[Path, str] = field(default_factory=dict)
    substitutions: list[dict] = field(default_factory=list)
    config_hash: str = field(default="", repr=False, compare=False)
    unknown_options: dict = field(default_factory=dict, repr=False, compare=False)

    def xsim_type(self, source):
        mode = self.options.xsim_dialect
        if mode == "auto" and self.xpr:
            if source in self.xpr_dialects:
                return self.xpr_dialects[source]
            mode = "extension"
        if source.suffix.lower() == ".sv":
            return "sv"
        return "verilog" if mode == "extension" or self.options.language == "2005" else "sv"

    @property
    def location(self):
        return self.xpr or self.filelist or self.root

    @property
    def title(self):
        return self.filelist.name if self.filelist else self.xpr.stem if self.xpr else self.root.name

    @property
    def model_files(self):
        return list(dict.fromkeys([*self.ip_files, *self.block_files]))

    def list_changed(self):
        try:
            if disk_version(self.config) != self.config_hash:
                return True
            return any(
                not path.is_file()
                or path.stat().st_size > (64 if self.xpr == path else 4) * 1024 * 1024
                or digest(path.read_bytes()) != stamp
                for path, stamp in self.manifests.items()
            )
        except OSError:
            return True

    @property
    def folder(self):
        if self.filelist:
            return self.root / ".verilog-studio" / ("list-" + self.filelist.name)
        return self.root / ".verilog-studio" / (self.xpr.stem if self.xpr else "folder")

    @property
    def config(self):
        return self.folder / "project.json"

    def rel(self, file):
        return norm(file, self.root)

    def path(self, rel):
        return (self.root / rel).resolve()

    def save(self):
        if self.substitutions:
            raise ValueError(tr("替代模型只用于当前运行，不能覆盖工程的编译设置。"))
        self.options.validate()
        data = asdict(self.options)
        if self.filelist:
            data = {key: val for key, val in data.items() if self.list_defaults.get(key) != val}
        if self.list_changed():
            raise ValueError(tr("磁盘中的工程配置或编译清单已发生变化。请刷新工程后再保存。"))
        self.config_hash = save_json(
            self.config, {**self.unknown_options, **data}, expected_hash=self.config_hash
        )

    def is_tb(self, file):
        return (
            file in self.sim_files
            or tb_name(file.stem)
            or bool(re.search(r"(?:^|/)(tb|testbench|sim(?:_\d+)?|simulation|tests?)/", self.rel(file), re.I))
        )

    @property
    def sources(self):
        banned = {self.path(s) for s in self.options.excluded}
        files = [p for p in self.files if p.suffix.lower() in RTL and p not in banned]
        positions = {self.path(x): n for n, x in enumerate(self.options.order)}
        return sorted(
            files,
            key=lambda p: positions.get(
                p,
                len(positions)
                + (0 if re.search(r"(_pkg|_package|^pkg_)", p.stem) else (2 if self.is_tb(p) else 1)),
            ),
        )

    @property
    def includes(self):
        return list(
            dict.fromkeys(
                [self.path(i) for i in self.options.includes]
                + [self.root]
                + [p.parent for p in self.files if p.suffix.lower() in HEADERS]
            )
        )

    def add(self, path):
        path = path.resolve()
        if path not in self.files:
            self.files.append(path)
        if (self.xpr or self.filelist or not path.is_relative_to(self.root)) and self.rel(
            path
        ) not in self.options.extras:
            self.options.extras.append(self.rel(path))

    @classmethod
    def open(cls, location: Path):
        path = location.resolve()
        if not path.exists():
            raise FileNotFoundError(str(path))
        obj = cls(path if path.is_dir() else path.parent)
        if path.is_file() and path.suffix.lower() == ".xpr":
            obj.xpr = path
            obj._xpr()
        elif path.is_file() and path.suffix.lower() in FILELISTS:
            from .filelist import FileList

            parsed = FileList(path).read()
            obj.filelist = path
            obj.manifests = parsed.stamps
            obj.files = parsed.files
            obj.options = parsed.options
            obj.list_defaults = asdict(parsed.options)
            obj.warnings = parsed.warnings
        else:
            for file in walk_folder(obj.root):
                if len(obj.files) >= MAX_FILES:
                    obj.warnings.append(tr("已显示前 {0} 个文件，请缩小目录范围或导入 .xpr。", MAX_FILES))
                    break
                obj.files.append(file)
        if obj.config.is_file():
            try:
                if obj.config.stat().st_size > 16 * 1024 * 1024:
                    raise ValueError(tr("工程配置文件超过 16 MiB。"))
                raw = obj.config.read_bytes()
                cfg = json.loads(raw.decode("utf-8-sig"))
                obj.config_hash = digest(raw)
                if not isinstance(cfg, dict):
                    raise ValueError(tr("工程配置格式错误"))
                obj.options.update(cfg)
                fields_known = {f.name for f in fields(Options)}
                obj.unknown_options = {k: v for k, v in cfg.items() if k not in fields_known}
                if obj.filelist:
                    overrides = sorted(
                        set(cfg) & {"order", "defines", "includes", "language", "top", "excluded", "extras"}
                    )
                    if overrides:
                        obj.warnings.append(tr("本机工程设置已覆盖清单部分字段  ") + "、".join(overrides))
            except (ValueError, TypeError, OSError, RecursionError) as exc:
                raise ValueError(tr("{0} 读取失败，请修复该文件后重新打开。{1}", obj.config, exc)) from exc
        for s in dict.fromkeys(obj.options.extras + obj.options.vhdl):
            p = obj.path(s)
            if p.is_file() and p not in obj.files:
                obj.files.append(p)
            elif not p.is_file():
                obj.warnings.append(tr("附加源文件缺失 {0}", p))
        return obj

    def _xpr(self):
        if self.xpr.stat().st_size > 64 * 1024 * 1024:
            raise ValueError(tr("XPR 清单超过 64 MiB，无法载入。"))
        raw = self.xpr.read_bytes()
        self.manifests[self.xpr] = digest(raw)
        xml = ET.fromstring(raw)

        def resolve(s):
            for token, repl in (
                ("$PPRDIR", "."),
                ("$PSRCDIR", self.xpr.stem + ".srcs"),
                ("$PGENDIR", self.xpr.stem + ".gen"),
                ("$PRUNDIR", self.xpr.stem + ".runs"),
            ):
                s = s.replace(token, repl)
            return self.path(s)

        options = {a.get("Name"): a.get("Val") for a in xml.findall("./Configuration/Option")}
        sets = xml.findall("./FileSets/FileSet")
        sims = [s.get("Name") for s in sets if s.get("Type") == "SimulationSrcs"]
        self.simset = options.get("ActiveSimSet") or ("sim_1" if "sim_1" in sims else next(iter(sims), ""))
        design_set = options.get("ActiveSrcSet", "sources_1")
        for fs in sets:
            if fs.get("Name") == self.simset:
                design_set = next(
                    (o.get("Val") for o in fs.findall("Config/Option") if o.get("Name") == "SrcSet"),
                    design_set,
                )
        disabled = 0
        for fs in sets:
            kind = fs.get("Type")
            if kind == "BlockSrcs":
                for f in fs.findall("File"):
                    if f.get("Path") and Path(f.get("Path")).suffix.lower() in (
                        ".xci",
                        ".xcix",
                        ".bd",
                        ".vhd",
                        ".vhdl",
                    ):
                        self.block_files.append(resolve(f.get("Path")))
                continue
            if kind not in ("DesignSrcs", "SimulationSrcs", "Constrs"):
                continue
            sim = kind == "SimulationSrcs"
            if sim and fs.get("Name") != self.simset:
                continue
            if kind == "DesignSrcs" and fs.get("Name") != design_set:
                continue
            if kind == "Constrs" and fs.get("Name") != options.get("ConstrsSet", "constrs_1"):
                continue
            for opt in fs.findall("Config/Option"):
                name, val = opt.get("Name"), opt.get("Val", "")
                if name == "TopModule" and val:
                    if sim:
                        self.options.top = val
                    elif kind == "DesignSrcs":
                        self.options.design = val
                if name in ("VerilogDefines", "IncludeDirs", "VerilogDefine", "IncludeDir"):
                    vals = [a or b for a, b in re.findall(r"\{([^{}]+)\}|([^\s;{}]+)", val)]
                    for v in vals:
                        dest = self.options.defines if "Define" in name else self.options.includes
                        value = v if "Define" in name else self.rel(resolve(v))
                        if value not in dest:
                            dest.append(value)
            for f in fs.findall("File"):
                if not f.get("Path"):
                    continue
                path = resolve(f.get("Path"))
                attrs = [(x.get("Name"), x.get("Val", "")) for x in f.findall("./FileInfo/Attr")]
                used = [v.lower() for k, v in attrs if k == "UsedIn"]
                if any(
                    k in ("AutoDisabled", "IsAutoDisabled", "IsUserDisabled", "UserDisabled")
                    and v.lower() in ("1", "true", "yes")
                    or k in ("IsEnabled", "Enabled")
                    and v.lower() in ("0", "false")
                    for k, v in attrs
                ) or (used and "simulation" not in used and kind != "Constrs"):
                    disabled += 1
                    continue
                if path.suffix.lower() in (".xci", ".bd", ".vhd", ".vhdl", ".dcp", ".xcix"):
                    self.ip_files.append(path)
                    continue
                if not path.is_file():
                    self.warnings.append(tr("XPR 引用文件缺失 {0}", self.rel(path)))
                elif path.suffix.lower() in VISIBLE:
                    info = f.find("FileInfo")
                    types = [v for k, v in attrs if k in ("FileType", "SFType", "Type")]
                    if info is not None:
                        types.extend(info.get(k, "") for k in ("SFType", "FileType", "Type"))
                    for val in types:
                        explicit = {
                            "systemverilog": "sv",
                            "sverilog": "sv",
                            "verilog": "verilog",
                            "sv": "sv",
                        }.get(val.replace(" ", "").lower())
                        if explicit:
                            self.xpr_dialects[path] = explicit
                            break
                    if path not in self.files:
                        self.files.append(path)
                    if sim:
                        self.sim_files.add(path)
        if disabled:
            self.warnings.append(tr("跳过 {0} 个被禁用或未用于仿真的文件。", disabled))
        if self.model_files:
            self.warnings.append(
                tr(
                    "含 {0} 个 IP、BD 或非 Verilog 引用。按 Ctrl+Shift+D 查看当前顶层的仿真依赖。",
                    len(self.model_files),
                )
            )
