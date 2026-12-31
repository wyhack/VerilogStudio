"""Smoke-test the exact internal ZIP, including Windows UI, from a clean directory."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))



def digest(path):
    with open(path, "rb") as f:
        h = sha256()
        for part in iter(lambda: f.read(1024 * 1024), b""):
            h.update(part)
        return h.hexdigest()


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def files(folder):
    return {file.relative_to(folder).as_posix(): digest(file) for file in folder.rglob("*") if file.is_file()}


def unpack(root, package):
    saved = {}
    with zipfile.ZipFile(package) as z:
        for info in z.infolist():
            name = info.filename
            if (
                not name.startswith("VerilogStudio/")
                or ":" in name
                or "\\" in name
                or ".." in name.split("/")
            ):
                raise ValueError("Unsafe entry " + name)
            target = (root / name).resolve()
            if not target.is_relative_to(root) or target.exists() or info.is_dir():
                raise ValueError("Unexpected entry " + name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                payload = z.read(info)
                f.write(payload)
            saved[name] = sha256(payload).hexdigest()
    if files(root) != saved:
        raise ValueError("Extracted content differs from archive")
    return saved


def environment(out):
    # Keep Windows facilities, but omit simulator, Python, Qt, SDK and API overrides.
    keys = (
        "SystemRoot",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
        "CommonProgramFiles",
        "CommonProgramFiles(x86)",
        "ALLUSERSPROFILE",
        "USERPROFILE",
        "USERNAME",
        "USERDOMAIN",
        "HOMEDRIVE",
        "HOMEPATH",
        "SystemDrive",
        "LOCALAPPDATA",
        "APPDATA",
        "PUBLIC",
        "PROGRAMDATA",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
        "COMPUTERNAME",
        "LOGONSERVER",
        "SESSIONNAME",
    )
    env = {key: os.environ[key] for key in keys if key in os.environ}
    windows = Path(env["SystemRoot"])
    tmp = out / "tmp"
    tmp.mkdir()
    env.update(
        PATH=os.pathsep.join(map(str, (windows / "System32", windows))),
        VERILOG_STUDIO_HOME=str(out / "new-profile"),
        TEMP=str(tmp),
        TMP=str(tmp),
    )
    return env


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path, help="New directory for the validation")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist", help="Release or staged release directory")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--directory", action="store_true", help="Use the collected directory build (default)")
    mode.add_argument("--single-file", action="store_true", help="Use an independently tested one-file build")
    parser.add_argument("--local-only", action="store_true", help="Only local editor, project and simulator checks")
    args = parser.parse_args()
    if os.name != "nt" or not __debug__:
        raise RuntimeError("Run with Windows and unoptimized Python.")
    dist = args.dist.resolve(strict=True)
    if dist == ROOT or not dist.is_relative_to(ROOT):
        raise ValueError("Choose a release directory below the project root")
    sums = dict(
        line.split("  ", 1)[::-1] for line in (dist / "SHA256SUMS.txt").read_text("utf-8").splitlines()
    )
    directory = not args.single_file
    suffix = "-win64.zip" if directory else "-win64-single.zip"
    (filename,) = [key for key in sums if key.startswith("员工版/") and key.endswith(suffix)]
    package = (dist / filename).resolve()
    if not package.is_relative_to(dist / "员工版") or digest(package) != sums[filename]:
        raise ValueError("Package or checksum does not match the build")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    installed = out / "内部 工具"
    before = unpack(installed, package)
    cwd = installed / "VerilogStudio"
    exe = cwd / "VerilogStudio.exe"
    fingerprint = digest(exe)
    exe_rel = "VerilogStudio/VerilogStudio.exe" if directory else "VerilogStudio.exe"
    proof = read(cwd / "verification.json")
    assert fingerprint == sums[exe_rel] == digest(dist / exe_rel) == proof["exe_sha256"]
    for document in ("README.md", "README.en.md", "快速开始.md", "THIRD_PARTY.md", "LICENSE"):
        assert (cwd / document).stat().st_size > 100
    assert proof["layout"] == ("directory" if directory else "single")
    if directory:
        sys.path.insert(0, str(ROOT))
        from tools.runtime_manifest import identity

        expected = {"_internal/" + name: sha for name, sha in files(cwd / "_internal").items()}
        assert expected and expected == proof["runtime"] and identity(expected) == proof["runtime_sha256"]
        assert expected == {"_internal/" + name: sha for name, sha in files(dist / "VerilogStudio/_internal").items()}
    env = environment(out)
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE

    def run(*args):
        result = subprocess.run(
            [str(exe), *map(str, args)],
            cwd=cwd,
            env=env,
            startupinfo=startup,
            capture_output=True,
            timeout=600,
        )
        if result.returncode:
            raise RuntimeError((args, result.returncode, result.stderr[-1800:]))

    checks = dict(
        layout="directory" if directory else "single",
        runtime_sha256=proof["runtime_sha256"],
        exe_sha256=fingerprint,
        package_sha256=sums[filename],
        extracted_files=len(before),
        system_only_path=True,
        ok=False,
    )

    def record():
        (out / "check.json").write_text(
            json.dumps(checks, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )

    record()
    desktop = out / "desktop"
    if args.local_only:
        run("--self-test", desktop)
    else:
        from tests.mock_api import server
        with server() as (url, seen):
            run("--self-test", desktop, "--self-test-port", url.split(":")[-1])
    gui = read(desktop / "verify.json")
    assert gui["ok"] and gui["native"] and gui["frozen"] and gui["editor"] == "Monaco"
    assert gui["wave_reader"] == {"full": "native", "segment": "native", "samples": 65536, "matched": 4502}
    if args.local_only:
        assert gui["platform"] == "windows" and gui["local_only"]
        assert "Literal Unicode spaces and separators preserved byte for byte" in gui["checks"]
    else:
        assert gui["platform"] == "windows" and len(seen) >= 30
    embedded = Path(gui["iverilog"])
    install_base = cwd / "_internal" if directory else out / "tmp"
    assert embedded.is_relative_to(install_base) and embedded.parts[-3:] == ("iverilog", "bin", "iverilog.exe")
    checks.update(
        editor=gui["editor"],
        desktop_checks=len(gui["checks"]),
        wave_reader=gui["wave_reader"],
        local_only=bool(gui.get("local_only")),
        **({} if args.local_only else dict(local_requests=len(seen))),
        bundled_simulator=True,
    )
    record()
    print("Isolated Windows desktop passed", flush=True)

    def confirm_local(log, marker):
        raw = log.read_text("utf8")
        assert re.match(r"^(?:TEST_)?PASS(?:\s|$)", marker) and marker in raw.splitlines(), (marker, log)
        value = raw.lower().replace("/", "\\")
        assert ("_internal\\" if directory else "_mei") in value
        assert "iverilog\\bin\\iverilog.exe" in value
        assert "iverilog\\bin\\vvp.exe" in value

    run(r"examples\pulse_counter", "--batch", r"..\..\计数器 自检", "--all-tests", "--backend", "Icarus")
    counter = read(out / "计数器 自检/summary.json")
    assert counter["status"] == "passed" and len(counter["runs"]) == 2
    for item in counter["runs"]:
        assert item["status"] == "passed" and Path(item["wave"]).is_file()
        confirm_local(Path(item["log"]), item["marker"])
    checks.update(pulse=[r["top"] for r in counter["runs"]], suites={})
    record()
    for project, count in (("gray_variants", 2), ("stream_stage", 5)):
        folder = Path("examples") / project
        results = out / ("回归 " + project)
        run(folder, "--batch", results, "--suite", folder / "regression.json", "--lang", "en")
        index = read(results / "latest.json")
        assert all(Path(index[key]).is_file() for key in ("report", "html", "csv", "junit"))
        summary = Path(index["report"])
        plan = read(summary)
        assert plan["status"] == "passed" and plan["counts"] == {"passed": count}
        for case in plan["cases"]:
            for item in case["runs"]:
                assert item["status"] == "passed" and item["engine"] == "Icarus"
                confirm_local(summary.parent / item["log"], item["marker"])
        checks["suites"][project] = [row["case"] for row in plan["cases"]]
        record()
        print(project, count, "passed", flush=True)
    assert not any(out.rglob("vs_ivl_*")), "Unexpected helper left in a run folder"
    checks["helper_cleanup"] = True
    assert files(installed) == before
    checks.update(no_install_changes=True, ok=True)
    record()
    print(json.dumps(checks, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

