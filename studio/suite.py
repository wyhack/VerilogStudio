"""Versioned regression plans. Inputs are data only. All engines use the normal snapshot, CPU and stop rules."""

from __future__ import annotations

import json
import threading
import time
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import VERSION
from .crosscheck import crosscheck
from .i18n import tr
from .project import IDENTIFIER, Options, Project
from .runner import Tools
from .simulate import Run
from .storage import digest, json_data, save_json
from .substitutions import Inputs

SCHEMA = "VerilogStudio.suite.1"
RESULT_SCHEMA = "VerilogStudio.regression.1"
TITLES = {
    "planned": tr("未执行"),
    "running": tr("运行中"),
    "passed": tr("通过"),
    "failed": tr("失败"),
    "checked": tr("编译通过"),
    "inconclusive": tr("无完整结论"),
    "stopped": tr("已停止"),
    "error": tr("配置异常"),
    "skipped": tr("未运行"),
}
SUCCESS = {"passed", "checked"}
AGAIN = {"failed", "error", "inconclusive", "stopped", "skipped", "planned", "running"}
MAX_CASES = 256


@dataclass(frozen=True)
class Scenario:
    name: str
    top: str
    engine: str = "Icarus"
    defines: list[str] = field(default_factory=list)
    plusargs: list[str] = field(default_factory=list)
    seeds: list[int] = field(default_factory=list)
    timeout: int = 120
    wave: bool = True
    check: bool = False
    enabled: bool = True
    inputs: Inputs = field(default_factory=Inputs)

    def validate(self):
        if (
            not self.name.strip()
            or len(self.name) > 80
            or any(ord(c) < 32 for c in self.name)
            or any(c in self.name for c in "#/\\<>")
        ):
            raise ValueError(tr("用例名必须为 1～80 个可见字符，不能含 #、斜杠或尖括号。"))
        if not IDENTIFIER.fullmatch(self.top):
            raise ValueError(tr("无效的测试顶层 {0!r}", self.top))
        if self.engine not in ("Icarus", "XSim", "both"):
            raise ValueError(tr("无效的仿真引擎 {0!r}", self.engine))
        if not isinstance(self.inputs, Inputs):
            raise ValueError(tr("专项仿真输入格式有误。"))
        self.inputs.validate(self.engine)
        if type(self.timeout) != int or not 1 <= self.timeout <= 86400:
            raise ValueError(tr("仿真超时应为 1～86400 的整数。"))
        if any(type(x) != bool for x in [self.check, self.enabled, self.wave]):
            raise ValueError(tr("检查、波形和启用标志应为布尔值。"))
        if not isinstance(self.seeds, list) or not all(
            type(x) == int and 0 <= x <= 2**31 - 1 for x in self.seeds
        ):
            raise ValueError(tr("随机种子使用 0～2147483647 之间的整数。"))
        if len(self.seeds) != len(set(self.seeds)):
            raise ValueError(tr("同一用例内的随机种子不能重复。"))
        for tokens in (self.plusargs, self.defines):
            if type(tokens) != list or not all(isinstance(t, str) and len(t) <= 2048 for t in tokens):
                raise ValueError(tr("宏和运行参数须为字符串列表，每项最多 2048 个字符。"))
            if len(set(x.split("=", 1)[0] for x in tokens)) != len(tokens):
                raise ValueError(tr("同一用例内的宏或运行参数不能重名。"))
        if self.seeds and any(t.split("=")[0] == "+SEED" for t in self.plusargs):
            raise ValueError(tr("填写种子后不能再填写 +SEED。"))
        if self.check and (self.seeds or self.plusargs):
            raise ValueError(tr("只编译时不会运行测试，不能同时指定种子或运行参数。"))
        if not self.check and self.engine == "both" and not self.wave:
            raise ValueError(tr("交叉验证需要打开波形。"))
        Options(top=self.top, timeout=self.timeout, defines=self.defines, plusargs=self.plusargs).validate()

    def jobs(self):
        if self.enabled:
            for seed in self.seeds or [None]:
                yield Case(self, seed)


def _overrides(base, items):
    update = {x.split("=", 1)[0] for x in items}
    return [x for x in base if x.split("=", 1)[0] not in update] + list(items)


