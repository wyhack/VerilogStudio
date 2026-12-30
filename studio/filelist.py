"""A deliberately declarative Verilog file-list reader. Never dispatch a shell or load a plugin."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .i18n import tr
from .project import FILELISTS, HEADERS, IDENTIFIER, MAX_FILES, RTL, Options, norm
from .storage import decode, digest


def _tokens(text: str):
    """Recognize Windows paths, quoted spaces and comments. A Verilog literal's apostrophe is data."""
    n = 0
    line = 1
    while n < len(text):
        if text[n].isspace():
            line += int(text[n] == "\n")
            n += 1
            continue
        if text[n] == "#" or text.startswith("//", n):
            n = text.find("\n", n)
            if n < 0:
                break
            continue
        if text.startswith("/*", n):
            stop = text.find("*/", n + 2)
            if stop < 0:
                raise ValueError(tr("第 {0} 行，块注释未结束。", line))
            line += text.count("\n", n, stop)
            n = stop + 2
            continue
        if text.startswith("\\\n", n):
            line += 1
            n += 2
            continue
        word = []
        while n < len(text) and not text[n].isspace():
            if text[n] == '"':
                stop = text.find('"', n + 1)
                if stop < 0 or "\n" in text[n:stop]:
                    raise ValueError(tr("第 {0} 行，双引号未结束。", line))
                keep = "=" in word
                word.append(text[n : stop + 1] if keep else text[n + 1 : stop])
                n = stop + 1
            else:
                word.append(text[n])
                n += 1
        if word:
            yield line, "".join(word)


class FileList:
    def __init__(self, source):
        self.source = source.resolve()
        self.root = self.source.parent
        self.options = Options(isolate_tests=False)
        self.files = []
        self.stamps = {}
        self.stack = []
        self.errors = []
        self.warnings = []
        self.seen = set()
        self.defines = {}
        self.bytes = 0
        self.count = 0

    def add_file(self, path):
        if path not in self.seen:
            if len(self.files) >= MAX_FILES:
                raise ValueError(tr("编译清单文件过多，请拆分工程。"))
            self.seen.add(path)
            self.files.append(path)
            return True
        return False

    def read(self):
        self.visit(self.source, self.root)
        if not self.options.order:
            self.errors.append(tr("清单中没有找到有效的 .v 或 .sv 源文件。"))
        if self.errors:
            suffix = tr("\n还有 {0} 项", len(self.errors) - 20) if len(self.errors) > 20 else ""
            raise ValueError(
                tr("编译清单尚未导入，请检查以下项目。\n") + "\n".join(self.errors[:20]) + suffix
            )
        self.options.defines = list(self.defines.values())
        self.options.validate()
        return self

    def visit(self, path, base):
        if path in self.stack:
            raise ValueError(tr("出现嵌套循环  ") + " → ".join(p.name for p in self.stack + [path]))
        if len(self.stack) >= 24 or len(self.stamps) >= 256:
            raise ValueError(tr("嵌套清单过多或层次过深。"))
        if path in self.stamps:
            self.warnings.append(tr("同一清单只展开一次  {0}", norm(path, self.root)))
            return
        self.bytes += path.stat().st_size
        if self.bytes > 4 * 1024 * 1024:
            raise ValueError(tr("所有清单的总大小上限为 4 MiB。"))
        raw = path.read_bytes()
        self.add_file(path)
        self.stamps[path] = digest(raw)
        self.stack.append(path)
        try:
            self.parse(path, base, decode(raw)[0].replace("\r\n", "\n").replace("\r", "\n"))
        finally:
            self.stack.pop()

    def parse(self, path, base, text):
        stream = iter(_tokens(text))
        for n, token in stream:
            self.count += 1
            if self.count > 40000:
                raise ValueError(tr("清单指令超过 40,000 项。"))
            where = tr("{0} 第 {1} 行", norm(path, self.root), n)

            def operand(token=token):
                item = next(stream, None)
                if item is None or item[1].startswith(("-", "+")):
                    raise ValueError(tr("{0} 后缺少参数", token))
                return item[1]

            def location(value):
                if (
                    not value
                    or re.search(r"[\x00\r\n*?<>|`]", value)
                    or re.search(r"\$(?:\{|\(|\w)|%\w+%", value)
                    or value.startswith(("\\\\", "//"))
                ):
                    raise ValueError(tr("请使用明确的本地文件或路径  {0}", value))
                return (base / value).resolve()

            def include(value):
                p = location(value)
                if not p.is_dir():
                    raise ValueError(tr("包含目录不存在  {0}", value))
                key = norm(p, self.root)
                if key not in self.options.includes:
                    self.options.includes.append(key)

            def define(raw, where=where):
                key = raw.partition("=")[0]
                if not IDENTIFIER.fullmatch(key):
                    raise ValueError(tr("非法宏名  {0}", key))
                if key in self.defines and self.defines[key] != raw:
                    self.warnings.append(tr("{0}  宏 {1} 重复定义，使用最后一项。", where, key))
                self.defines[key] = raw

            try:
                if token in ("-f", "-F"):
                    child = location(operand())
                    if child.suffix.lower() not in FILELISTS or not child.is_file():
                        raise ValueError(tr("找不到可用的嵌套编译清单  {0}", child))
                    self.visit(child, child.parent if token == "-F" else base)
                elif token.startswith("+incdir+"):
                    for v in token[8:].split("+"):
                        include(v)
                elif token.startswith("+define+"):
                    for v in token[8:].split("+"):
                        define(v)
                elif token.startswith("-I"):
                    include(token[2:] or operand())
                elif token.startswith("-D"):
                    define(token[2:] or operand())
                elif token in ("-g2005", "-g2005-sv", "-g2012", "-sv"):
                    self.options.language = "2012" if token == "-sv" else token[2:]
                elif token == "-s":
                    name = operand()
                    if not IDENTIFIER.fullmatch(name) or (self.options.top and self.options.top != name):
                        raise ValueError(tr("请指定单个合法顶层模块，多个顶层请在批量回归中选择。"))
                    self.options.top = name
                else:
                    if token == "-v":
                        token = operand()
                    if token.startswith(("-", "+")):
                        raise ValueError(tr("暂不支持的编译选项  {0}", token))
                    file = location(token)
                    if file.suffix.lower() not in RTL | HEADERS:
                        raise ValueError(tr("需要 Verilog 源或头文件  {0}", token))
                    if not file.is_file():
                        raise ValueError(tr("文件缺失  {0}", token))
                    if self.add_file(file):
                        if file.suffix.lower() in RTL:
                            self.options.order.append(norm(file, self.root))
                        else:
                            self.warnings.append(
                                tr("{0}  {1} 作为头文件，经 include 引用。", where, file.name)
                            )
                    else:
                        self.warnings.append(tr("{0}  文件已列入，忽略重复项  {1}", where, token))
            except (ValueError, OSError) as exc:
                self.errors.append(f"{where}  {exc}")


