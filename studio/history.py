"""Local versions, crash-safe editor drafts, and line-wise three-way merging."""

from __future__ import annotations

import os
import sqlite3
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher, unified_diff
from pathlib import Path
from threading import RLock
from time import time_ns

from .i18n import stored_label, tr
from .storage import Document, app_home, digest

MAX_TEXT = 32 * 1024 * 1024
HISTORY_LIMIT = 128 * 1024 * 1024
FILE_LIMIT = 32
HISTORY_ERRORS = (OSError, sqlite3.Error, ValueError, zlib.error)


def _pack(text):
    data = text.encode("utf-8")
    if len(data) > MAX_TEXT:
        raise ValueError(tr("单份本地记录最多 32 MiB，请另存大文件。"))
    return zlib.compress(data, 1)


def _unpack(blob):
    obj = zlib.decompressobj()
    value = obj.decompress(blob, MAX_TEXT + 1)
    if len(value) > MAX_TEXT or not obj.eof or obj.unused_data:
        raise ValueError(tr("记录不完整或过大。"))
    return value.decode("utf-8")


def identity(path):
    return os.path.normcase(str(Path(path).resolve()))


@dataclass(frozen=True)
class Record:
    id: int
    kind: str
    owner: str
    location: str
    name: str
    stamp: int
    line: int
    column: int
    reason: str
    signature: str

    @property
    def path(self):
        return Path(self.name)


