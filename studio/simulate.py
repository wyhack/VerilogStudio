"""Two backends share logging, first-failure detection, history and process lifetime."""

from __future__ import annotations

import ctypes
import os
import queue
import re
import signal
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .hdl import Issue
from .i18n import tr
from .jobqueue import VivadoSlot
from .project import IDENTIFIER, Project
from .runner import (
    HIDDEN,
    MAX_LOG,
    MAX_WAVE,
    STAGES,
    STATUS,
    Result,
    Snapshot,
    Tools,
    tool_environment,
)
from .storage import decode, file_digest
from .vcd import SCALE, decimal_divisor


def short_path(path):
    path = str(path)
    if os.name != "nt":
        return path
    buf = ctypes.create_unicode_buffer(32768)
    n = ctypes.windll.kernel32.GetShortPathNameW(path, buf, len(buf))
    return buf.value if 0 < n < len(buf) else path


# Some Windows Icarus builds pass their helper paths through a shell without
# quoting them. -B accepts a simple directory name. Keep it valid through vvp
# because run.vvp also references the VPI modules relative to this location.
_IVL_COMPONENTS = (
    "ivl.exe", "ivlpp.exe",
    "null.conf", "null-s.conf", "null.tgt", "vvp.conf", "vvp-s.conf", "vvp.tgt",
    "system.vpi", "vhdl_sys.vpi", "vhdl_textio.vpi", "v2005_math.vpi", "va_math.vpi", "v2009.vpi",
)
_PLAIN_PATH = re.compile(r"[A-Za-z0-9_:.~\\-]+")


@contextmanager
def _icarus_helpers(executable, folder, check):
    if os.name != "nt" or not executable or _PLAIN_PATH.fullmatch(str(executable)):
        yield []
        return
    source = Path(executable).parent.parent / "lib" / "ivl"
    if not (source / "ivl.exe").is_file():
        # Preserve custom installations that locate their tools differently.
        yield []
        return
    compact = short_path(source)
    if _PLAIN_PATH.fullmatch(compact):
        yield ["-B", compact]
        return
    try:
        relative = os.path.relpath(source, folder)
    except ValueError:  # Different Windows volumes.
        relative = ""
    if _PLAIN_PATH.fullmatch(relative):
        yield ["-B", relative]
        return
    # A new private name per run avoids sharing DLLs between concurrent jobs.
    # Only copy the simulator's named helpers. Never collect the install tree.
    with TemporaryDirectory(dir=folder, prefix="vs_ivl_") as temp:
        work = Path(temp)
        for name in _IVL_COMPONENTS:
            check()
            original = source / name
            if original.is_file() and not original.is_symlink():
                shutil.copyfile(original, work / name)
        yield ["-B", work.name]


