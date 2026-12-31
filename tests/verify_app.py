"""Exercise GUI + local HTTP fixtures in a separate application process."""

import argparse
import hashlib
from pathlib import Path
import os
import subprocess
import sys
import json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--xsim", action="store_true")
    parser.add_argument("--offscreen", action="store_true")
    parser.add_argument("--local-only", action="store_true", help="Only local editor, project and simulator checks")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    folder = args.folder.resolve()
    folder.mkdir(exist_ok=True, parents=True)
    if (folder / "private-profile").exists() or (folder / "verify.json").exists():
        raise ValueError("请选择新的验证目录，以免旧配置影响本次验证。")
    runtime = ""
    if args.exe:
        sys.path.insert(0, str(root))
        from tools.runtime_manifest import runtime_id

        runtime = runtime_id(args.exe)
    digest = hashlib.sha256(args.exe.read_bytes()).hexdigest() if args.exe else ""
    exe = [str(args.exe.resolve())] if args.exe else [sys.executable, str(root / "run_studio.py")]
    if args.offscreen:
        exe.append("--offscreen")
    if args.xsim:
        exe.append("--self-test-xsim")
    startup = None
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
    if args.local_only:
        exe.extend(["--self-test", str(folder)])
        result = subprocess.run(exe, cwd=root, startupinfo=startup, timeout=21600 if args.xsim else 360)
    else:
        from tests.mock_api import server
        with server() as (url, seen):
            exe += ["--self-test", str(folder), "--self-test-port", url.split(":")[-1]]
            result = subprocess.run(exe, cwd=root, startupinfo=startup, timeout=21600 if args.xsim else 360)
    if result.returncode:
        if (folder / "failure.txt").exists():
            print((folder / "failure.txt").read_text(encoding="utf-8"))
        raise SystemExit(result.returncode)
    report = json.loads((folder / "verify.json").read_text(encoding="utf-8"))
    if args.local_only:
        assert report["ok"] and report["local_only"]
        if not args.offscreen:
            assert "Literal Unicode spaces and separators preserved byte for byte" in report["checks"]
    else:
        assert report["ok"] and len(report["protocols"]) == 7
    assert report["frozen"] == bool(args.exe)
    assert report["platform"] == ("offscreen" if args.offscreen else "windows")
    if not args.local_only:
        assert len(seen) >= 30 and seen[-1][2]["reasoning_effort"] == "high"
        assert "module pulse_counter" in seen[-1][2]["messages"][1]["content"]
        assert any(path.endswith("/messages") for path, _, _ in seen)
        assert any(path.endswith("/responses") for path, _, _ in seen)
        assert seen[-3][2]["messages"] == [{"role": "user", "content": "请只回复 OK"}]
        assert seen[-3][2]["reasoning_effort"] == "high"
        assert "当前文件" not in seen[-1][2]["messages"][1]["content"]
        assert "当前文件" in seen[-2][2]["messages"][1]["content"]
    if args.xsim:
        assert report["mixed"]["data_out_11ns"] == "1XZ1"
        assert (
            len(report["comparisons"]) == 2 and sum(row["differences"] for row in report["comparisons"]) == 0
        )
    if args.exe:
        assert digest == hashlib.sha256(args.exe.read_bytes()).hexdigest()
        report["exe_sha256"] = digest
        assert runtime == runtime_id(args.exe)
        report["runtime_sha256"] = runtime
        assert report.get("native")
        if not args.offscreen:
            assert report["editor"] == "Monaco"
    if not args.local_only:
        report["mock_requests"] = len(seen)
    (folder / "verify.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.local_only:
        print("Local desktop", len(report["checks"]), report["platform"])
    else:
        print(
            f"Platform {report['platform']}, frozen {report['frozen']}, checks {len(report['checks'])}, mock HTTP requests {len(seen)}"
        )
    for row in report.get("comparisons", []):
        print(row["top"], row["duration"], row["points"], "points,", row["differences"], "differences")
    print("Verified", folder / "verify.json")


if __name__ == "__main__":
    main()
