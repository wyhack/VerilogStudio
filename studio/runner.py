"""Reproducible source snapshots and cancellable local RTL runs."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import ROOT
from .ai import PRESETS
from .buffers import INCLUDE
from .diagnostics import Collection
from .hdl import Index, Issue, select_sources
from .i18n import tr
from .netlist import global_block, is_netlist
from .project import HEADERS, RTL, VHDL, Project, resource_paths
from .storage import app_home, digest, json_data, read_source, save_json

STATUS = {
    "passed": tr("自检通过"),
    "failed": tr("失败"),
    "complete": tr("结束 · 无自检结论"),
    "timeout": tr("超时"),
    "stopped": tr("已停止"),
    "checked": tr("检查通过"),
    "running": tr("运行中"),
}
STAGES = {"compile": tr("编译"), "elaborate": tr("展开"), "simulate": tr("仿真"), "prepare": tr("准备")}
MAX_WAVE = 256 * 1024 * 1024
MAX_LOG = 16 * 1024 * 1024
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def tool_environment():
    """Do not pass known AI key environment variables to compilers and viewers."""
    omit = {entry[3].upper() for entry in PRESETS.values() if entry[3]}
    omit.update({"DASHSCOPE_API_KEY", "KIMI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_AUTH_TOKEN"})
    return {key: os.environ[key] for key in os.environ if key.upper() not in omit}


def local_bin() -> Path:
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else ROOT


def safe_which(name):
    # Exclude the working directory from implicit program discovery on Windows.
    for folder in os.get_exec_path():
        if folder and Path(folder).is_absolute():
            for ext in (".exe", ".bat", ".cmd") if os.name == "nt" else ("",):
                path = Path(folder.strip('"')) / (name + ext)
                if path.is_file():
                    return str(path.resolve())
    return ""


@dataclass
class Tools:
    iverilog: str = ""
    vvp: str = ""
    xvlog: str = ""
    xelab: str = ""
    xsim: str = ""
    viewer: str = ""
    pcb: str = ""

    @classmethod
    def discover(cls):
        cfg = json_data(app_home() / "tools.json")
        ic_dirs = [
            Path(cfg.get("icarus_dir") or "invalid") if cfg.get("icarus_dir") else None,
            local_bin() / "iverilog/bin",
            ROOT / "iverilog/bin",
        ]
        if safe_which("iverilog"):
            ic_dirs.append(Path(safe_which("iverilog")).parent)
        if os.name == "nt":
            ic_dirs.append(Path("C:/iverilog/bin"))
        viv_dirs = []
        if cfg.get("xsim_dir"):
            viv_dirs.append(Path(cfg["xsim_dir"]))
        if os.environ.get("XILINX_VIVADO"):
            viv_dirs.append(Path(os.environ["XILINX_VIVADO"]) / "bin")
        if safe_which("xvlog"):
            viv_dirs.append(Path(safe_which("xvlog")).parent)

        def group(dirs, names, ext):
            for d in dirs:
                if not d or not d.is_absolute():
                    continue
                programs = [d / (n + (ext if os.name == "nt" else "")) for n in names]
                if all(p.is_file() for p in programs):
                    return [str(p.resolve()) for p in programs]
            return [""] * len(names)

        def configured(name, fallbacks):
            for s in [cfg.get(name), *fallbacks]:
                if s and Path(s).is_absolute() and Path(s).is_file():
                    return str(Path(s).resolve())
            return ""

        return cls(
            *group(ic_dirs, ["iverilog", "vvp"], ".exe"),
            *group(viv_dirs, ["xvlog", "xelab", "xsim"], ".bat"),
            configured("viewer", [safe_which("surfer"), safe_which("gtkwave")]),
            configured("pcb", [local_bin() / "pcb2xdc.exe", local_bin().parent / "pcb2xdc.exe"]),
        )

    @property
    def xvhdl(self):
        return (
            str(Path(self.xsim).with_name("xvhdl.bat" if os.name == "nt" else "xvhdl")) if self.xsim else ""
        )

    @property
    def glbl(self):
        return Path(self.xsim).parent.parent / "data" / "verilog" / "src" / "glbl.v"

    def validate(self, backend, options=None):
        if options:
            options.validate_backend(backend)
        if backend == "Icarus" and not (self.iverilog and self.vvp):
            raise ValueError(tr("未找到 iverilog 和 vvp，请在“工具路径”中指定 Icarus 的 bin 目录。"))
        if backend == "XSim" and not all([self.xvlog, self.xelab, self.xsim]):
            raise ValueError(tr("未找到 XSim，请在“工具路径”中指定 Vivado 的 bin 目录。"))
        if options and options.vhdl and not Path(self.xvhdl).is_file():
            raise ValueError(tr("当前 Vivado 的 bin 目录中缺少 xvhdl，请检查安装。"))


@dataclass
class Result:
    top: str
    backend: str
    mode: str
    folder: Path
    status: str = "running"
    stage: str = "prepare"
    elapsed: float = 0
    wave: Path | None = None
    issues: list[Issue] = field(default_factory=list)
    marker: str = ""
    failure_fs: int | None = None
    wave_end_fs: int | None = None
    wave_digest: str = ""
    queue_wait: float = 0
    cpu_samples: list[float] = field(default_factory=list)
    diagnostics: Collection = field(default_factory=Collection, repr=False)

    @property
    def log(self):
        return self.folder / "run.log"

    def write(self):
        save_json(
            self.folder / "result.json",
            {
                "top": self.top,
                "backend": self.backend,
                "mode": self.mode,
                "status": self.status,
                "stage": self.stage,
                "elapsed": self.elapsed,
                "queue_wait": self.queue_wait,
                "cpu_samples": self.cpu_samples,
                "wave": self.wave.relative_to(self.folder).as_posix() if self.wave else "",
                "marker": self.marker[:600],
                "problems": len(self.issues),
                "occurrences": self.diagnostics.total,
                "omitted": self.diagnostics.omitted,
                "failure_fs": self.failure_fs,
                "wave_end_fs": self.wave_end_fs,
                "wave_sha256": self.wave_digest,
            },
        )

    @classmethod
    def restore(cls, folder):
        # A partial or migrated run must never make the workspace unreadable.
        try:
            path = folder / "result.json"
            if not path.is_file() or path.is_symlink() or path.stat().st_size > 512 * 1024:
                return None
            d = json_data(path)
        except (OSError, ValueError):
            return None
        if not isinstance(d.get("status"), str) or d["status"] not in STATUS:
            return None
        for k in ("top", "backend", "mode", "stage", "marker", "wave", "wave_sha256"):
            if not isinstance(d.get(k, ""), str) or len(d.get(k, "")) > 8192 or "\x00" in d.get(k, ""):
                return None

        def number(n, limit):
            return type(n) in (int, float) and 0 <= n <= limit

        for key in ("elapsed", "queue_wait"):
            if not number(d.get(key, 0), 1e10):
                return None
        samples = d.get("cpu_samples", [])
        if not isinstance(samples, list) or len(samples) > 4096 or not all(number(n, 100) for n in samples):
            return None

        wave = None
        if d.get("wave"):
            relative = Path(d["wave"])
            if (
                not relative.anchor
                and ".." not in relative.parts
                and ":" not in str(relative)
                and relative.suffix.lower() == ".vcd"
                and not relative.is_reserved()
            ):
                try:
                    candidate = (folder / relative).resolve()
                    if candidate.is_relative_to(folder.resolve()) and candidate.is_file():
                        wave = candidate
                except (OSError, ValueError, RuntimeError):
                    pass
        stamp = d.get("failure_fs")
        if type(stamp) is not int or not 0 <= stamp < 10**40 or d["status"] != "failed":
            stamp = None
        end = d.get("wave_end_fs")
        if type(end) is not int or not 0 <= end < 10**40:
            end = None
        return cls(
            d.get("top", "?"),
            d.get("backend", ""),
            d.get("mode", ""),
            folder,
            d["status"],
            d.get("stage", ""),
            float(d.get("elapsed", 0)),
            wave,
            [],
            d.get("marker", ""),
            stamp,
            end,
            str(d.get("wave_sha256", "")),
            float(d.get("queue_wait", 0)),
            list(d.get("cpu_samples", [])),
        )


def history(project, limit=100):
    folder = project.folder / "runs"
    if not folder.is_dir():
        return []
    ret = []
    try:
        children = sorted(folder.iterdir(), reverse=True)
    except OSError:
        return []
    for child in children:
        if child.is_dir() and not child.is_symlink() and child.resolve().is_relative_to(folder.resolve()):
            try:
                r = Result.restore(child)
                if r:
                    ret.append(r)
            except (TypeError, OSError, ValueError, KeyError):
                continue
        if len(ret) >= limit:
            break
    return ret


# A path prefix can start only at the beginning of a non-delimiter run.
# Do not try every suffix of a long vector while looking for a source name.
_SOURCE_PATH = re.compile(r'(?:(?<![^\s\["])[^\s\["]*[/\\])?src[/\\](vs\d+\.\w+)')


class Snapshot:
    """Use short ASCII source names for older Windows tools, retaining a line map."""

    include = INCLUDE

    def __init__(self, project: Project, folder: Path):
        self.project = project
        self.folder = folder
        self.files: dict[Path, str] = {}
        self.names: dict[str, Path] = {}
        self.hashes = {}
        self.includes = project.includes
        self.with_dump = set()
        self.global_defs = {}
        self.embedded_glbl = ""
        self.mask_glbl = set()
        self.natural = []
        self.models = []
        self.skipped = []
        (folder / "src").mkdir(exist_ok=True)

    def stage(self, path: Path, depth=0) -> str:
        path = path.resolve()
        if path in self.files:
            return self.files[path]
        if depth > 64 or len(self.files) > 10000:
            raise ValueError(tr("引用层次或文件数过大，请核对 include 路径。"))
        if not path.is_file():
            raise ValueError(tr("源文件不存在 {0}", path))
        if path.stat().st_size > 64 * 1024 * 1024:
            raise ValueError(tr("单个 RTL 源文件超过 64 MiB {0}", path))
        suffix = path.suffix.lower() if path.suffix.lower() in RTL | HEADERS | VHDL else ".vh"
        name = f"src/vs{len(self.files):05d}{suffix}"
        self.files[path] = name
        self.names[Path(name).name] = path
        text = read_source(path)
        if suffix in RTL and self.project.options.backend == "XSim" and "glbl" in text:
            block = global_block(text)
            if block is not None:
                self.global_defs[name] = block
        self.hashes[name] = digest(text.encode("utf-8"))
        stripped = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', " ", text, flags=re.S)
        for m in re.finditer(r"\bmodule\s+(?:automatic\s+)?([\w$]+)\b(.*?)\bendmodule\b", stripped, re.S):
            if re.search(r"\$dump(?:vars|file)\s*\(", m[2]):
                self.with_dump.add(m[1])

        def resolve(m):
            inc = Path(m[2])
            candidates = [path.parent / inc] + [d / inc for d in self.includes]
            valid = next((p for p in candidates if p.is_file()), None)
            if valid:
                return m[1] + '"' + self.stage(valid, depth + 1) + '"'
            return m[0]

        mapped = text if suffix in VHDL else self.include.sub(resolve, text)
        # Keep an exact normalized source only where the compiler copy has rewritten include paths.
        if mapped != text:
            original = self.folder / "original" / name
            original.parent.mkdir(parents=True, exist_ok=True)
            original.write_text(text, encoding="utf-8", newline="\n")
        (self.folder / name).write_text(mapped, encoding="utf-8", newline="\n")
        return name

    def sources_for_top(self, top, cancelled):
        active = self.project.sources
        if not self.project.options.isolate_tests or len(active) < 2:
            return active
        index = Index(self.project).scan(cancelled)
        keep, self.skipped = select_sources(self.project, top, index)
        return keep

    def prepare_global(self, tools):
        cfg = self.project.options
        by_name = {name: path for path, name in self.files.items()}
        defs = [n for n in self.natural if n in self.global_defs]
        generated = [n for n in defs if is_netlist(by_name[n])]
        labels = "、".join(self.project.rel(by_name[n]) for n in defs[:6])
        if generated:
            if any(d.split("=", 1)[0] == "GLBL" for d in cfg.defines):
                raise ValueError(tr("功能网表内含 glbl，当前又显式定义了 GLBL。请核对宏和全局模块来源。"))
            if len(defs) > 1:
                first = self.global_defs[defs[0]]
                if (
                    len(generated) != len(defs)
                    or not first.guarded
                    or not all(self.global_defs[n] == first for n in defs[1:])
                ):
                    raise ValueError(
                        tr("多份 glbl 的保护或内容不一致，无法安全合并。请核对版本和输入文件。") + labels
                    )
                self.mask_glbl.update(defs[1:])
            self.embedded_glbl = defs[0]
        elif cfg.xsim_glbl:
            glbl = tools.glbl.resolve()
            if glbl in self.files or defs:
                raise ValueError(tr("glbl.v 已在工程输入中，不能重复加载。") + labels)
            if not glbl.is_file():
                raise ValueError(tr("当前 Vivado 安装中未找到 data/verilog/src/glbl.v。"))
            self.natural.append(self.stage(glbl))

    def create(self, top, cancelled, tools=None):
        if self.project.list_changed():
            raise ValueError(tr("编译清单在准备仿真时已变动，请刷新后重试。"))
        if not self.project.sources:
            raise ValueError(tr("没有参与编译的 .v 或 .sv 文件，请检查工程或源文件勾选。"))
        for p in self.sources_for_top(top, cancelled):
            if cancelled():
                raise InterruptedError
            self.natural.append(self.stage(p))
        for p in dict.fromkeys(self.project.path(p) for p in self.project.options.vhdl):
            if cancelled():
                raise InterruptedError
            self.models.append(self.stage(p))
        if self.project.options.backend == "XSim":
            self.prepare_global(tools or Tools.discover())
        resources = {}
        resource_map = {}
        for source, r in resource_paths(self.project.options.resources):
            if cancelled():
                raise InterruptedError
            path = self.project.path(source)
            target = (self.folder / r).resolve()
            if (
                not path.is_relative_to(self.project.root)
                or not path.is_file()
                or not target.is_relative_to(self.folder.resolve())
                or target.is_relative_to((self.folder / "src").resolve())
                or target.is_relative_to((self.folder / "original").resolve())
                or target.exists()
                or re.fullmatch(r"vs_xvlog_\d+\.prj", target.name, re.I)
                or target.name.lower()
                in {
                    "run.log",
                    "result.json",
                    "crosscheck.json",
                    "snapshot.json",
                    "files.prj",
                    "models.prj",
                    "simulate.tcl",
                    "sources.f",
                }
            ):
                raise ValueError(tr("仿真数据路径不可用 {0} => {1}", source, r))
            target.parent.mkdir(parents=True, exist_ok=True)
            import hashlib

            before = path.stat()
            hash_data = hashlib.sha256()
            size = 0
            with path.open("rb") as stream, target.open("xb") as out:
                while block := stream.read(1024 * 1024):
                    if cancelled():
                        raise InterruptedError
                    size += len(block)
                    if size > before.st_size:
                        raise ValueError(tr("仿真输入正在变动，请在文件写完后重试。  {0}", source))
                    out.write(block)
                    hash_data.update(block)
            after = path.stat()
            if (
                before.st_size != size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ino != after.st_ino
                or after.st_size != size
            ):
                raise ValueError(tr("复制期间仿真输入已变动，请重试。  {0}", source))
            resources[r] = hash_data.hexdigest()
            resource_map[r] = source
        save_json(
            self.folder / "snapshot.json",
            {
                "top": top,
                "options": asdict(self.project.options),
                "compiled": self.natural + self.models,
                "substitutions": self.project.substitutions,
                # Record the project's planned per-file dialect on both sides. This
                # keeps XPR file type changes detectable between two engine runs.
                "xsim_types": {name: self.project.xsim_type(self.original(name)) for name in self.natural},
                "filelists": {self.project.rel(k): v for k, v in self.project.manifests.items()},
                "sources": {name: self.project.rel(path) for path, name in self.files.items()},
                "sha256_utf8_lf": self.hashes,
                "data_files": resources,
                "data_sources": resource_map,
                "skipped_tests": self.skipped,
                "xsim_embedded_glbl": self.embedded_glbl,
                "xsim_define_glbl_only": sorted(self.mask_glbl),
            },
        )

    def original(self, name):
        name = name.strip().strip('"').replace("\\", "/")
        return self.names.get(name.split("/")[-1]) or self.project.path(name)

    def display(self, raw):
        if "src/vs" not in raw and "src\\vs" not in raw:
            return raw

        def subst(m):
            return self.project.rel(self.names[m[1]]) if m[1] in self.names else m[0]

        return _SOURCE_PATH.sub(subst, raw)

    def parse_issue(self, raw, backend):
        if ":" not in raw:
            return None
        # Windows drive letters and path spaces are allowed.
        raw = raw.strip()
        severity = re.match(r"^(ERROR|FATAL|WARNING|CRITICAL WARNING):\s*", raw, re.I)
        if severity:
            kind = tr("警告") if "WARNING" in severity[1].upper() else tr("错误")
            detail = raw[severity.end() :]
            # XSim diagnostics end in [file:line], including a separate [VRFC ...] tag.
            m = re.match(r"^(.*?)\s*\[([^\[\]]+?):(\d{1,9})(?::(\d{1,9}))?\]\s*$", detail)
            if m:
                return Issue(kind, self.original(m[2]), int(m[3]), m[1], int(m[4] or 1), backend)
            # XSim also prints source locations before a timescale warning.
            m = re.match(r'^(\[[^\]]+\]\s+)"([^"]+)"\s+Line\s+(\d{1,9})\.\s*(.*)$', detail, re.I)
            if m:
                return Issue(kind, self.original(m[2]), int(m[3]), m[1] + m[4], source=backend)
            # $warning / $error / $fatal printed by the runtime.
            m = re.match(r"^(.+?\.(?:v|sv|vh|svh|inc)):(\d{1,9}):\s*(.*)$", detail, re.I)
            if m:
                return Issue(kind, self.original(m[1]), int(m[2]), m[3], source=backend)
            return Issue(kind, None, 0, raw, source=backend)
        m = re.match(r"^(.*?\.(?:v|sv|vh|svh|inc)):(\d{1,9}):\s*(.*)$", raw, re.I)
        if m:
            msg = m[3].strip()
            if msg.startswith("$finish") or msg.startswith("$stop"):
                return None
            return Issue(
                tr("警告")
                if re.search(r"\bwarning\b|sorry:|^\s*:\s*(?:the inherited timescale|note)", msg, re.I)
                else tr("错误"),
                self.original(m[1]),
                int(m[2]),
                msg,
                source=backend,
            )
        return None