def _terminate(process):
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                [
                    str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                    "/PID",
                    str(process.pid),
                    "/T",
                    "/F",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=HIDDEN,
                timeout=4,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


def _arguments(argv):
    if os.name != "nt" or not argv[0].lower().endswith((".cmd", ".bat")):
        return argv
    if any(re.search(r'["%&|<>^!\r\n]', v) for v in argv):
        raise ValueError(tr("XSim 批处理参数含不安全的特殊字符。请使用普通路径，字符串宏可写入工程头文件。"))
    cmd = str(Path(os.environ["SystemRoot"]) / "System32/cmd.exe")
    return f'"{cmd}" /d /v:off /s /c "{subprocess.list2cmdline(argv)}"'


def _steps(snapshot, tools, top, checking, log, icarus_args=()):
    cfg = snapshot.project.options
    folder = snapshot.folder
    defines = cfg.defines
    include_dirs = list(
        dict.fromkeys(["."] + [short_path(p).replace("\\", "/") for p in snapshot.includes if p.is_dir()])
    )
    if cfg.backend == "Icarus":
        extra = []
        if not checking and cfg.wave:
            if top in snapshot.with_dump:
                log(tr("顶层已声明波形任务，沿用 Testbench 自己的输出设置。"))
            else:
                (folder / "trace.v").write_text(
                    "`timescale 1ns / 1ps\n// 独立仿真根节点，仅记录被测层次\nmodule vs_internal_trace;\n\n"
                    "    // 由仿真工具写入当前运行目录\n    initial begin\n"
                    '        $dumpfile("wave.vcd");\n'
                    f"        $dumpvars(0, {top});\n    end\n\nendmodule\n",
                    encoding="utf-8",
                )
                extra = ["-s", "vs_internal_trace"]
        names = snapshot.natural + (["trace.v"] if extra else [])
        (folder / "sources.f").write_text("\n".join(names) + "\n", encoding="ascii")
        command = [short_path(tools.iverilog), *icarus_args, "-g" + cfg.language, "-Wall", "-s", top, *extra]
        command += ["-D" + x for x in defines]
        for p in include_dirs:
            if p.isascii():
                command += ["-I", p]
        command += (["-tnull"] if checking else ["-o", "run.vvp"]) + ["-f", "sources.f"]
        yield "compile", command
        if not checking:
            yield "simulate", [short_path(tools.vvp), "-n", "run.vvp", *cfg.plusargs]
    else:
        relaxation = ["--relax"] if cfg.xsim_relax else []
        if relaxation:
            log(tr("XSim 已启用 --relax，放宽语言规则。严格模式下的诊断可能不同。"))
        if snapshot.embedded_glbl:
            log(
                tr("功能网表内含 glbl，沿用 ")
                + snapshot.project.rel(snapshot.original(snapshot.embedded_glbl))
                + tr("。另有 {0} 份同内容的保护块按文件启用 GLBL 宏。", len(snapshot.mask_glbl))
            )
        # xvlog can start a new preprocessor context for each file. Apply the name guard only
        # to duplicate, verified netlists. Keep the original input order and source bytes.
        kinds = {name: snapshot.project.xsim_type(snapshot.original(name)) for name in snapshot.natural}
        num_sv = sum(lang == "sv" for lang in kinds.values())
        log(tr("XSim 文件语言    Verilog {0}    SystemVerilog {1}", len(kinds) - num_sv, num_sv))
        batches = groupby(snapshot.natural, key=snapshot.mask_glbl.__contains__)
        for number, (mask, group) in enumerate(batches):
            lines = []
            for name in group:
                lang = kinds[name]
                lines.append(f'{lang} xil_defaultlib "{name}"')
            project_file = f"vs_xvlog_{number:05d}.prj" if number else "files.prj"
            (folder / project_file).write_text("\n".join(lines + ["nosort", ""]), encoding="ascii")
            vlog = [tools.xvlog, *relaxation, "-prj", project_file]
            for d in defines:
                vlog += ["-d", d]
            if mask:
                vlog += ["-d", "GLBL"]
            for inc in include_dirs:
                if inc.isascii():
                    vlog += ["-i", inc]
            yield "compile", vlog
        libraries = [value for lib in dict.fromkeys(cfg.xsim_libraries) for value in ("-L", lib)]
        if snapshot.models:
            language = "vhdl2008" if cfg.vhdl_2008 else "vhdl"
            lines = [f'{language} xil_defaultlib "{p}"' for p in snapshot.models]
            (folder / "models.prj").write_text("\n".join(lines + ["nosort", ""]), encoding="ascii")
            yield "compile", [tools.xvhdl, *relaxation, "-prj", "models.prj", *libraries]
        yield (
            "elaborate",
            [
                tools.xelab,
                *relaxation,
                *([f"--O{cfg.xsim_opt}"] if cfg.xsim_opt >= 0 else []),
                *(["--mt", "off" if cfg.xsim_mt == 1 else str(cfg.xsim_mt)] if cfg.xsim_mt else []),
                *([] if checking else ["-debug", "typical"]),
                "-L",
                "unisims_ver",
                "-L",
                "unimacro_ver",
                "-L",
                "secureip",
                *libraries,
                "xil_defaultlib." + top,
                *(["xil_defaultlib.glbl"] if cfg.xsim_glbl else []),
                "-s",
                "studio_sim",
            ],
        )
        if not checking:
            script = ["open_vcd wave.vcd", "log_vcd [get_objects -r /*]"] if cfg.wave else []
            script.append("run all")
            if cfg.wave:
                # XSim omits the terminal timestamp during a quiet interval. Keep the VCD unchanged.
                script += [
                    "close_vcd",
                    "catch {",
                    "    set vs_end [current_time]",
                    "    set vs_file [open vs_finish.time {WRONLY CREAT EXCL}]",
                    "    puts $vs_file $vs_end",
                    "    close $vs_file",
                    "}",
                ]
            script.append("quit")
            (folder / "simulate.tcl").write_text("\n".join(script) + "\n", encoding="ascii")
            sim = [tools.xsim, "studio_sim", "-tclbatch", "simulate.tcl"]
            for a in cfg.plusargs:
                sim += ["-testplusarg", a[1:]]
            yield "simulate", sim


FAIL = re.compile(
    r"^\s*(?:(?:#|>>|\[TB\])\s*)?(?:(?:TEST[_ -]?)?(?:FAIL(?:ED|URE)?|ERROR|FATAL)|ASSERTION FAILED|\[FAIL\])(?:[\s:!.,(]|$)",
    re.I,
)
PASS = re.compile(r"^\s*(?:(?:#|>>|\[TB\])\s*)?(?:(?:TEST[_ -]?)?PASS(?:ED)?|\[PASS\])(?:[\s:!,.(]|$)", re.I)


def failure_time(line):
    """Parse explicit HDL simulation units only. %t and vendor defaults can differ."""
    match = re.search(
        r"(?:\b(?:t|time)\s*[:=]|@)\s*(\d{1,40})(?:\.(\d{1,32}))?\s*(fs|ps|ns|us|ms|s)\b",
        line.lower().replace("µ", "u").replace("μ", "u"),
    )
    if not match:
        return None
    tail = match[2] or ""
    stamp, rem = divmod(int(match[1] + tail) * SCALE[match[3]], decimal_divisor(tail))
    return stamp if not rem else None


def record_duration(result):
    """Only trust an explicit time from our XSim script and bind it to the original VCD bytes."""
    if result.backend != "XSim" or result.stage != "simulate" or result.status in ("timeout", "stopped"):
        return
    path = result.folder / "vs_finish.time"
    wave = result.folder / "wave.vcd"
    if result.wave != wave or not path.is_file() or path.stat().st_size > 96:
        return
    if wave.resolve().parent != result.folder.resolve() or path.resolve().parent != result.folder.resolve():
        return
    raw = path.read_text(encoding="ascii", errors="replace").strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?\s*(?:[fpnum]?s)", raw, re.I):
        return
    stamp = failure_time("t=" + raw)
    if stamp is not None and wave.stat().st_size <= MAX_WAVE:
        result.wave_digest = file_digest(wave)
        result.wave_end_fs = stamp


class Run:
    def __init__(
        self,
        project: Project,
        top: str,
        checking=False,
        tools=None,
        cancel=None,
        on_log=lambda line: None,
        on_stage=lambda s: None,
        out=None,
    ):
        self.project = project
        self.top = top.strip()
        self.checking = checking
        self.tools = tools or Tools.discover()
        self.cancel = cancel or threading.Event()
        self.on_log = on_log
        self.on_stage = on_stage
        tag = datetime.now().strftime("%Y%m%d-%H%M%S-%f-") + uuid4().hex[:5]
        folder = (out or project.folder / "runs") / tag
        self.result = Result(
            self.top, project.options.backend, tr("检查") if checking else tr("仿真"), folder
        )
        self.first_failure, self.pass_marker = "", ""
        self.read_failure_detail = False
        self.log_bytes = 0
        self.count = 0

    def _log(self, line):
        if self.log_bytes < MAX_LOG:
            self.outfile.write(line + "\n")
            if line.startswith("▶"):
                self.outfile.flush()
            self.log_bytes += len(line.encode("utf-8"))
            if self.log_bytes >= MAX_LOG:
                self.outfile.write(tr("日志已达到 16 MiB，后续输出不再写入文件。\n"))
        self.count += 1
        if self.count < 5000 or line.startswith(("▶", "■", "×", "✓")):
            self.on_log(line)
        elif self.count == 5000:
            self.on_log(tr("界面只显示前 5000 行，请查看本次运行日志。"))

    def _output(self, raw):
        try:
            line = decode(raw)[0].rstrip()
        except ValueError:
            line = raw.decode("utf-8", "replace").rstrip()
        if not line:
            return
        r = self.result
        self._log(self.snapshot.display(line))
        item = self.snapshot.parse_issue(line, r.backend)
        if item:
            r.diagnostics.add(item)
        if self.read_failure_detail:
            self.read_failure_detail = False
            if re.match(r"^\s*Time\s*:", line, re.I):
                r.failure_fs = failure_time(line)
        if not self.first_failure and (
            (item and item.kind == tr("错误")) or (r.stage == "simulate" and FAIL.match(line))
        ):
            self.first_failure = line
            if r.stage == "simulate":
                r.failure_fs = failure_time(line)
                self.read_failure_detail = r.failure_fs is None and bool(
                    re.match(r"^\s*(ERROR|FATAL):", line, re.I)
                )
        if r.stage == "simulate" and PASS.match(line):
            self.pass_marker = line

    def _check(self):
        if self.cancel.is_set():
            raise InterruptedError()
        if time.monotonic() > self.deadline:
            raise TimeoutError(tr("运行超时，请检查时钟、结束条件或增加超时秒数。"))

    def _execute(self, argv):
        self._check()
        self._log("  $ " + subprocess.list2cmdline(argv))
        cwd = short_path(self.result.folder)
        env = tool_environment()
        if os.name == "nt":
            temp = "." if self.result.backend == "Icarus" and not _PLAIN_PATH.fullmatch(cwd) else cwd
            env["TMP"] = env["TEMP"] = env["TMPDIR"] = temp
        env["PATH"] = str(Path(argv[0]).parent) + os.pathsep + env.get("PATH", "")
        # Don't inherit PyInstaller's private DLL search directory in vendor tools.
        if os.name == "nt" and getattr(sys, "frozen", False):
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        try:
            # This Windows Icarus build crashes at exit when stdin is NUL.
            process = subprocess.Popen(
                _arguments(argv),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.PIPE,
                cwd=cwd,
                env=env,
                creationflags=HIDDEN,
                start_new_session=os.name != "nt",
            )
            process.stdin.close()
        finally:
            if os.name == "nt" and getattr(sys, "frozen", False):
                ctypes.windll.kernel32.SetDllDirectoryW(str(sys._MEIPASS))
        messages = queue.Queue(maxsize=1024)
        ended = threading.Event()

        def pump():
            try:
                with process.stdout as stream:
                    while not ended.is_set():
                        raw = stream.readline(131072)
                        if not raw:
                            break
                        while not ended.is_set():
                            try:
                                messages.put(raw, timeout=0.1)
                                break
                            except queue.Full:
                                continue
            finally:
                ended.set()

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        check_at = 0
        try:
            while not ended.is_set() or not messages.empty() or process.poll() is None:
                self._check()
                now = time.monotonic()
                if now >= check_at:
                    check_at = now + 0.35
                    self.outfile.flush()
                    for wave in self.result.folder.glob("*.vcd"):
                        if wave.stat().st_size > MAX_WAVE:
                            raise ValueError(
                                tr("波形已超过 256 MiB，停止仿真。请缩小记录范围或关闭自动波形。")
                            )
                try:
                    self._output(messages.get(timeout=0.04))
                except queue.Empty:
                    continue
            return process.wait()
        finally:
            ended.set()
            _terminate(process)
            reader.join(timeout=0.5)

    def start(self) -> Result:
        r = self.result
        r.folder.mkdir(parents=True, exist_ok=False)
        start = time.monotonic()
        self.deadline = start + self.project.options.timeout
        with r.log.open("w", encoding="utf-8", newline="\n") as self.outfile:
            try:
                self._log(f"▶ {r.mode}  {r.top}   ·   {r.backend}   ·   {datetime.now():%Y-%m-%d %H:%M:%S}")
                self.project.options.validate()
                if not IDENTIFIER.fullmatch(self.top):
                    raise ValueError(tr("请先选择有效的仿真顶层。"))
                self.tools.validate(r.backend, self.project.options)
                self.snapshot = Snapshot(self.project, r.folder)
                self.snapshot.create(self.top, self.cancel.is_set, self.tools)
                for item in self.project.substitutions:
                    self._log(tr("仿真替代    ") + item["original"] + "  →  " + item["model"])
                    for note in item["notes"]:
                        self._log(tr("请核对    ") + note)
                if self.snapshot.skipped:
                    self._log(tr("跳过其他独立测试文件   ") + "、".join(self.snapshot.skipped))
                self._log(
                    tr(
                        "已记录 {0} 个源文件，超时 {1} 秒。",
                        len(self.snapshot.natural) + len(self.snapshot.models),
                        self.project.options.timeout,
                    )
                )
                turn = VivadoSlot(self.cancel, self._log, self.on_stage) if r.backend == "XSim" else None
                try:
                    helpers = _icarus_helpers(
                        self.tools.iverilog if r.backend == "Icarus" else None, r.folder, self._check
                    )
                    with turn or nullcontext() as slot, helpers as icarus_args:
                        for stage, args in _steps(
                            self.snapshot, self.tools, self.top, self.checking, self._log, icarus_args
                        ):
                            if slot:
                                slot.wait_cpu()
                                self.deadline = start + self.project.options.timeout + slot.seconds
                            r.stage = stage
                            self.on_stage(STAGES[stage])
                            self._log("▶ " + STAGES[stage])
                            code = self._execute(args)
                            if code or self.first_failure:
                                r.status = "failed"
                                r.marker = self.snapshot.display(self.first_failure) or tr(
                                    "{0}退出码 {1}", STAGES[stage], code
                                )
                                if not any(i.kind == tr("错误") for i in r.diagnostics.counts):
                                    r.diagnostics.add(Issue(tr("错误"), None, 0, r.marker, source=r.backend))
                                break
                        else:
                            r.status = (
                                "checked" if self.checking else ("passed" if self.pass_marker else "complete")
                            )
                            r.marker = self.pass_marker
                finally:
                    if turn:
                        r.queue_wait = round(turn.seconds, 3)
                        r.cpu_samples = turn.samples
                        self._log(tr("Vivado 排队及采样 {0:.3f} s，已从运行时限中扣除。", r.queue_wait))
            except InterruptedError:
                r.status = "stopped"
            except TimeoutError as exc:
                r.status, r.marker = "timeout", str(exc)
                r.diagnostics.add(Issue(tr("错误"), None, 0, str(exc), source=r.backend))
            except Exception as exc:
                r.status, r.marker = "failed", str(exc)
                r.diagnostics.add(Issue(tr("错误"), None, 0, str(exc), source=r.backend))
            if not self.checking:
                outputs = [
                    p
                    for p in r.folder.rglob("*.vcd")
                    if p.is_file() and p.stat().st_size and p.resolve().is_relative_to(r.folder.resolve())
                ]
                if outputs:
                    r.wave = max(outputs, key=lambda p: (p.name == "wave.vcd", p.stat().st_size))
                    self._log(tr("波形  ") + str(r.wave))
                    try:
                        record_duration(r)
                        if r.wave_end_fs is not None:
                            self._log(tr("XSim 报告的波形终点  {0} fs，已核对文件摘要。", r.wave_end_fs))
                    except OSError as exc:
                        self._log(tr("未能记录仿真终点，沿用 VCD 时间范围。") + str(exc))
            r.issues = list(r.diagnostics.counts)
            if r.diagnostics.total:
                self._log(
                    tr(
                        "诊断  {0} 项    ·    共 {1} 次    ·    超出明细上限 {2} 次",
                        len(r.issues),
                        r.diagnostics.total,
                        r.diagnostics.omitted,
                    )
                )
            try:
                r.diagnostics.persist(r.folder, self.project)
            except OSError as exc:
                self._log(tr("无法保存诊断快照。{0}", exc))
            r.elapsed = round(time.monotonic() - start, 3)
            self._log(f"■ {STATUS[r.status]}   ·   {r.elapsed:.3f} s   {r.marker[:500]}")
            self._log(tr("日志  ") + str(r.log))
        r.write()
        return r
