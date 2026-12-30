"""Headless, opt-in simulation using the same compilers and verdict rules as the GUI."""

from __future__ import annotations

import sys
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import VERSION
from .crosscheck import crosscheck
from .hdl import Index
from .i18n import tr
from .project import IDENTIFIER, Project
from .runner import Tools
from .simulate import Run
from .storage import json_data, save_json


def line(text):
    if sys.stdout:
        try:
            print(text, flush=True)
        except UnicodeError:
            print(text.encode("ascii", "backslashreplace").decode(), flush=True)


def batch(
    location,
    output,
    *,
    tops=(),
    all_tests=False,
    backend=None,
    checking=False,
    timeout=None,
    defines=(),
    plusargs=(),
    resources=(),
    vhdl=(),
    libraries=(),
    vhdl_2008=False,
    glbl=False,
    xsim_relax=False,
    xsim_opt=None,
    xsim_mt=None,
    auto_models=False,
    substitutions=(),
):
    """Store immutable session results and refresh only a Verilog Studio summary."""
    fmt = "VerilogStudio.batch.1"
    output = Path(output).resolve()
    latest = output / "summary.json"
    now = datetime.now()
    tag = now.strftime("%Y%m%d-%H%M%S-%f-") + uuid4().hex[:5]
    directory = output / ".verilog-studio" / "batch" / tag
    record = directory / "summary.json"
    report = {
        "format": fmt,
        "version": VERSION,
        "started": now.isoformat(timespec="seconds"),
        "session": tag,
        "report": str(record),
        "status": "running",
        "project": str(Path(location).resolve()),
        "mode": "check" if checking else "simulate",
        "runs": [],
        "crosschecks": [],
    }

    def publish(final=False):
        save_json(record, report)
        if final:
            if latest.exists() and json_data(latest).get("format") != fmt:
                raise ValueError(tr("输出目录下有同名 summary.json，未覆盖。请指定独立的输出目录。"))
            save_json(latest, report)
            line(f"{report['status']}  {latest}")

    try:
        if latest.exists() and json_data(latest).get("format") != fmt:
            raise ValueError(tr("输出目录已有其他 summary.json，请改用独立目录。"))
        directory.mkdir(parents=True, exist_ok=False)
        publish()
    except (ValueError, OSError) as exc:
        line(str(exc))
        return 2
    try:
        project = Project.open(Path(location))
        settings = project.options
        if timeout is not None:
            settings.timeout = timeout
        for define in defines:
            key = define.split("=", 1)[0]
            settings.defines = [d for d in settings.defines if d.split("=", 1)[0] != key] + [define]
        settings.plusargs += list(plusargs)
        from .substitutions import merge_data

        settings.resources = merge_data(settings.resources, resources)
        settings.vhdl = list(dict.fromkeys(settings.vhdl + list(vhdl)))
        settings.xsim_libraries = list(dict.fromkeys(settings.xsim_libraries + list(libraries)))
        settings.vhdl_2008 |= vhdl_2008
        settings.xsim_glbl |= glbl
        settings.xsim_relax |= xsim_relax
        if xsim_opt is not None or xsim_mt is not None:
            if (backend or settings.backend) not in ("XSim", "both"):
                raise ValueError(tr("--xsim-opt 和 --xsim-mt 只适用于 XSim。"))
            if xsim_opt is not None:
                settings.xsim_opt = xsim_opt
            if xsim_mt is not None:
                settings.xsim_mt = xsim_mt
        if xsim_relax and (backend or settings.backend) not in ("XSim", "both"):
            raise ValueError(tr("--xsim-relax 只对 XSim 生效，请指定 --backend XSim。"))
        settings.validate()
        for model in settings.vhdl:
            if not project.path(model).is_file():
                raise ValueError(tr("找不到指定的 VHDL 模型 {0}", model))
        if substitutions:
            from .substitutions import substitute

            project = substitute(project, substitutions)
            settings = project.options
            report["substitutions"] = project.substitutions
            for item in project.substitutions:
                line(tr("仿真替代    ") + item["original"] + "  →  " + item["model"])
                for note in item["notes"]:
                    line(tr("请核对    ") + note)
        if tops and all_tests:
            raise ValueError(tr("不能同时传入 --top 和 --all-tests。"))
        if tops:
            targets = list(dict.fromkeys(tops))
        elif all_tests:
            targets = Index(project).scan().benches()
        else:
            targets = [settings.top or Index(project).scan().default_top()]
        if not targets or not all(IDENTIFIER.fullmatch(name) for name in targets):
            raise ValueError(tr("没有识别到有效测试顶层。请用 --top 指定。"))
        backends = ["Icarus", "XSim"] if backend == "both" else [backend or settings.backend]
        if len(backends) > 1 and not checking:
            settings.wave = True
        tools = Tools.discover()
        for name in backends:
            if name not in ("Icarus", "XSim"):
                raise ValueError(tr("无效的仿真器"))
            tools.validate(name, settings)
        report.update(targets=targets, backends=backends, timeout=settings.timeout, warnings=project.warnings)
        failed = False
        uncertain = False
        for target in targets:
            runs = []
            for engine in backends:
                config = deepcopy(project)
                config.options.top = target
                config.options.backend = engine
                if auto_models:
                    from .binding import propose

                    if engine != "XSim":
                        raise ValueError(tr("自动模型绑定仅适用于 XSim。"))
                    models = propose(config, target, tools, progress=line)
                    model_report = directory / f"models-{len(report['runs']):04d}.json"
                    save_json(model_report, models.export())
                    report.setdefault("bindings", []).append(str(model_report))
                    config = models.apply(config)
                result = Run(
                    config, target, checking, tools=tools, on_stage=line, out=directory / "runs"
                ).start()
                runs.append(result)
                failed |= result.status in ("failed", "stopped", "timeout")
                uncertain |= result.status == "complete"
                summary = {
                    "top": target,
                    "engine": engine,
                    "status": result.status,
                    "stage": result.stage,
                    "seconds": result.elapsed,
                    "queue_wait": result.queue_wait,
                    "cpu_samples": result.cpu_samples,
                    "marker": result.marker[:600],
                    "issues": len(result.issues),
                    "occurrences": result.diagnostics.total,
                    "diagnostics": str(result.folder / "diagnostics.json"),
                    "log": str(result.log),
                    "wave": str(result.wave) if result.wave else None,
                    "failure_fs": result.failure_fs,
                    "wave_end_fs": result.wave_end_fs,
                    "snapshot": str(result.folder / "snapshot.json")
                    if (result.folder / "snapshot.json").is_file()
                    else None,
                }
                report["runs"].append(summary)
                line(f"{engine}  {target}  {result.status}  {result.elapsed:.3f}s")
                publish()
            if len(runs) == 2 and not checking:
                pair = crosscheck(*runs)
                pair.write()
                report["crosschecks"].append(
                    {
                        "top": target,
                        "state": pair.state,
                        "points": pair.points,
                        "differences": sum(d.differences for d in pair.rows),
                        "note": pair.note,
                        "report": str(pair.xsim.folder / "crosscheck.json"),
                    }
                )
                line(f"{target}  {pair.title}")
                failed |= pair.state in ("failed", "different")
                uncertain |= pair.state != "matched"
                publish()
        if failed:
            status, code = "failed", 1
        elif uncertain:
            status, code = "inconclusive", 3
        else:
            status, code = ("checked" if checking else "passed"), 0
    except KeyboardInterrupt:
        status, code = "stopped", 130
    except Exception as exc:
        status, code = "error", 2
        report["error"] = str(exc)
        line(str(exc))
    report.update(status=status, exit_code=code, finished=datetime.now().isoformat(timespec="seconds"))
    try:
        publish(final=True)
    except (ValueError, OSError) as exc:
        line(str(exc))
        return 2
    return code