@dataclass(frozen=True)
class Case:
    mode: Scenario
    seed: int | None

    @property
    def name(self):
        return self.mode.name + ("" if self.seed is None else f"#{self.seed}")

    @property
    def engines(self):
        return ["Icarus", "XSim"] if self.mode.engine == "both" else [self.mode.engine]

    def configure(self, project, engine, *, materialize=True):
        p = deepcopy(project)
        mode = self.mode
        s = p.options
        s.top, s.backend, s.timeout, s.wave = mode.top, engine, mode.timeout, mode.wave
        s.defines = _overrides(s.defines, mode.defines)
        extra = mode.plusargs + ([f"+SEED={self.seed}"] if self.seed is not None else [])
        s.plusargs = [] if mode.check else _overrides(s.plusargs, extra)
        s.validate()
        s.validate_backend(engine)
        return mode.inputs.apply(p, engine) if materialize and mode.inputs.custom else p


@dataclass
class Suite:
    name: str
    cases: list[Scenario]
    fail_fast: bool = False

    def expand(self):
        if (
            not isinstance(self.name, str)
            or not self.name.strip()
            or len(self.name) > 100
            or any(ord(c) < 32 for c in self.name)
        ):
            raise ValueError(tr("方案名称应为 1～100 个可见字符。"))
        if type(self.fail_fast) != bool:
            raise ValueError(tr("遇错停止必须是布尔值。"))
        if not 1 <= len(self.cases) <= MAX_CASES:
            raise ValueError(tr("方案需要 1～{0} 条用例。", MAX_CASES))
        names = set()
        jobs = []
        for row in self.cases:
            if not isinstance(row, Scenario) or not all(
                isinstance(x, str) for x in [row.name, row.top, row.engine]
            ):
                raise ValueError(tr("用例名、顶层和仿真器必须是字符串。"))
            row.validate()
            if row.name.strip().casefold() in names:
                raise ValueError(tr("用例名重复 {0}。请使用不同的名称。", row.name))
            names.add(row.name.strip().casefold())
            jobs.extend(row.jobs())
            if len(jobs) > MAX_CASES:
                raise ValueError(tr("种子展开后单次最多 {0} 项。", MAX_CASES))
        if not jobs:
            raise ValueError(tr("请启用至少一个测试。"))
        return jobs

    def data(self):
        data = {"format": SCHEMA, **asdict(self)}
        for entry, case in zip(data["cases"], self.cases):
            if not case.inputs.custom:
                entry.pop("inputs")
        return data

    @property
    def identity(self):
        return digest(json.dumps(self.data(), sort_keys=True).encode())

    def save(self, path, *, expected_hash=None):
        self.expand()
        path = Path(path)
        if path.suffix.lower() != ".json" or (path.exists() and json_data(path).get("format") != SCHEMA):
            raise ValueError(tr("请选择新的 .json 文件或已有的本工具回归方案。"))
        return save_json(path, self.data(), expected_hash=expected_hash)

    @classmethod
    def read(cls, path):
        path = Path(path)
        if path.stat().st_size > 2_097_152:
            raise ValueError(tr("回归方案文件超过 2 MiB。"))
        return cls.parse(json.loads(path.read_text(encoding="utf-8-sig")))

    @classmethod
    def parse(cls, data):
        if (
            not isinstance(data, dict)
            or data.get("format") != SCHEMA
            or set(data) - {"format", "name", "cases", "fail_fast"}
        ):
            raise ValueError(tr("回归方案格式或版本不正确。"))
        try:
            if not isinstance(data["cases"], list):
                raise ValueError(tr("cases 应为用例列表。"))
            cases = []
            for row in data["cases"]:
                if not isinstance(row, dict):
                    raise ValueError(tr("用例须为配置对象。"))
                props = dict(row)
                args = Inputs(**props.pop("inputs", {}))
                cases.append(Scenario(**props, inputs=args))
            value = cls(data["name"], cases, data.get("fail_fast", False))
            value.expand()
            return value
        except (TypeError, KeyError) as exc:
            raise ValueError(tr("用例字段无法识别。{0}", exc)) from exc


def default_suite(project, tops):
    o = project.options
    cases = [
        Scenario(top, top, o.backend, timeout=o.timeout, wave=o.wave) for top in dict.fromkeys(tops) if top
    ]
    return Suite(project.title + tr(" 回归"), cases)