class History:
    """Writes are transactions. Each application instance owns independent drafts."""

    def __init__(self, owner: str, home: Path | None = None):
        self.owner = owner
        self.home = home or app_home() / "local-history"
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = self.home / "edits.sqlite3"
        self.guard = RLock()
        self.connection = None
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS edits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL, owner TEXT NOT NULL, location TEXT NOT NULL,
                    name TEXT NOT NULL, filekey TEXT NOT NULL, stamp INTEGER NOT NULL,
                    line INTEGER NOT NULL, col INTEGER NOT NULL, reason TEXT NOT NULL,
                    signature TEXT NOT NULL, base BLOB, body BLOB NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_draft
                    ON edits(owner, filekey) WHERE kind = 'draft';
                CREATE INDEX IF NOT EXISTS by_file ON edits(filekey, stamp);
                CREATE INDEX IF NOT EXISTS by_type ON edits(kind, stamp);
                COMMIT;
            """)

    @contextmanager
    def open(self):
        with self.guard:
            if self.connection is None:
                self.connection = sqlite3.connect(self.path, timeout=1.5, check_same_thread=False)
                self.connection.execute("PRAGMA synchronous=NORMAL")
            with self.connection:
                yield self.connection

    def close(self):
        with self.guard:
            if self.connection is not None:
                self.connection.close()
                self.connection = None

    def __del__(self):
        if getattr(self, "connection", None) is not None:
            self.connection.close()

    def draft(self, location, source: Document, text: str, line=1, col=1):
        if text == source.text and source.path.is_file():
            self.end(source.path)
            return
        body = _pack(text)
        key = identity(source.path)
        with self.open() as db:
            # Never let removal of an old draft commit if the replacement cannot fit on disk.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id FROM edits WHERE kind='draft' AND owner=? AND filekey=? "
                "AND signature=? AND location=?",
                (self.owner, key, source.saved_hash, str(location)),
            ).fetchone()
            if row:
                db.execute(
                    "UPDATE edits SET stamp=?,line=?,col=?,body=? WHERE id=?",
                    (time_ns(), line, col, body, row[0]),
                )
            else:
                db.execute(
                    "INSERT OR REPLACE INTO edits(kind,owner,location,name,filekey,stamp,line,col,"
                    "reason,signature,base,body) VALUES('draft',?,?,?,?,?,?,?,'未保存草稿',?,?,?)",
                    (
                        self.owner,
                        str(location),
                        str(source.path),
                        key,
                        time_ns(),
                        line,
                        col,
                        source.saved_hash,
                        _pack(source.text),
                        body,
                    ),
                )

    def end(self, path=None):
        with self.open() as db:
            if path is None:
                db.execute("DELETE FROM edits WHERE kind='draft' AND owner=?", (self.owner,))
            else:
                db.execute(
                    "DELETE FROM edits WHERE kind='draft' AND owner=? AND filekey=?",
                    (self.owner, identity(path)),
                )

    def remember(self, location, path, text, reason=tr("保存前"), line=1, col=1):
        key = identity(path)
        body = _pack(text)
        signature = digest(text.encode("utf-8"))
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute(
                "SELECT signature FROM edits WHERE filekey=? AND kind='saved' ORDER BY id DESC LIMIT 1",
                (key,),
            ).fetchone()
            if latest and latest[0] == signature:
                return
            db.execute(
                "INSERT INTO edits(kind,owner,location,name,filekey,stamp,line,col,reason,signature,body)"
                " VALUES('saved','',?,?,?,?,?,?,?,?,?)",
                (
                    str(location),
                    str(path),
                    key,
                    time_ns(),
                    line,
                    col,
                    stored_label(reason),
                    signature,
                    body,
                ),
            )
            db.execute(
                "DELETE FROM edits WHERE id IN (SELECT id FROM edits WHERE kind='saved' "
                "AND filekey=? ORDER BY id DESC LIMIT -1 OFFSET ?)",
                (key, FILE_LIMIT),
            )
            db.execute(
                "DELETE FROM edits WHERE id IN (SELECT id FROM (SELECT id, "
                "SUM(length(body)) OVER (ORDER BY id DESC) total FROM edits WHERE kind='saved') "
                "WHERE total>?)",
                (HISTORY_LIMIT,),
            )

    def records(self, path=None, *, drafts=False):
        query = "SELECT id,kind,owner,location,name,stamp,line,col,reason,signature FROM edits WHERE "
        params = []
        if drafts:
            query += "kind='draft' AND owner<>?"
            params.append(self.owner)
        else:
            query += "kind='saved'"
        if path is not None:
            query += " AND filekey=?"
            params.append(identity(path))
        with self.open() as db:
            return [Record(*r) for r in db.execute(query + " ORDER BY stamp DESC", params)]

    def read(self, record: Record):
        with self.open() as db:
            value = db.execute(
                "SELECT base,body FROM edits WHERE id=? AND stamp=?",
                (record.id, record.stamp),
            ).fetchone()
        if not value:
            raise ValueError(tr("此记录已更新或已清除，请刷新列表。"))
        return (_unpack(value[0]) if value[0] is not None else None, _unpack(value[1]))

    def forget(self, record: Record):
        with self.open() as db:
            db.execute(
                "DELETE FROM edits WHERE id=? AND stamp=? AND owner<>?",
                (record.id, record.stamp, self.owner),
            )

    def clear_versions(self, path=None):
        with self.open() as db:
            if path is None:
                db.execute("DELETE FROM edits WHERE kind='saved'")
            else:
                db.execute(
                    "DELETE FROM edits WHERE kind='saved' AND filekey=?",
                    (identity(path),),
                )


@dataclass(frozen=True)
class Conflict:
    line: int
    base: str
    local: str
    external: str


@dataclass(frozen=True)
class Merge:
    blocks: list[str | Conflict]

    @property
    def conflicts(self):
        return [block for block in self.blocks if isinstance(block, Conflict)]

    def resolve(self, decisions=()):
        chosen = iter(decisions)
        parts = []
        for block in self.blocks:
            if isinstance(block, str):
                parts.append(block)
            else:
                value = next(chosen, None)
                if not isinstance(value, str):
                    raise ValueError(tr("仍有未处理的冲突。"))
                parts.append(value)
        return "".join(parts)


def merge_text(original: str, local: str, external: str) -> Merge:
    """Preserve disjoint line edits. Never inject conflict markers into source code."""
    if local == original or local == external:
        return Merge([external])
    if external == original:
        return Merge([local])
    if max(len(original), len(local), len(external)) > 3_000_000:
        return Merge([Conflict(1, original, local, external)])
    base = original.splitlines(True)
    edits = []
    for side, text in enumerate((local, external)):
        changed = text.splitlines(True)
        matcher = SequenceMatcher(None, base, changed, autojunk=len(base) > 2000)
        edits.extend((i, j, side, changed[a:b]) for op, i, j, a, b in matcher.get_opcodes() if op != "equal")
    edits.sort()
    blocks = []
    pos = k = 0
    while k < len(edits):
        first, end = edits[k][:2]
        blocks.extend(["".join(base[pos:first])])
        last = k + 1
        while last < len(edits):
            a, b = edits[last][:2]
            # Two insertions at one position compete. A replacement touching an edge does not.
            if a >= end and not (first == end == a == b):
                break
            end = max(end, b)
            last += 1
        before = "".join(base[first:end])
        values = []
        for side in (0, 1):
            cursor = first
            parts = []
            for i, j, whose, lines in edits[k:last]:
                if whose == side:
                    parts.extend(base[cursor:i])
                    parts.extend(lines)
                    cursor = j
            parts.extend(base[cursor:end])
            values.append("".join(parts))
        left, right = values
        if left == right or left == before or right == before:
            blocks.append(right if left == before else left)
        else:
            blocks.append(Conflict(first + 1, before, left, right))
        k, pos = last, end
    blocks.append("".join(base[pos:]))
    return Merge(blocks)


def preview_diff(old, new, source=tr("当前内容"), target=tr("候选版本"), limit=2400):
    if old == new:
        return tr("两份文本一致。")
    if len(old) + len(new) > 6_000_000:
        return tr("文本较大，请切换到全文核对。")
    lines = []
    for i, line in enumerate(
        unified_diff(
            old.splitlines(True),
            new.splitlines(True),
            fromfile=source,
            tofile=target,
            lineterm="\n",
        )
    ):
        if i >= limit:
            lines.append(tr("… 已截短差异预览，可通过全文核对其余内容。"))
            break
        lines.append(line[:4000].rstrip("\n") + ("  …" if len(line) > 4000 else ""))
        if not line.endswith("\n"):
            lines.append(tr("\\ 文件末尾无换行符"))
    return "\n".join(lines)
