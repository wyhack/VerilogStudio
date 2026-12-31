"""File codecs, conflict detection and per-user application data."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .i18n import tr


def app_home() -> Path:
    base = Path(
        os.environ.get("VERILOG_STUDIO_HOME")
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VerilogStudio"
    )
    base.mkdir(parents=True, exist_ok=True)
    return base.resolve()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_digest(path: Path, cancel=lambda: False) -> str:
    value = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            if cancel():
                raise InterruptedError
            value.update(chunk)
    return value.hexdigest()


class ChangedOnDisk(OSError):
    def __init__(self, path):
        super().__init__(tr("{0} 已在其他位置更改。未覆盖，请刷新后重新合并。", path))
        self.path = path


def disk_version(path: Path):
    """The empty string means this destination must still be absent. None disables comparison."""
    try:
        return file_digest(path)
    except FileNotFoundError:
        return ""


@contextmanager
def write_guard(path):
    """Serialize commits from other Studio processes sharing this directory, including different profiles."""
    from PyQt5.QtCore import QLockFile

    label = digest(os.path.normcase(path.name).encode("utf-8"))[:24]
    lock = QLockFile(str(path.parent / f".vs-save-{label}.lock"))
    if not lock.tryLock(1500):
        raise OSError(tr("另一进程正在保存，或目录不可写。请稍后重试。  {0}", path))
    try:
        yield
    finally:
        lock.unlock()


def _publish(name, path: Path, expected_hash):
    # On Windows even a short-lived file reader can deny delete sharing. Retry
    # the atomic commit only, always rechecking the original document first.
    waits = iter((0.012, 0.024, 0.048, 0.080, 0.120))
    while True:
        try:
            if expected_hash is not None and (path.is_symlink() or disk_version(path) != expected_hash):
                raise ChangedOnDisk(path)
            if expected_hash == "":
                try:
                    if os.name == "nt":
                        os.rename(name, path)
                    else:
                        os.link(name, path)
                except FileExistsError as exc:
                    raise ChangedOnDisk(path) from exc
                return
            if path.is_file():
                mode = path.stat().st_mode
                if not mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
                    raise PermissionError(tr("文件为只读，未覆盖。请使用另存为或调整文件权限。  {0}", path))
                os.chmod(name, mode)
            os.replace(name, path)
            return
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            delay = next(waits, None)
            if delay is None:
                raise PermissionError(
                    tr(
                        "文件仍被占用或缺少替换权限，未覆盖。请关闭占用文件的程序后重试，或另存为副本。  {0}",
                        path,
                    )
                ) from exc
            time.sleep(delay)


def atomic_write(path: Path, data: bytes, *, expected_hash=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".vs-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        with write_guard(path):
            _publish(name, path, expected_hash)
    finally:
        if os.path.exists(name):
            try:
                os.unlink(name)
            except PermissionError:
                os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
                os.unlink(name)


def save_json(path: Path, obj, *, expected_hash=None):
    raw = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(path, raw, expected_hash=expected_hash)
    return digest(raw)


def json_data(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def decode(raw: bytes) -> tuple[str, str]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16-le" if raw[0] == 255 else "utf-16-be"
        return raw[2:].decode(encoding), encoding
    if b"\x00" in raw:
        raise ValueError(tr("检测到二进制数据，请用文本文件打开。"))
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        try:
            return raw.decode("gbk"), "gbk"
        except UnicodeDecodeError:
            return raw.decode("gb18030"), "gb18030"


def read_source(path: Path) -> str:
    return decode(path.read_bytes())[0].replace("\r\n", "\n").replace("\r", "\n")


def log_tail(path: Path, limit: int) -> str:
    """Read the end of a UTF-8 simulation transcript without copying the whole run."""
    if limit <= 0:
        return ""
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        start = max(0, size - (limit + 1) * 4)
        stream.seek(start)
        raw = stream.read()
    if not start:
        return decode(raw)[0].replace("\r\n", "\n").replace("\r", "\n")[-limit:]
    # A seek can land inside a UTF-8 character. The extra complete character
    # in the read budget covers this and a CRLF split at the boundary.
    offset = 0
    while offset < min(len(raw), 3) and raw[offset] & 0xC0 == 0x80:
        offset += 1
    try:
        text = raw[offset:].decode("utf-8")
    except UnicodeDecodeError:
        return read_source(path)[-limit:]
    return text.replace("\r\n", "\n").replace("\r", "\n")[-limit:]


_EOLS = ("\n", "\r\n", "\r")


def _endings(raw):
    """Ordinary files need one setting. Mixed files retain one byte per original break."""
    pairs = raw.count("\r\n")
    counts = (raw.count("\n") - pairs, pairs, raw.count("\r") - pairs)
    if sum(bool(n) for n in counts) <= 1:
        return _EOLS[counts.index(max(counts))], b""
    marks = bytes(_EOLS.index(m[0]) for m in re.finditer(r"\r\n?|\n", raw))
    best = max(counts)
    default = next(k for k in marks if counts[k] == best)
    return _EOLS[default], marks


def _reflow(previous, marks, text, default):
    """Keep existing breaks across line edits, using the preferred style for new lines."""
    count = text.count("\n")
    if count == len(marks):
        return marks
    # Bound memory even for generated files containing millions of short lines.
    if max(len(marks), count) > 150000:
        limit = min(len(previous), len(text))
        lo = 0
        while lo < limit and previous[lo] == text[lo]:
            lo += 1
        start = previous.count("\n", 0, lo)
        end = len(marks) - min(len(marks) - start, count - start)
        return marks[:start] + bytes([default]) * max(count - len(marks), 0) + marks[end:]
    old, new = previous.split("\n")[:-1], text.split("\n")[:-1]
    start, stop, tail = 0, len(old), len(new)
    while start < min(stop, tail) and old[start] == new[start]:
        start += 1
    while start < min(stop, tail) and old[stop - 1] == new[tail - 1]:
        stop -= 1
        tail -= 1
    result = bytearray([default]) * count
    result[:start], result[tail:] = marks[:start], marks[stop:]
    # Only compare the changed span. Bound the quadratic worst case for repeated HDL.
    if max(stop, tail) - start <= 2000:
        from difflib import SequenceMatcher

        spans = SequenceMatcher(None, old[start:stop], new[start:tail]).get_opcodes()
    else:
        spans = [("replace", 0, stop - start, 0, tail - start)]
    for _, a, b, c, d in spans:
        keep = min(b - a, d - c)
        if keep:
            result[start + d - keep : start + d] = marks[start + b - keep : start + b]
    return bytes(result)


@dataclass
class Document:
    path: Path
    text: str
    encoding: str
    eol: str
    saved_hash: str
    endings: bytes = b""

    @classmethod
    def load(cls, path: Path) -> Document:
        path = path.resolve()
        if path.stat().st_size > 16 * 1024 * 1024:
            raise ValueError(tr("单个编辑文件上限为 16 MiB。波形文件请从“波形”面板打开。"))
        raw = path.read_bytes()
        text, enc = decode(raw)
        eol, marks = _endings(text)
        return cls(path, text.replace("\r\n", "\n").replace("\r", "\n"), enc, eol, digest(raw), marks)

    def changed(self) -> bool:
        try:
            return self.saved_hash != digest(self.path.read_bytes())
        except OSError:
            return True

    def disk_text(self, text):
        if not self.endings:
            return text.replace("\n", self.eol)
        codes = iter(_reflow(self.text, self.endings, text, _EOLS.index(self.eol)))
        last = None
        end = -1

        def restore(match):
            nonlocal last, end
            delimiter = _EOLS[next(codes)]
            # A lone CR followed by an empty LF line would collapse into a single CRLF.
            if last == "\r" and delimiter == "\n" and match.start() == end:
                delimiter = "\r\n"
            last, end = delimiter, match.end()
            return delimiter

        return re.sub("\n", restore, text)

    def save(self, text: str, force=False, encoding=None):
        target_enc = encoding or self.encoding
        rendered = self.disk_text(text)
        style, marks = _endings(rendered) if self.endings and "\n" in text else (self.eol, b"")
        data = rendered.encode(target_enc)
        if target_enc.startswith("utf-16"):
            data = (b"\xff\xfe" if target_enc.endswith("le") else b"\xfe\xff") + data
        if not force and self.changed():
            raise ChangedOnDisk(self.path)
        atomic_write(self.path, data, expected_hash=None if force else self.saved_hash)
        self.saved_hash, self.text, self.encoding = digest(data), text, target_enc
        self.eol, self.endings = style, marks