def validate_report(value, location=None):
    """Validate legacy and current run rows before connecting them to Qt callbacks."""
    import math

    def valid(ok):
        if not ok:
            raise ValueError(tr("回归记录缺少有效字段或包含无效路径，未加载。"))

    def fields(row, names):
        valid(isinstance(row, dict) and all(isinstance(row.get(name), str) for name in names))

    def elapsed(row, key):
        number = row.get(key, 0)
        valid(type(number) in (float, int) and 0 <= number <= 1e12 and math.isfinite(number))

    fields(value, ("name", "location", "identity", "session", "started", "status"))
    valid(value.get("format") == RESULT_SCHEMA and value["status"] in TITLES)
    if location and value["location"] != str(location):
        raise ValueError(tr("回归报告不属于当前工程。"))
    valid(isinstance(value.get("cases"), list) and 0 < len(value["cases"]) <= MAX_CASES)
    elapsed(value, "seconds")
    elapsed(value, "queue_wait")
    counts = value.get("counts", {})
    valid(
        isinstance(counts, dict)
        and all(k in TITLES and type(v) is int and 0 <= v <= MAX_CASES for k, v in counts.items())
    )
    seen = set()
    for row in value["cases"]:
        fields(row, ("case", "top", "engine", "note", "status"))
        valid(
            row["status"] in TITLES
            and row["engine"] in ("XSim", "Icarus", "both")
            and row["case"] not in seen
        )
        seen.add(row["case"])
        valid(isinstance(row.get("previous", ""), str))
        valid("seconds" in row)
        elapsed(row, "seconds")
        elapsed(row, "queue_wait")
        for key in ("defines", "plusargs"):
            valid(isinstance(row.get(key), list) and all(isinstance(s, str) for s in row[key]))
        valid(isinstance(row.get("runs"), list) and len(row["runs"]) <= 2)
        comparison = row.get("comparison", {})
        valid(isinstance(comparison, dict) and isinstance(comparison.get("note", ""), str))
        for run in row["runs"]:
            fields(run, ("engine", "folder", "stage", "marker", "status"))
            valid(run["engine"] in ("Icarus", "XSim") and isinstance(run.get("source_id", ""), str))
            path = Path(run["folder"].replace("\\", "/"))
            valid(
                not path.anchor
                and len(path.parts) == 2
                and path.parts[0] == "runs"
                and path.name not in (".", "..")
                and not set(path.name).intersection(':"<>?*|\x00')
                and not path.is_reserved()
            )
    return value


def read_report(path, location=None):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 12 * 1024 * 1024:
        raise ValueError(tr("回归报告不存在或超过 12 MiB。请选择 summary.json。"))
    return validate_report(json_data(path), location)


def retry_names(plan, previous, location):
    if (
        previous.get("format") != RESULT_SCHEMA
        or previous.get("identity") != plan.identity
        or Path(previous.get("location", "")).resolve() != Path(location).resolve()
    ):
        raise ValueError(tr("报告与当前工程或方案不一致，请使用原方案，或重新运行全部。"))
    names = {c.name for c in plan.expand()}
    records = previous.get("cases")
    if not isinstance(records, list) or any(
        not isinstance(r, dict)
        or not isinstance(r.get("case"), str)
        or r["case"] not in names
        or r.get("status") not in TITLES
        for r in records
    ):
        raise ValueError(tr("报告中的用例不完整。"))
    selected = [r["case"] for r in records if r["status"] in AGAIN]
    if not selected:
        raise ValueError(tr("本次没有失败或未完成的用例。"))
    return selected


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _summary(r, root):
    manifest = r.folder / "snapshot.json"
    inputs = json_data(manifest)
    sources = {
        source: inputs.get("sha256_utf8_lf", {}).get(key, "")
        for key, source in inputs.get("sources", {}).items()
    }
    source_id = (
        digest(
            json.dumps(
                {
                    "source": sources,
                    "data": inputs.get("data_files", {}),
                    "options": inputs.get("options", {}),
                    "order": [inputs.get("sources", {}).get(k, "") for k in inputs.get("compiled", [])],
                    "types": inputs.get("xsim_types", {}),
                    "substitutions": inputs.get("substitutions", []),
                },
                sort_keys=True,
            ).encode()
        )
        if sources
        else ""
    )
    return {
        "engine": r.backend,
        "status": r.status,
        "stage": r.stage,
        "seconds": r.elapsed,
        "queue_wait": r.queue_wait,
        "cpu_samples": r.cpu_samples,
        "marker": r.marker[:600],
        "issues": len(r.issues),
        "occurrences": r.diagnostics.total,
        "failure_fs": r.failure_fs,
        "folder": r.folder.relative_to(root).as_posix(),
        "log": r.log.relative_to(root).as_posix(),
        "wave": r.wave.relative_to(root).as_posix() if r.wave else "",
        "snapshot": manifest.relative_to(root).as_posix() if manifest.is_file() else "",
        "source_id": source_id,
    }