def export_text(project, destination, top=""):
    """Export active compile units, explicit defines and include paths. Do not copy source files."""
    destination = destination.resolve()
    if (
        destination.suffix.lower() not in FILELISTS
        or destination in project.files
        or destination in project.manifests
    ):
        raise ValueError(tr("请选用新的 .f 或 .flist 文件名，保留当前工程清单。"))

    def path_text(p):
        try:
            raw = Path(os.path.relpath(p, destination.parent)).as_posix()
        except ValueError:
            raw = p.as_posix()
        if any(v in raw for v in ('"', "\r", "\n", "`")) or re.search(r"\$(?:\{|\(|\w)|%\w+%", raw):
            raise ValueError(tr("清单不能表示该路径  ") + raw)
        if raw.startswith(("-", "+")):
            raw = "./" + raw
        return '"' + raw + '"'

    project.options.validate()
    if not project.sources:
        raise ValueError(tr("没有参与编译的源文件。"))
    lines = [tr("# Verilog Studio  ·  编译清单，路径相对于本文件"), "-g" + project.options.language]
    if top:
        if not IDENTIFIER.fullmatch(top):
            raise ValueError(tr("仿真顶层名无效。"))
        lines.append("-s " + top)
    for value in project.options.defines:
        if value.count('"') % 2 or (any(c.isspace() for c in value) and '"' not in value):
            raise ValueError(tr("请先将含空白字符的复杂宏移入配置头文件。"))
        lines.append("-D" + value)
    for folder in project.includes:
        if folder.is_dir():
            lines.append("-I " + path_text(folder))
        else:
            raise ValueError(tr("找不到包含目录  ") + str(folder))
    lines.extend(path_text(p) for p in project.sources)
    return "\n".join(lines) + "\n"
