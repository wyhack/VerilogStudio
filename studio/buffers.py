"""Map quoted includes into slang's in-memory cache, independent of the Windows ANSI code page."""

from __future__ import annotations

import re
from pathlib import Path

import pyslang as slang

from .i18n import tr
from .storage import read_source

INCLUDE = re.compile(r'(?m)^([ \t]*`include[ \t]+)"([^"\n]+)"')


class Buffers:
    """Names passed to the C++ frontend are ASCII. Editors and diagnostics always use original paths."""

    def __init__(self, includes=(), memory=None, cancel=lambda: False):
        self.manager = slang.SourceManager()
        self.includes = list(dict.fromkeys(Path(d) for d in includes if Path(d).is_dir()))
        self.memory = memory or {}
        self.cancel = cancel
        self.names = {}
        self.origins = {}
        self.files = {}
        self.texts = {}
        self.mapped = {}
        self.missing = {}
        self.size = 0

    def add(self, path, text=None, depth=0):
        path = Path(path).resolve()
        if self.cancel():
            raise InterruptedError
        if path in self.names:
            return self.names[path]
        if depth > 64 or len(self.names) > 10000:
            raise ValueError(tr("头文件的层数或文件数量超过解析上限，请检查引用关系。"))
        if text is None:
            if path in self.memory:
                text = self.memory[path]
            else:
                if path.stat().st_size > 32 * 1024 * 1024:
                    raise ValueError(tr("语义检查单文件限制为 32 MiB，请排除超大文件 {0}。", path.name))
                text = read_source(path)
        self.size += len(text.encode())
        if self.size > 96 * 1024 * 1024:
            raise ValueError(tr("参与静态语义检查的源码超过 96 MiB，请缩小文件集。"))
        suffix = path.suffix.lower()
        name = f"vs_hdl_{len(self.names):05d}" + (
            suffix if suffix in (".v", ".sv", ".vh", ".svh", ".inc") else ".vh"
        )
        self.names[path] = name
        self.origins[name] = path
        self.texts[path] = text

        def resolve(match):
            rel = Path(match[2])
            for parent in (path.parent, *self.includes):
                candidate = parent / rel
                if candidate.is_file() or (self.memory and candidate.resolve() in self.memory):
                    target = self.add(candidate, depth=depth + 1)
                    return match[1] + '"' + target + '"'
            # Keep the diagnostic legible when a missing header name itself is non-ASCII.
            if not match[2].isascii():
                alias = f"vs_missing_{len(self.missing):05d}.vh"
                self.missing[alias] = match[2]
                return match[1] + '"' + alias + '"'
            return match[0]

        mapped = INCLUDE.sub(resolve, text) if "`include" in text else text
        self.mapped[path] = mapped
        self.files[path] = self.manager.assignText(name, mapped)
        return name

    def path(self, buffer):
        name = Path(str(self.manager.getFullPath(buffer)))
        if str(name) == ".":
            return None
        return self.origins.get(name.name) or name.resolve()

    def message(self, reason):
        if "vs_missing_" in reason:
            for key, name in self.missing.items():
                reason = reason.replace(key, name)
        return reason

    def options(self, defines=()):
        pre = slang.parsing.PreprocessorOptions()
        pre.predefines = list(defines)
        # Ordinary quoted includes were already resolved above. Retain usable search paths for macro includes.
        pre.additionalIncludePaths = [str(d) for d in self.includes if str(d).isascii()]
        pre.maxIncludeDepth = 64
        opts = slang.Bag()
        opts.preprocessorOptions = pre
        return opts