def _outcome(row, check):
    runs = row["runs"]
    for result in runs:
        if result["status"] in ("failed", "stopped", "timeout"):
            return (
                "stopped" if result["status"] == "stopped" else "failed",
                result["marker"] or result["status"],
            )
    if check:
        return "checked", tr("仅编译和展开，未运行激励。")
    if "comparison" in row:
        pair = row["comparison"]
        if pair["state"] != "matched":
            return ("failed" if pair["state"] in ("failed", "different") else "inconclusive", pair["summary"])
    if any(r["status"] != "passed" for r in runs):
        return "inconclusive", tr("没有完整的自检通过标记。")
    return "passed", row.get("comparison", {}).get("summary", runs[-1]["marker"])


def _prior(report):
    return {r["case"]: r for r in (report or {}).get("cases", [])}


def run_suite(
    project, plan, output, *, selected=None, baseline=None, cancel=None, event=lambda *_: None, tools=None
):
    """Run active cases in declaration order. Report paths remain valid after moving a session."""
    from .suite_report import write_reports

    cancel = cancel or threading.Event()
    jobs = plan.expand()
    if selected is not None:
        requested = set(selected)
        valid = {j.name for j in jobs}
        if not requested or requested - valid:
            raise ValueError(tr("所选回归用例为空或已改变，请重新选择。"))
        jobs = [j for j in jobs if j.name in requested]
    if baseline:
        validate_report(baseline, project.location)
    if baseline and (
        baseline.get("identity") != plan.identity
        or baseline.get("format") != RESULT_SCHEMA
        or baseline.get("location") != str(project.location)
    ):
        raise ValueError(tr("所选基准报告与方案或工程不匹配。"))
    tools = tools or Tools.discover()
    for j in jobs:
        for engine in j.engines:
            config = j.configure(project, engine, materialize=False)
            tools.validate(engine, config.options)
    if project.list_changed():
        raise ValueError(tr("编译清单已改变，请刷新工程。"))
    tag = datetime.now().strftime("%Y%m%d-%H%M%S-%f-") + uuid4().hex[:6]
    root = Path(output).resolve() / tag
    root.mkdir(parents=True, exist_ok=False)
    plan.save(root / "suite.json")
    prior = _prior(baseline)
    rows = []
    for job in jobs:
        cfg = job.configure(project, job.engines[0], materialize=False).options
        previous = prior.get(job.name, {})
        rows.append(
            {
                "case": job.name,
                "top": job.mode.top,
                "engine": job.mode.engine,
                "seed": job.seed,
                "defines": cfg.defines,
                "inputs": asdict(job.mode.inputs),
                "plusargs": cfg.plusargs,
                "timeout": job.mode.timeout,
                "check": job.mode.check,
                "wave": job.mode.wave,
                "status": "planned",
                "previous": previous.get("status", ""),
                "runs": [],
                "seconds": 0,
                "queue_wait": 0,
                "note": "",
            }
        )
    report = {
        "format": RESULT_SCHEMA,
        "version": VERSION,
        "name": plan.name,
        "identity": plan.identity,
        "started": _now(),
        "session": tag,
        "location": str(project.location),
        "baseline": (baseline or {}).get("session", ""),
        "status": "running",
        "cases": rows,
        "fail_fast": plan.fail_fast,
    }
    started = time.monotonic()

    def publish():
        report["seconds"] = round(time.monotonic() - started, 3)
        save_json(root / "summary.json", report)

    publish()
    event("begin", (str(root), deepcopy(report)))
    interrupted = False
    for k, job in enumerate(jobs):
        if cancel.is_set():
            break
        row = rows[k]
        row["status"] = "running"
        event("row", (k, deepcopy(row)))
        publish()
        runs = []
        try:
            for engine in job.engines:
                if cancel.is_set():
                    raise InterruptedError
                p = job.configure(project, engine)

                def stage(title):
                    event("status", f"{k + 1}/{len(jobs)}    {job.name}    ·    {engine}    ·    {title}")

                stage(tr("准备"))
                if job.mode.inputs.auto_models:
                    p, binding = job.mode.inputs.bind(p, tools, cancel.is_set, stage)
                    row["binding_plan"] = f"bindings-{k:03d}.json"
                    save_json(root / row["binding_plan"], binding.export())
                r = Run(
                    p, job.mode.top, job.mode.check, tools, cancel, on_stage=stage, out=root / "runs"
                ).start()
                runs.append(r)
                row["runs"].append(_summary(r, root))
                if r.status == "stopped":
                    raise InterruptedError
            if len(runs) == 2 and not job.mode.check:
                pair = crosscheck(*runs, cancel=cancel.is_set)
                pair.write()
                row["comparison"] = {
                    "state": pair.state,
                    "points": pair.points,
                    "summary": pair.title,
                    "note": pair.note,
                    "path": (runs[1].folder / "crosscheck.json").relative_to(root).as_posix(),
                }
            row["status"], row["note"] = _outcome(row, job.mode.check)
        except (InterruptedError, KeyboardInterrupt):
            interrupted = True
            cancel.set()
            row.update(status="stopped", note=tr("用户已停止。"))
        except (ValueError, OSError, RuntimeError) as exc:
            row.update(status="error", note=str(exc))
        row["seconds"] = round(sum(r.elapsed for r in runs), 3)
        row["queue_wait"] = round(sum(r.queue_wait for r in runs), 3)
        previous = prior.get(job.name, {})
        if previous and previous.get("runs") and row["runs"]:
            a = [r["source_id"] for r in row["runs"]]
            b = [r.get("source_id") for r in previous["runs"]]
            row["same_inputs"] = bool(all(a) and a == b)
        event("row", (k, deepcopy(row)))
        publish()
        if cancel.is_set() or plan.fail_fast and row["status"] not in SUCCESS:
            break

    for k, row in enumerate(rows):
        if row["status"] == "planned":
            row.update(
                status="skipped",
                note=tr("用户已停止。") if cancel.is_set() else tr("前项未通过，按方案停止。"),
            )
            event("row", (k, deepcopy(row)))
    states = {row["status"] for row in rows}
    if interrupted or cancel.is_set():
        status, code = "stopped", 130
    elif "error" in states:
        status, code = "error", 2
    elif "failed" in states:
        status, code = "failed", 1
    elif states - SUCCESS:
        status, code = "inconclusive", 3
    else:
        status, code = ("checked" if states == {"checked"} else "passed"), 0
    report.update(
        status=status,
        exit_code=code,
        finished=_now(),
        queue_wait=round(sum(row["queue_wait"] for row in rows), 3),
        counts={s: sum(1 for row in rows if row["status"] == s) for s in sorted(states)},
    )
    publish()
    write_reports(root, report)
    return root, report


