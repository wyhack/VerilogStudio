"""Build offline release archives from an explicit allowlist and tested binary."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from studio import VERSION
from studio.examples import DEMO_INPUTS
from studio.storage import atomic_write, file_digest
from tools.audit_native import audit

NOTICES = ("Icarus", "nanobind", "pyinstaller", "PyQt5_sip", "PyQt5-Qt5", "pyslang", "Python")
EXTRAS = ("first-failure", "diagnostic", "regression", "audit", "xsim-settings", "workspace", "handshake-ok")


def read_file(rel):
    source = ROOT / rel
    if not source.resolve().is_relative_to(ROOT) or source.is_symlink():
        raise ValueError(f"Unexpected source {rel}")
    return source.read_bytes()


def pack(target, base, items):
    tmp = target.with_suffix(".zip.partial")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for name, payload in sorted(items.items()):
            if Path(name).is_absolute() or ".." in Path(name).parts:
                raise ValueError(f"Unexpected archive entry {name}")
            archive.writestr(base + "/" + name, payload)
    with zipfile.ZipFile(tmp) as z:
        assert not z.testzip()
        assert len(z.namelist()) == len(items)
        for name, body in items.items():
            assert hashlib.sha256(z.read(base + "/" + name)).digest() == hashlib.sha256(body).digest()
    tmp.replace(target)
    print(target.name, len(items), target.stat().st_size)


def resize_proof(folder, loop, standalone, build, sha):
    """Include optional matched Windows resize evidence for this exact build."""
    if not any((folder, loop, standalone)):
        return {}
    if not all((folder, loop, standalone)):
        raise ValueError("Supply all three resize reports together")
    resize, modal, frozen = (json.loads(p.read_text("utf-8")) for p in (folder, loop, standalone))
    expected = {
        "native": True,
        "version": VERSION,
        "modules": build["manifest"],
        "editor": build["editor"]["editor.js"],
    }
    if any(r.get("build") != expected or not r.get("ok") for r in (resize, modal)):
        raise ValueError("Resize checks are incomplete or use a different native build")
    if not frozen.get("ok") or frozen.get("exe_sha256") != sha or frozen.get("exit_code") != 0:
        raise ValueError("Repeat the resize check on the release EXE")
    assert resize["input_after_resize"] and resize["recovery"]["hidden_undo_kept_original"]
    scenarios = resize["scenarios"]
    assert set(scenarios) == {"normal", "right", "bottom", "top_left", "split", "dense", "programmatic"}
    assert all(0 < s["preview_steps"] <= s["steps"] for n,s in scenarios.items() if n != "programmatic")
    assert [s["name"] for s in modal["runs"]] == ["single", "split", "dense"]
    assert all(s["frames"] == s["accepted"] > 0 for s in modal["runs"])
    assert modal["activation"] == ["before_size", "pending_frame"]
    assert len(modal["bursts"]) == 1
    burst = modal["bursts"][0]
    assert burst["changes"] == 73 and burst["targets"] == 12 and burst["release"]
    assert frozen["restored"] and frozen["inputs_unchanged"]
    assert {item["edge"] for item in frozen["changes"]} in ({2, 4, 6, 8}, set(range(1, 9)))
    assert all(x["editor_sizes"] > 1 and x["window_sizes"] > 1 for x in frozen["changes"])
    return {"resize": {
        "dpi": resize["dpi"],
        "native_steps": sum(s["steps"] for s in scenarios.values()),
        "recovery_checks": sorted(resize["recovery"]),
        "nested_window_updates": sum(x["frames"] for x in modal["runs"]),
        "burst_steps": burst["changes"],
        "burst_targets": burst["targets"],
        "activation_checks": modal["activation"],
        "exe_steps": sum(x["steps"] for x in frozen["changes"]),
        "exe_restored": frozen["restored"],
        "sample_inputs_unchanged": frozen["inputs_unchanged"],
    }}


def main():
    if not __debug__:
        raise RuntimeError("Packaging requires Python assertions. Remove -O and PYTHONOPTIMIZE.")
    parser = argparse.ArgumentParser()
    parser.add_argument("gui", type=Path, help="Native Windows GUI verification folder")
    parser.add_argument("cli", type=Path, help="Batch verification folder with XSim tests")
    parser.add_argument("unittest", type=Path, help="Successful verbose unittest log")
    parser.add_argument("compiled", type=Path, help="Successful native module test log")
    parser.add_argument("editor", type=Path, help="Native editor exercise report")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist", help="Directory containing the tested builds")
    parser.add_argument("--directory", action="store_true", help="Also pack the matching audited directory build")
    parser.add_argument("--resize", type=Path, help="Optional native resize.json, paired with both other resize checks")
    parser.add_argument("--resize-loop", type=Path, help="Nested resize loop modal.json")
    parser.add_argument("--exe-resize", type=Path, help="Frozen EXE exe_resize.json")
    args = parser.parse_args()
    dist = args.dist.resolve(strict=True)
    if dist == ROOT or not dist.is_relative_to(ROOT):
        raise ValueError("Choose a release directory below the project root")
    exe = dist / "VerilogStudio.exe"
    gui = json.loads((args.gui / "verify.json").read_text(encoding="utf-8-sig"))
    cli = json.loads((args.cli / "batch-results.json").read_text(encoding="utf-8-sig"))
    log = args.unittest.read_text(encoding="utf-8-sig")
    checks = re.search(r"Ran (\d+) tests in ([\d.]+)s\s+OK\s", log)
    if not checks:
        raise ValueError("Unit test summary missing")
    assert (
        cli["version"] == VERSION and cli["ok"] and cli["xsim"] and cli["frozen"] and cli["no_source_changes"]
    )
    assert gui["ok"] and gui["platform"] == "windows" and gui["frozen"] and gui["native"]
    assert gui["editor"] == "Monaco"
    assert gui["wave_reader"]["full"] == gui["wave_reader"]["segment"] == "native"
    compiled = re.search(r"Ran (\d+) tests in ([\d.]+)s\s+OK\s", args.compiled.read_text("utf-8-sig"))
    if not compiled or compiled[1] != checks[1]:
        raise ValueError("Source and native verification must cover the same test count")
    editor = json.loads(args.editor.read_text("utf-8-sig"))
    exercised = editor.get("build") or {}
    assets = {file.name: file_digest(file) for file in (ROOT / "build/webeditor").iterdir() if file.is_file()}
    if exercised.get("manifest") != file_digest(
        ROOT / "build/native/modules.json"
    ) or assets != exercised.get("editor"):
        raise ValueError("Re-run tools/verify_native.py <new-folder> --editor for this build")
    required = {
        "web_ready",
        "literal_read", "literal_save", "literal_restore", "mixed_save", "mixed_restore",
        "native_delivery",
        "immediate_save",
        "immediate_switch",
        "multicursor_undo",
        "sync_undo",
        "port_menu",
        "skip_connected",
        "preserve_expression",
        "incomplete_binding_diagnostic",
        "parameter_menu",
        "parameter_actual_unchanged",
        "no_implicit_write",
        "parameter_undo",
        "linked_port_definition",
        "large_edit",
        "large_undo",
        "legacy_save",
        "blocked_save_draft",
        "save_when_released",
        "utf16_restore",
        "automatic_fallback_keeps_draft",
        "restart_undo",
        "no_errors",
    }
    if (
        not required.issubset(editor["checks"])
        or not editor["info"]
        or any(i["errors"] or i["failure"] for i in editor["info"])
    ):
        raise ValueError("Incomplete native WebView2 verification")
    assert gui["mixed"]["data_out_11ns"] == "1XZ1" and cli["mixed_end_fs"] == 20000000
    assert len(gui["comparisons"]) == 2 and all(not v["differences"] for v in gui["comparisons"])
    assert [r["violations"] for r in gui["stream"]] == [0, 2, 1]
    assert cli["netlists"]["guarded_duplicates"] == 1
    assert cli["stream_crosscheck"]["state"] == "matched" and cli["stream_crosscheck"]["differences"] == 0
    assert (args.gui / "verify.json").stat().st_mtime >= exe.stat().st_mtime
    assert (args.cli / "batch-results.json").stat().st_mtime >= exe.stat().st_mtime
    sha = file_digest(exe)
    inspection = audit(exe)
    assert gui["exe_sha256"] == cli["exe_sha256"] == sha == inspection["sha256"]
    sizing = resize_proof(args.resize, args.resize_loop, args.exe_resize, exercised, sha)
    guide = read_file("assets/guide.md")
    atomic_write(dist / "快速开始.md", guide)
    guide_en = read_file("assets/guide.en.md")
    atomic_write(dist / "Quickstart.en.md", guide_en)
    readme = read_file("MANUAL.md").decode("utf-8")
    assert readme.startswith("# Verilog Studio " + VERSION)
    local_only = bool(gui.get("local_only"))
    extras = list(EXTRAS)
    if local_only:
        # Include only screenshots produced by this offline verification.
        assert "Literal Unicode spaces and separators preserved byte for byte" in gui["checks"]
        extras = ["first-failure", "diagnostic", "regression", "audit", "xsim-settings", "workspace", "handshake-ok"]
        readme = re.sub(r"!\[[^\]]*\]\(docs/screenshots/(?:ai-[a-z-]+|assistant|quick-completion)\.png\)", "", readme)
    shots = re.findall(r"!\[[^\]]*\]\(docs/screenshots/([a-z0-9-]+)\.png\)", readme)
    # Keep existing release screenshots intact while validating a candidate.
    folder = (ROOT if dist == ROOT / "dist" else dist) / "docs/screenshots"
    if folder.resolve() != folder:
        raise ValueError("Unexpected screenshot directory")
    folder.mkdir(parents=True, exist_ok=True)
    for name in dict.fromkeys(shots + extras):
        source = args.editor.parent if name == "parameters" else args.gui
        shutil.copyfile(source / (name + ".png"), folder / (name + ".png"))
    proof = {
        "version": VERSION,
        "exe_sha256": sha,
        "exe_bytes": exe.stat().st_size,
        "unit_tests": int(checks[1]),
        "unit_seconds": float(checks[2]),
        "native_tests": int(compiled[1]),
        "native_seconds": float(compiled[2]),
        "payload": inspection,
        "editor": gui["editor"],
        "wave_reader": gui["wave_reader"],
        "editor_native_modules": exercised["native_modules"],
        "editor_checks": editor["checks"],
        "editor_measurements": editor["measurements"],
        **sizing,
        "windows_checks": len(gui["checks"]),
        "local_only": local_only,
        **({} if local_only else {
            "mock_requests": gui["mock_requests"],
            "profiles": gui["protocols"],
        }),
        "batch_cases": [{k: v[k] for k in ("case", "status", "exit_code")} for v in cli["cases"]],
        "comparisons": [
            {k: v[k] for k in ("top", "duration", "points", "differences")} for v in gui["comparisons"]
        ],
        "mixed_output": cli["mixed_output"],
        "netlists": cli["netlists"],
        "stream_crosscheck": {
            k: cli["stream_crosscheck"][k] for k in ("top", "state", "points", "differences")
        },
        "stream": [{k: v for k, v in case.items() if k not in ("log", "wave")} for case in gui["stream"]],
        "mixed_end_fs": cli["mixed_end_fs"],
        "batch_xsim_seconds_limit": cli.get("xsim_timeout", 120),
        "live_ai_calls": False,
        "checks": gui["checks"],
    }
    evidence = (json.dumps(proof, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(dist / "verification.json", evidence)
    names = [
        "THIRD_PARTY.md",
        "LICENSE",
        *(
            "docs/notices/Monaco/" + n
            for n in (
                "LICENSE",
                "ThirdPartyNotices.txt",
                "@vscode-diff-LICENSE",
                "dompurify-LICENSE",
                "dompurify-LICENSE-MPL",
                "marked-LICENSE.md",
            )
        ),
        *("docs/notices/WebView2/" + n for n in ("LICENSE.txt", "NOTICE.txt")),
        *("examples/" + s for s in DEMO_INPUTS),
        *("docs/notices/" + n + ".txt" for n in NOTICES),
    ]
    common = {n: read_file(n) for n in names}
    for name in dict.fromkeys(shots + extras):
        common["docs/screenshots/" + name + ".png"] = read_file((folder / (name + ".png")).relative_to(ROOT))
    common["verification.json"] = evidence
    portable = dict(common)
    portable["VerilogStudio.exe"] = exe.read_bytes()
    portable["快速开始.md"] = guide
    portable["README.en.md"] = guide_en
    portable["README.md"] = (
        readme.partition("### 开发者构建")[0]
        .replace("在本工作区双击 `dist/VerilogStudio/VerilogStudio.exe` 启动快速版，或双击 `dist/VerilogStudio.exe` 启动单文件版。", "完整解压后双击 `VerilogStudio.exe`。可从视图菜单切换语言，英文指南见 [README.en.md](README.en.md)。")
        .replace("dist/VerilogStudio.exe", "VerilogStudio.exe")
        .replace("dist\\VerilogStudio.exe", "VerilogStudio.exe")
        .replace("在本工作区双击", "在解压目录双击")
    ).encode("utf-8")
    for n in (portable,):
        for fn in ("README.md", "README.en.md", "THIRD_PARTY.md"):
            for link in re.findall(r"\]\(([^)]*)\)", n[fn].decode("utf-8")):
                if "://" in link or link.startswith("#"):
                    continue
                if link not in n and not any(item.startswith(link + "/") for item in n):
                    raise ValueError(f"Broken link {fn} -> {link}")
    base = "VerilogStudio-" + VERSION
    employee = dist / "员工版"
    employee.mkdir(exist_ok=True)
    package = employee / (base + "-win64.zip")
    for rel in portable:
        if Path(rel).suffix.lower() in {
            ".py",
            ".pyc",
            ".pyd",
            ".spec",
            ".ps1",
            ".js",
            ".cpp",
            ".c",
            ".map",
            ".sqlite",
            ".env",
            ".zip",
        }:
            raise ValueError("Unexpected internal file: " + rel)
    pack(package, "VerilogStudio", portable)
    releases = [exe, package]
    if args.directory:
        folder = dist / "VerilogStudio"
        fast = folder / "VerilogStudio.exe"
        if folder.is_symlink() or folder.is_junction() or fast.is_symlink():
            raise ValueError("Unexpected link in build")
        payload = audit(fast, directory=True)
        fast_data = dict(portable)
        fast_data["VerilogStudio.exe"] = fast.read_bytes()
        runtime = folder / "_internal"
        runtime_manifest = {}
        # Only collect runtime files. Do not include anything installed beside the program.
        for entry in sorted(runtime.rglob("*")):
            if entry.is_file():
                rel = entry.relative_to(folder).as_posix()
                data = read_file(entry.relative_to(ROOT))
                fast_data[rel] = data
                runtime_manifest[rel] = hashlib.sha256(data).hexdigest()
        archive = employee / (base + "-win64-fast.zip")
        runtime_proof = {
            "version": VERSION,
            "exe_sha256": payload["sha256"],
            "exe_bytes": fast.stat().st_size,
            "payload": payload,
            "runtime": runtime_manifest,
            "single_file_test_reference": sha,
            "live_ai_calls": False,
        }
        fast_data["verification.json"] = (json.dumps(runtime_proof, indent=2) + "\n").encode()
        assert json.loads(fast_data["verification.json"]) == runtime_proof
        atomic_write(dist / "verification-fast.json", fast_data["verification.json"])
        pack(archive, "VerilogStudio", fast_data)
        releases.extend([fast, archive])
    sums = "".join(f"{file_digest(f)}  {f.relative_to(dist).as_posix()}\n" for f in releases)
    assert len(sums.splitlines()) == len(releases)
    atomic_write(dist / "SHA256SUMS.txt", sums.encode("utf-8"))
    print(sums)


if __name__ == "__main__":
    main()

