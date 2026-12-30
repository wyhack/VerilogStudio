"""Build a clean source tree and reproducible archive without traversing local profiles."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from studio import VERSION
from studio.examples import DEMO_INPUTS

DEMO = frozenset("examples/" + path for path in DEMO_INPUTS)
BINARY = {"assets/studio.ico"} | {
    f"docs/media/{view}-{language}.png"
    for view in ("workspace", "split", "assistant")
    for language in ("zh", "en")
}
ROOT_FILES = {
    ".gitattributes", ".gitignore", "CHANGELOG.md", "LICENSE", "MANUAL.md", "README.md",
    "README.en.md", "THIRD_PARTY.md", "VerilogStudio.spec", "build.ps1", "requirements.txt",
    "run_studio.py", "start_gui.bat", "version_info.txt",
}
WEB = {"build.mjs", "editor.js", "index.html", "languages.js", "locale.js",
       "package-lock.json", "package.json", "style.css"}
PATTERNS = {
    "private key block": rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    "provider credential shape": rb"\b(?:sk-[a-zA-Z0-9_-]{16,}|gh[pousr]_[a-zA-Z0-9]{20,}|github_pat_[a-zA-Z0-9_]{18,}|AIza[a-zA-Z0-9_-]{25,}|AKIA[A-Z0-9]{16})",
    "personal profile path": rb"(?i)\b[a-z]:[\\/]+(?:users|workspace|cworkspace|documents and settings)[\\/]+",
    "URL with login": rb"(?i)\bhttps?://[^/ :\s]+:[^/ \s]+@",
    "URL with sensitive query": rb"(?i)[?&](?:api_key|token|access_token|key)=[a-z0-9_-]{12,}",
    "embedded bearer value": rb"(?i)\bbearer [a-z0-9._~-]{24,}",
    "assigned service credential": rb"""(?i)\b(?:access_token|api_key|api_secret|client_secret)["']?\s*[:=]\s*["'][a-z0-9_.~-]{20,}["']""",
}
RULES = [(name, re.compile(pattern)) for name, pattern in PATTERNS.items()]


def allowed(name: str) -> bool:
    path = PurePosixPath(name)
    if (
        not name or name != path.as_posix() or path.is_absolute()
        or any(c in name for c in ("\\", ":", "\0", "\r", "\n"))
        or any(part in ("..", ".") or part.lower().startswith(".env") for part in path.parts)
    ):
        return False
    if name in ROOT_FILES | DEMO | BINARY:
        return True
    folder = path.parent.as_posix()
    if folder in {"studio", "studio/ui", "tests", "tools"}:
        return name in {"tools/source-files.txt"} or bool(re.fullmatch(r"[a-z_][a-z0-9_]*\.py", path.name))
    if folder == "native":
        return path.name in {"wave.cpp", "webview.cpp"}
    if folder == "assets":
        return path.name in {"guide.md", "guide.en.md", "reference.vcd", "selected.svg"}
    if folder == "assets/reports":
        return bool(re.fullmatch(r"demo_capture_[a-z_]+\.rpt", path.name))
    if folder == "docs":
        return path.name in {".nojekyll", "index.html", "en.html", "release.css", "release.js"}
    if folder in {"docs/notices", "docs/notices/WebView2", "docs/notices/Monaco"}:
        return path.suffix.lower() in {".txt", ".md"} or "LICENSE" in path.name
    if folder == "web":
        return path.name in WEB
    return name == "docs/media/logo.svg"


def checked_path(name: str) -> Path:
    if not allowed(name):
        raise ValueError("Unexpected input path")
    p = ROOT
    for part in PurePosixPath(name).parts:
        p /= part
        if p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()):
            raise ValueError(f"Link in source path {name}")
    info = p.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not p.resolve().is_relative_to(ROOT):
        raise ValueError(f"Unexpected source object {name}")
    if info.st_size > 5_000_000:
        raise ValueError(f"Unexpected source size {name}")
    return p


def public_manual(text: str) -> str:
    # Employee screenshots belong to local acceptance runs. Never collect them.
    text = re.sub(r"(?m)^!\[[^\]]*\]\(docs/screenshots/[^)]+\)\s*$", "", text)
    return re.sub(r"\n{3,}", "\n\n", text)


def payload(name: str) -> bytes:
    data = checked_path(name).read_bytes()
    if name in BINARY:
        if name.endswith(".png"):
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError(f"Invalid image {name}")
            pos = 8
            kind = None
            while pos < len(data):
                kind = data[pos + 4:pos + 8]
                if kind not in (b"IHDR", b"IDAT", b"IEND", b"pHYs", b"gAMA", b"sRGB"):
                    raise ValueError(f"Unexpected image metadata {name}")
                pos += 12 + int.from_bytes(data[pos:pos+4], "big")
            if pos != len(data) or kind != b"IEND":
                raise ValueError(f"Invalid image size {name}")
        elif not data.startswith(b"\0\0\1\0"):
            raise ValueError(f"Invalid icon {name}")
        return data
    text = data.decode("utf-8").replace("\r\n", "\n")
    if "\0" in text:
        raise ValueError(f"Unexpected binary in {name}")
    if name == "MANUAL.md":
        text = public_manual(text)
    data = text.encode("utf-8")
    for category, pattern in RULES:
        if pattern.search(data):
            raise ValueError(f"Review {name} locally ({category})")
    if name.endswith(".py"):
        compile(data, name, "exec")
    if name.endswith(".json"):
        json.loads(text)
    return data


def collect() -> dict[str, bytes]:
    paths = checked_path("tools/source-files.txt").read_text("utf-8").splitlines()
    if sorted(set(paths)) != paths or len(set(p.casefold() for p in paths)) != len(paths):
        raise ValueError("Expected a sorted, case-unique source list")
    if (ROOT_FILES | DEMO | BINARY) - set(paths):
        raise ValueError("Missing required input")
    files = {name: payload(name) for name in paths}
    for name, data in files.items():
        if not name.endswith(".md") or name.startswith("docs/notices/"):
            continue
        for link in re.findall(r"\]\(([^)]+)\)", data.decode("utf-8")):
            if link.startswith(("#", "https://", "http://")):
                continue
            url = (PurePosixPath(name).parent / link.split("#")[0]).as_posix()
            if url not in files and not any(p.startswith(url + "/") for p in files):
                raise ValueError(f"Unresolved relative link in {name}")
    return files


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def package(output: Path, files: dict[str, bytes]):
    tree = output / "VerilogStudio"
    archive = output / f"VerilogStudio-{VERSION}-source.zip"
    output.mkdir(parents=True, exist_ok=False)
    tree.mkdir()
    with zipfile.ZipFile(archive, "x") as bundle:
        for name, body in files.items():
            target = tree / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(body)
            item = zipfile.ZipInfo("VerilogStudio/" + name)
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | 0o644) << 16
            bundle.writestr(item, body, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(archive) as bundle:
        expected = {"VerilogStudio/" + p for p in files}
        if len(bundle.namelist()) != len(expected) or set(bundle.namelist()) != expected or bundle.testzip():
            raise RuntimeError("Archive verification failed")
        for name, body in files.items():
            if bundle.read("VerilogStudio/" + name) != body or (tree / name).read_bytes() != body:
                raise RuntimeError("Archive content mismatch")
    hashes = {archive.name: digest(archive.read_bytes())}
    hashes.update({"VerilogStudio/" + name: digest(body) for name, body in files.items()})
    (output / "SHA256SUMS.txt").write_text(
        "".join(f"{sha}  {name}\n" for name, sha in hashes.items()), encoding="utf-8", newline="\n"
    )
    print(f"{archive.name} {archive.stat().st_size} bytes {hashes[archive.name]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, help="New export folder. Omit to validate only.")
    opts = parser.parse_args()
    files = collect()
    print(f"Validated {len(files)} allowlisted files ({len(BINARY)} reviewed images)")
    if opts.output:
        package(opts.output.resolve(), files)


if __name__ == "__main__":
    main()
