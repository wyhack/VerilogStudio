"""Read-only inspection of a run against the current open buffers and project."""

from __future__ import annotations

import difflib
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .i18n import tr
from .project import HEADERS, RTL, VHDL, natural
from .storage import digest, json_data, read_source

MAX_PREVIEW = 2 * 1024 * 1024
MAX_DIFF = 6000


@dataclass(frozen=True)
class Change:
    name: str
    state: str
    location: str
    path: Path | None = None
    snapshot: Path | None = None
    expected: str = ""
    note: str = ""
    config: tuple[str, str] | None = None

    @property
    def changed(self):
        return self.state not in (tr("一致"), tr("未核验"))


def _text(path):
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ValueError(tr("单个文件超过 64 MiB。"))
    return read_source(path)


def _tracked(project, name, known):
    if name in known:
        return known[name]
    raw = Path(name)
    if (
        raw.anchor
        or ".." in raw.parts
        or ":" in name
        or raw.suffix.lower() not in HEADERS | RTL | VHDL
        or "\x00" in name
    ):
        return None
    path = project.path(name)
    return path if path.is_relative_to(project.root) else None


def inspect_run(project, result, memory, cancel=lambda: False):
    """Only consider inputs recorded in snapshot.json. Do not read arbitrary paths from a log."""
    folder = result.folder.resolve()
    if not folder.is_relative_to((project.folder / "runs").resolve()):
        raise ValueError(tr("该记录不在本工程的运行目录中。"))
    manifest = folder / "snapshot.json"
    if (
        not manifest.is_file()
        or manifest.stat().st_size > 16 * 1024 * 1024
        or not manifest.resolve().is_relative_to(folder)
    ):
        raise ValueError(tr("本次运行没有可用的源码清单。"))
    data = json_data(manifest)
    sources, hashes = data.get("sources"), data.get("sha256_utf8_lf")
    if not isinstance(sources, dict) or not isinstance(hashes, dict) or not sources:
        raise ValueError(tr("源码清单无效，无法进行历史对比。"))
    changes = []
    known = {project.rel(p): p for p in project.files if p.suffix.lower() in HEADERS | RTL | VHDL}
    active = set(project.sources) | {project.path(s) for s in project.options.vhdl}
    if project.options.xsim_glbl:
        from .runner import Tools

        tools = Tools.discover()
        if tools.xsim:
            glbl = tools.glbl.resolve()
            known[project.rel(glbl)] = glbl
            active.add(glbl)
    compiled = data.get("compiled") if isinstance(data.get("compiled"), list) else []
    for key, name in sources.items():
        if cancel():
            raise InterruptedError
        if not (
            isinstance(name, str)
            and isinstance(key, str)
            and re.fullmatch(r"src/vs\d{5}\.(v|sv|svh|vh|inc|vhd|vhdl)", key)
        ):
            raise ValueError(tr("源码清单的文件名无效。"))
        try:
            expected = hashes.get(key, "")
            if not isinstance(expected, str) or not re.fullmatch("[a-f0-9]{64}", expected):
                raise ValueError(tr("原始文件校验值缺失。"))
            path = _tracked(project, name, known)
            if not path:
                raise ValueError(tr("该文件已不在当前工程路径范围内。"))
            archived = folder / "original" / key
            if not archived.is_file():
                archived = folder / key
            if not archived.resolve().is_relative_to(folder):
                raise ValueError(tr("历史源码位置异常。"))
            original = _text(archived)
            if digest(original.encode()) != expected:
                raise ValueError(tr("存档与清单校验值不一致。较早版本可能只保存了重写 include 后的源码。"))
            location = tr("编辑器") if path in memory else tr("磁盘")
            item = (path, archived, expected)
            if path not in memory and not path.is_file():
                ch = Change(name, tr("缺失"), location, *item)
            else:
                current = memory[path] if path in memory else _text(path)
                state = tr("一致") if current == original else tr("已改动")
                if key in compiled and path not in active:
                    state = tr("移出编译") if state == tr("一致") else tr("改动且移出")
                ch = Change(name, state, location, *item)
        except (OSError, ValueError) as exc:
            ch = Change(name, tr("未核验"), "—", note=str(exc))
        changes.append(ch)
    if isinstance(data.get("options"), dict):

        def serialize(value):
            return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"

        before, after = serialize(data["options"]), serialize(asdict(project.options))
        changes.append(
            Change(
                tr("编译与仿真选项"),
                tr("一致") if before == after else tr("配置改动"),
                tr("工程"),
                config=(before, after),
            )
        )
    return sorted(changes, key=lambda c: (not c.changed, c.state == tr("一致"), natural(c.name)))


def render_change(change, memory):
    """Re-verify the archived content before rendering a bounded unified diff."""
    if change.note:
        return change.note, None
    if change.config:
        a, b = change.config
    else:
        a = _text(change.snapshot)
        if digest(a.encode()) != change.expected:
            return tr("存档已变化，请重新打开对比。"), None
        if change.path in memory:
            b = memory[change.path]
        elif change.path.is_file():
            b = _text(change.path)
        else:
            b = ""
    if max(len(a), len(b)) > MAX_PREVIEW or max(a.count("\n"), b.count("\n")) > 30000:
        return tr("文件过大，已完成内容核对。逐行预览支持不超过 2 Mi 字符且不超过 30,000 行的文件。"), None
    if a == b:
        return tr("归一化换行后的内容一致。\n\n") + a, 1
    lines = []
    first = None
    target = 1
    for line in difflib.unified_diff(
        a.splitlines(keepends=True),
        b.splitlines(keepends=True),
        tr("仿真快照 / ") + change.name,
        tr("当前") + change.location + " / " + change.name,
        n=4,
        lineterm="",
    ):
        if line.startswith("@@ "):
            match = re.search(r"\+(\d+)", line)
            if match:
                target = max(1, int(match[1]))
        elif line.startswith(("+", "-")) and len(lines) >= 2 and first is None:
            first = target
        elif line.startswith(" ") and first is None:
            target += 1
        if len(lines) >= MAX_DIFF:
            lines.append(tr("… 差异预览已截断 …"))
            break
        lines.append(line.rstrip("\n"))
        if not line.endswith("\n") and line.startswith(("+", "-", " ")) and len(lines) > 2:
            lines.append(tr("  （此行末尾无换行符）"))
    return "\n".join(lines), first
