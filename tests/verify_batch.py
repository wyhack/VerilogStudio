"""Run actual CLI entry points, including the Windows GUI-subsystem EXE exit codes."""

import argparse
from pathlib import Path
import json
import os
import subprocess
import sys

from studio import ROOT, VERSION
from studio.storage import digest, save_json, json_data
from studio.vcd import load_vcd
from studio.handshake import Handshake, suggest
from .netlist_case import fixture, data_fixture, MAPPING


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--exe", type=Path)
    ap.add_argument("--xsim", action="store_true")
    ap.add_argument("--xsim-timeout", type=int, default=120, help="Allow extra time for busy validation hosts")
    args = ap.parse_args()
    if not 1 <= args.xsim_timeout <= 86400:
        ap.error("--xsim-timeout must be between 1 and 86400 seconds")
    engine_timeout = str(args.xsim_timeout) if args.xsim else "120"
    output = args.folder.resolve()
    output.mkdir(exist_ok=False, parents=True)
    env = dict(os.environ, VERILOG_STUDIO_HOME=str(output / "isolated-profile"), PYTHONUTF8="1")
    exe = [str(args.exe.resolve())] if args.exe else [sys.executable, str(ROOT / "run_studio.py")]
    example = ROOT / "examples/pulse_counter"
    examples = example.parent
    demo = lambda: {
        str(p.relative_to(examples)): digest(p.read_bytes()) for p in examples.rglob("*") if p.is_file()
    }
    before = demo()
    design = output / "中文 工程"
    design.mkdir()
    case = design / "命令行 自检.sv"
    case.write_text(
        """`timescale 1ns / 1ps
module tb_cli;
    // 验证进程退出码、时间定位和仿真参数
    initial begin
        #18;
        if ($test$plusargs("WRONG")) begin
            $display("TEST_FAIL t=%0d ns", $time);
        end else if ($test$plusargs("CHECK_OK")) begin
            $display("TEST_PASS");
        end
        $finish;
    end
endmodule
""",
        encoding="utf-8",
    )
    case_bytes = case.read_bytes()
    startup = None
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
    report = {"version": VERSION, "frozen": bool(args.exe), "xsim": args.xsim, "cases": [], "ok": False}
    if args.xsim:
        report["xsim_timeout"] = args.xsim_timeout
    if args.exe:
        from tools.runtime_manifest import runtime_id

        report["exe_sha256"] = digest(args.exe.read_bytes())
        report["runtime_sha256"] = runtime_id(args.exe)
    path = output / "batch-results.json"

    def run(name, location, opts, status, code):
        out = output / name
        cmd = exe + [str(location), "--batch", str(out), *opts]
        proc = subprocess.run(
            cmd,
            cwd=ROOT,
            env=env,
            startupinfo=startup,
            timeout=14400 if args.xsim else 160,
            capture_output=True,
        )
        summary = out / "summary.json"
        d = json_data(summary)
        assert proc.returncode == code, (cmd, proc.returncode, proc.stderr, d)
        assert d["status"] == status and d["exit_code"] == code, (cmd, d)
        assert d == json_data(Path(d["report"])) and d["version"] == VERSION
        for r in d["runs"]:
            assert Path(r["log"]).is_file()
            if name == "全局模块冲突":
                assert r["stage"] == "prepare" and r["snapshot"] is None
            else:
                assert Path(r["snapshot"]).is_file()
        item = {
            "case": name,
            "args": opts,
            "status": status,
            "exit_code": proc.returncode,
            "summary": str(summary),
            "runs": len(d["runs"]),
        }
        report["cases"].append(item)
        save_json(path, report)
        print(name, proc.returncode, status, flush=True)
        return d

    first = run(
        "regression",
        example,
        ["--all-tests", "--backend", "both" if args.xsim else "Icarus", "--timeout", engine_timeout],
        "passed",
        0,
    )
    assert len(first["runs"]) == (4 if args.xsim else 2)
    if args.xsim:
        assert len(first["crosschecks"]) == 2
        assert all(x["state"] == "matched" and not x["differences"] for x in first["crosschecks"])
    run("仅检查", design, ["--check", "--top", "tb_cli"], "checked", 0)
    run("自检 通过", design, ["--plusarg", "+CHECK_OK"], "passed", 0)
    bad = run("预期失败", design, ["--plusarg", "+WRONG"], "failed", 1)
    assert bad["runs"][0]["failure_fs"] == 18_000_000
    run("配置错误", design, ["--timeout", "0"], "error", 2)
    run("无自检结论", design, ["--top", "tb_cli"], "inconclusive", 3)
    for name, expected in [("静态体检", 0), ("旧清单体检", 3)]:
        directory = output / name
        flags = ["--audit", str(directory), "--top", "tb_cli"]
        if expected == 3:
            plan = output / "tb_cli_vlog.prj"
            plan.write_text('sv xil_defaultlib "obsolete/tb_cli.sv"\n', encoding="utf-8")
            flags += ["--xsim-prj", str(plan)]
        result = subprocess.run(
            exe + [str(design), *flags],
            cwd=ROOT,
            env=env,
            startupinfo=startup,
            timeout=100,
            capture_output=True,
        )
        assert result.returncode == expected, (result.returncode, result.stderr)
        audit = json_data(directory / "audit.json")
        assert (
            audit["version"] == VERSION
            and audit["exit_code"] == expected
            and audit["dependencies"] == {"rtl": 1}
        )
        assert audit["xsim"]["missing_paths"] == (expected == 3)
        assert all((directory / s).is_file() for s in ["audit.html", "xsim-paths.csv", "dependencies.csv"])
        report["cases"].append(
            dict(
                case=name,
                status=audit["status"],
                exit_code=result.returncode,
                summary=str(directory / "audit.json"),
                runs=0,
            )
        )
        print(name, result.returncode, audit["status"], flush=True)
        save_json(path, report)
    mixed = examples / "mixed_gate"
    missing = run("模型路径错误", mixed, ["--backend", "XSim", "--vhdl", "models/not_found.vhd"], "error", 2)
    assert "not_found.vhd" in missing["error"]
    invalid = run("混合工程引擎冲突", mixed, ["--backend", "both"], "error", 2)
    assert "XSim" in invalid["error"]
    if args.xsim:
        check = run(
            "mixed", mixed, ["--backend", "XSim", "--glbl", "--xsim-lib", "xil_defaultlib", "--timeout", engine_timeout], "passed", 0
        )
        r = check["runs"][0]
        assert "TEST_PASS 4 checks" in r["marker"] and "xvhdl" in Path(r["log"]).read_text(encoding="utf-8")
        trace = load_vcd(Path(r["wave"]))
        assert trace.end * trace.ticks_fs == 20_000_000 and r["wave_end_fs"] == 20_000_000, r
        report["mixed_end_fs"] = r["wave_end_fs"]
        out = next(s for s in trace.signals if s.path == "tb_gated_word.data_out")
        values = [out.value(trace.parse_time(f"{t} ns"), 2) for t in (1, 6, 11, 16)]
        assert values == ["0000", "1001", "1XZ1", "0000"], values
        report["mixed_output"] = values
        incomplete = output / "no-model"
        incomplete.mkdir()
        (incomplete / "tb_gated_word.sv").write_bytes((mixed / "sim/tb_gated_word.sv").read_bytes())
        err = run(
            "缺少绑定",
            incomplete,
            ["--backend", "XSim", "--timeout", engine_timeout, "--top", "tb_gated_word"],
            "failed",
            1,
        )
        assert err["runs"][0]["stage"] == "elaborate", err
    channel = examples / "stream_stage"
    stream_result = run(
        "流接口", channel, ["--backend", "both" if args.xsim else "Icarus", "--timeout", engine_timeout], "passed", 0
    )
    report["stream"] = []
    for item in stream_result["runs"]:
        t = load_vcd(Path(item["wave"]))
        scan = Handshake(t, **suggest(t.defaults())).check()
        assert scan.edges == 10 and not scan.uncertain and not scan.violations and scan.held == 3
        assert [int(b.data, 2) for b in scan.samples["transfer"]] == [49, 130, 231]
        assert [b.tick * t.ticks_fs for b in scan.samples["transfer"]] == [55_000_000, 65_000_000, 85_000_000]
        report["stream"].append(dict(engine=item["engine"], counts=scan.counts))
    if args.xsim:
        cross = stream_result["crosschecks"][0]
        assert cross["state"] == "matched" and not cross["differences"] and cross["points"] > 0
        report["stream_crosscheck"] = cross
    for flag, expected in (("+BREAK_HOLD", 2), ("+BREAK_VALID", 1)):
        problem = run("流接口-" + flag[1:], channel, ["--backend", "Icarus", "--plusarg", flag], "failed", 1)
        item = problem["runs"][0]
        t = load_vcd(Path(item["wave"]))
        scan = Handshake(t, **suggest(t.defaults())).check()
        assert (
            scan.violations == expected
            and scan.first_error.tick * t.ticks_fs == item["failure_fs"] == 45_000_000
        )
    mem = data_fixture(output / "数据文件工程")
    mem_run = run("文件名映射", mem, ["--backend", "Icarus", "--data", MAPPING], "passed", 0)["runs"][0]
    assert "TEST_PASS 2 bytes" in mem_run["marker"]
    assert not (mem / "sample.hex").exists()
    assert Path(mem_run["log"]).with_name("sample.hex").read_bytes() == b"2a\nc7\n"
    assert json_data(Path(mem_run["snapshot"]))["data_sources"] == {"sample.hex": "ip/存储 模型/source.hex"}
    run(
        "拒绝越界映射",
        mem,
        ["--backend", "Icarus", "--data", "ip/存储 模型/source.hex => ../outside.hex"],
        "error",
        2,
    )
    if args.xsim:
        gates = fixture(output / "网表检查")
        originals = {p: p.read_bytes() for p in gates.iterdir()}
        params = ["--backend", "XSim", "--glbl", "--top", "tb_gate_pair", "--timeout", engine_timeout]
        gates_run = run("全局模块", gates, params, "passed", 0)["runs"][0]
        body = Path(gates_run["log"]).read_text(encoding="utf-8")
        manifest = json_data(Path(gates_run["snapshot"]))
        assert "TEST_PASS 2 checks" in gates_run["marker"] and "overwriting previous definition" not in body
        assert len(manifest["xsim_define_glbl_only"]) == 1 and manifest["xsim_embedded_glbl"]
        assert "-d GLBL" in body and "xil_defaultlib.glbl" in body
        assert originals == {p: p.read_bytes() for p in gates.iterdir()}
        report["netlists"] = {
            "global_source": "embedded",
            "guarded_duplicates": 1,
            "marker": gates_run["marker"],
        }
        conflict = fixture(output / "无保护网表", guarded=False)
        problem = run("全局模块冲突", conflict, params, "failed", 1)["runs"][0]
        assert problem["stage"] == "prepare"
        assert "多份 glbl" in Path(problem["log"]).read_text(encoding="utf-8")
    if args.exe:
        assert report["exe_sha256"] == digest(args.exe.read_bytes())
        assert report["runtime_sha256"] == runtime_id(args.exe)
    assert before == demo()
    assert list(design.iterdir()) == [case] and case.read_bytes() == case_bytes
    report.update(no_source_changes=True, ok=True)
    save_json(path, report)
    print(json.dumps({"passed_checks": len(report["cases"]), "report": str(path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
