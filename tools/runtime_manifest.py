"""Bind desktop and CLI results to the same collected runtime as the launcher."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def _inventory(folder):
    runtime = folder / "_internal"
    if any(p.is_symlink() or p.is_junction() for p in (folder, runtime)) or not runtime.is_dir():
        raise ValueError("Expected a real collected application directory")
    entries = {}
    for path in runtime.rglob("*"):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Unexpected link in the runtime")
        if path.is_file():
            entries[path.relative_to(folder).as_posix()] = path
    return entries


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record_build(folder: Path, toc):
    # Use the bundler's explicit collection list. Refuse unexpected files
    # before opening any of them, even if they appear beside a valid DLL.
    allowed = {
        "_internal/" + name.replace(chr(92), "/")
        for name, _, kind in toc
        if kind not in ("EXECUTABLE", "PKG")
    }
    entries = _inventory(folder)
    if not allowed or entries.keys() != allowed:
        raise ValueError(f"Runtime does not match COLLECT ({len(allowed)} planned, {len(entries)} found)")
    rows = {name: _hash(entries[name]) for name in sorted(entries)}
    target = folder.parent / "runtime-files.json"
    if target.is_symlink() or target.is_junction():
        raise ValueError("Unexpected link at build inventory")
    target.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf8")


def verified_runtime(exe: Path):
    if exe.is_symlink():
        raise ValueError("Unexpected linked launcher")
    inventory = exe.parent.parent / "runtime-files.json"
    if inventory.is_symlink() or not inventory.is_file():
        raise ValueError("Rebuild the application to generate its runtime inventory")
    expected = json.loads(inventory.read_text(encoding="utf8"))
    entries = _inventory(exe.parent)
    if not expected or entries.keys() != expected.keys():
        raise ValueError("Collected runtime has unexpected or missing files")
    for name, path in entries.items():
        if _hash(path) != expected[name]:
            raise ValueError("A collected file changed after the build")
    return expected


def identity(manifest):
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf8")
    return hashlib.sha256(raw).hexdigest()


def runtime_id(exe: Path):
    if not (exe.parent / "_internal").exists():
        return ""
    return identity(verified_runtime(exe))
