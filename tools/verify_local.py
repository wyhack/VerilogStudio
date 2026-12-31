"""Run the same offline file, editor, project and simulator checks before and after compilation."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULES = (
    "test_audit",
    "test_batch",
    "test_binding",
    "test_cdc",
    "test_changes",
    "test_core",
    "test_crosscheck",
    "test_dependencies",
    "test_filelist",
    "test_formatting",
    "test_handshake",
    "test_history",
    "test_icarus_paths",
    "test_intellisense",
    "test_jobqueue",
    "test_line_endings",
    "test_marks",
    "test_measure",
    "test_mixed_navigation",
    "test_monaco",
    "test_navigation",
    "test_i18n",
    "test_panes",
    "test_products",
    "test_references",
    "test_resize",
    "test_samples",
    "test_segments",
    "test_semantic",
    "test_snapshot_diff",
    "test_startup",
    "test_substitutions",
    "test_suite",
    "test_timing",
    "test_unicode",
    "test_wave_data",
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Run without Python optimizations")
    log = args.log.resolve()
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        parser.error("Choose a new log")
    # Start in a separate local profile. Pass only system paths and toolchain settings.
    names = (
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
        "LOCALAPPDATA",
        "APPDATA",
        "USERPROFILE",
        "PUBLIC",
        "PROGRAMDATA",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
        "COMPUTERNAME",
        "SESSIONNAME",
        "USERNAME",
        "PATH",
        "TEMP",
        "TMP",
        "SYSTEMDRIVE",
        "HOMEDRIVE",
        "HOMEPATH",
        "USERDOMAIN",
        "XILINX_VIVADO",
        "IVERILOG_ROOT",
    )
    env = {name: os.environ[name] for name in names if os.environ.get(name)}
    profile = log.with_name(log.name + ".profile")
    profile.mkdir(exist_ok=False)
    env.update(
        PYTHONUTF8="1",
        PYTHONPATH=os.pathsep.join(str(p) for p in (ROOT / ".deps", ROOT)),
        QT_QPA_PLATFORM="offscreen",
        VERILOG_STUDIO_HOME=str(profile),
    )
    launcher = [sys.executable, "-X", "utf8", "-X", "faulthandler"]
    if args.native:
        cmd = launcher + ["tools/verify_native.py", str(log), "--modules", *MODULES]
        return subprocess.run(cmd, cwd=ROOT, env=env).returncode
    cmd = launcher + ["-m", "unittest", "-v"] + ["tests." + name for name in MODULES]
    with log.open("xb") as detail:
        run = subprocess.run(cmd, cwd=ROOT, env=env, stdout=detail, stderr=subprocess.STDOUT)
    print(log.read_text("utf8", errors="replace")[-540:])
    return run.returncode


if __name__ == "__main__":
    raise SystemExit(main())
