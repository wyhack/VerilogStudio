"""Surgical instance formatting verified against the unpreprocessed token stream."""

from dataclasses import dataclass
from pathlib import Path

import pyslang as slang

from .hdl import parts, syntax_tree
from .i18n import tr


@dataclass(frozen=True)
class Edit:
    start: int
    end: int
    before: str
    after: str
    count: int


def tokens(source):
    from pyslang.parsing import Lexer, TokenKind, TriviaKind

    manager = slang.SourceManager()
    allocator = slang.BumpAllocator()
    errors = slang.Diagnostics()
    buf = manager.assignText(source)
    lexer = Lexer(buf, allocator, errors, manager)
    sequence = []
    while True:
        token = lexer.lex()
        for trivia in token.trivia:
            if trivia.kind in (TriviaKind.LineComment, TriviaKind.BlockComment):
                sequence.append((str(trivia.kind), trivia.getRawText().rstrip()))
        if token.kind == TokenKind.EndOfFile:
            break
        sequence.append((str(token.kind), token.rawText))
    if len(errors):
        raise ValueError(tr("词法分析出现异常，已保留原文。"))
    return sequence


def _rows(raw, node, items, indent, parameter):
    from pyslang.syntax import SyntaxKind as K

    connections = list(parts(items))
    rows = []
    end = node.openParen.location.offset + 1
    for item in connections:
        expected = K.NamedParamAssignment if parameter else K.NamedPortConnection
        if (
            item.kind != expected
            or not item.openParen
            or item.openParen.isMissing
            or item.closeParen.isMissing
        ):
            raise ValueError(tr("仅整理完整的具名连接，位置连接、通配符与隐式端口保持原样。"))
        name = item.name.rawText
        value = raw[item.openParen.location.offset + 1 : item.closeParen.location.offset].decode()
        if "\n" in value or name.startswith("\\"):
            raise ValueError(tr("跨行表达式和转义名称需要人工确认。"))
        prefix = raw[end : item.dot.location.offset].decode()
        rows.append((prefix, name, value.strip()))
        end = item.closeParen.location.offset + 1
    if not rows:
        return []
    n = max(len(name) for _, name, _ in rows)
    w = max(len(val) for _, _, val in rows)
    out = []

    def comments(prefix):
        for i, line in enumerate(prefix.split("\n")):
            text = line.strip().lstrip(",").strip()
            if not text:
                continue
            if not text.startswith("//"):
                raise ValueError(tr("连接之间存在特殊语句，保留原格式。"))
            if i == 0 and out and not out[-1].lstrip().startswith("//"):
                out[-1] = out[-1].ljust(len(indent) + n + w + 7) + text
            else:
                out.append(indent + text)

    for i, (prefix, name, val) in enumerate(rows):
        comments(prefix)
        value = "(" + val.ljust(w) + ")" if val else "()"
        out.append(indent + "." + name.ljust(n) + " " + value + ("," if i + 1 < len(rows) else ""))
    comments(raw[end : node.closeParen.location.offset].decode())
    return out


def format_instance(text, line, path=Path("format.v"), includes=(), defines=()):
    from pyslang.syntax import SyntaxKind as K

    buffers, syntax = syntax_tree(path, text, includes, defines)
    sm = buffers.manager
    raw = buffers.mapped[path.resolve()].encode("utf-8")
    matches = []

    def collect(node):
        first, last = node.type.location, node.semi.location
        if sm.isIncludedFileLoc(first) or sm.isMacroLoc(first) or sm.isMacroLoc(last):
            return
        if sm.getLineNumber(first) <= line <= sm.getLineNumber(last):
            matches.append(node)

    syntax.root.visit(lookup_table={K.HierarchyInstantiation: collect})
    if len(matches) != 1:
        raise ValueError(tr("请把光标放到单个具名模块例化的任一行。"))
    node = matches[0]
    instances = list(parts(node.instances))
    if len(instances) != 1 or not instances[0].decl or node.semi.isMissing:
        raise ValueError(tr("请分别处理多实例语句或不完整的例化。"))
    inst = instances[0]
    start_token = node.type.location.offset
    start = raw.rfind(b"\n", 0, start_token) + 1
    end = node.semi.location.offset + 1
    before = raw[start:end].decode()
    leading = raw[start:start_token].decode()
    if leading.strip() or "`" in before or "/*" in before:
        raise ValueError(tr("同一行含其他语句、宏或块注释，无法安全排版。"))
    indent = " " * max(4, len(leading.expandtabs(4)))
    mod = node.type.rawText
    name = inst.decl.name.rawText
    if node.parameters:
        formatted = [indent + mod + "#("]
        formatted += _rows(raw, node.parameters, node.parameters.parameters, indent + "    ", True)
        formatted += [indent + ")", indent + name + "("]
    else:
        formatted = [indent + mod + " " + name + "("]
    formatted += _rows(raw, inst, inst.connections, indent + "    ", False)
    formatted.append(indent + ");")
    after = "\n".join(formatted)
    original_tokens = tokens(before)
    if tokens(after) != original_tokens:
        raise ValueError(tr("格式化会改变代码符号或注释，已保留原文。"))
    # A rewritten include line may have a different byte count. Select only verbatim original text.
    before_lines = raw[:start].count(b"\n")
    prefix = "\n".join(text.split("\n", before_lines)[:before_lines])
    if before_lines:
        prefix += "\n"
    if not text.startswith(before, len(prefix)):
        raise ValueError(tr("例化与原文位置不一致，已保留原文。"))
    pos = len(prefix.encode("utf-16-le")) // 2
    return Edit(pos, pos + len(before.encode("utf-16-le")) // 2, before, after, len(original_tokens))