def command(location, plan_path, output, only=(), retry=None, baseline=None):
    from .batch import line

    try:
        p = Project.open(Path(location))
        plan = Suite.read(plan_path)
        old = read_report(Path(retry or baseline), p.location) if retry or baseline else None
        if (retry or baseline) and not old:
            raise ValueError(tr("无法读取基准报告。"))
        names = retry_names(plan, old, p.location) if retry else only or None
        output = Path(output).resolve()
        index = output / "latest.json"
        if index.exists() and json_data(index).get("format") != RESULT_SCHEMA:
            raise ValueError(tr("输出目录包含其他 latest.json，请选择单独目录。"))

        def progress(key, value):
            if key == "row" and value[1]["status"] != "running":
                line(f"{value[1]['case']}    {value[1]['status']}")
            if key == "status" and tr("排队") in value:
                line(value)

        folder, data = run_suite(p, plan, output, selected=names, baseline=old, event=progress)
        save_json(
            index,
            {
                "format": RESULT_SCHEMA,
                "status": data["status"],
                "exit_code": data["exit_code"],
                "report": str(folder / "summary.json"),
                "junit": str(folder / "junit.xml"),
                "html": str(folder / "report.html"),
                "csv": str(folder / "results.csv"),
            },
        )
        line(str(index))
        return data["exit_code"]
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        line(str(exc))
        return 2
