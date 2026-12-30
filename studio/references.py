"""Find module, port and parameter uses without mistaking comment or string text for code."""

from __future__ import annotations

import re

from .hdl import Index, inspect_file, qt_column, syntax_tree
from .i18n import tr
from .storage import read_source
from .vhdl import clear as clear_vhdl


def references(index, memory, path, row, column, word, cancel=lambda: False):
    from pyslang.parsing import TokenKind
    from pyslang.syntax import SyntaxKind

    # Make an overlay so edits made just before Shift+F12 are already visible.
    idx = Index(index.project)
    idx.files = dict(index.files)
    for p, text in memory.items():
        if cancel():
            return
        if p in idx.files:
            idx.files[p] = inspect_file(idx.project, p, text)
    idx.rebuild()
    parent = idx.at(path, row)
    link = parent.link_at(word, row, column) if parent else None
    if link:
        owner = idx.unit(link.module)
        module_target = link.role == tr("例化")
    elif parent and parent.lookup(word):
        owner = parent
        module_target = parent.name.casefold() == word.casefold() if parent.vhdl else parent.name == word
    elif idx.unit(word):
        owner = idx.unit(word)
        module_target = True
    else:
        owner = parent
        module_target = False
    if not owner:
        raise ValueError(tr("未找到对应模块，请刷新工程，或使用工程文本搜索。"))

    hits = {}
    sources = {}

    def lines(p):
        if p not in sources:
            text = memory.get(p)
            if text is None:
                text = read_source(p)
            sources[p] = text.split("\n")
        return sources[p]

    def add(p, n, col, label):
        if n < 1 or n > len(lines(p)):
            return
        code = lines(p)[n - 1].strip()
        hits.setdefault(p, []).append((n, col, f"{label}  {code[:255]}"))

    if owner.vhdl:
        symbol = word.casefold()
        code = clear_vhdl("\n".join(lines(owner.path)))
        pattern = re.compile(r"(?<![\w])" + re.escape(word) + r"(?![\w])", re.I)
        for n, line in enumerate(code.splitlines(), 1):
            if cancel():
                return
            if not owner.line <= n <= owner.last:
                continue
            for match in pattern.finditer(line):
                if module_target and n != owner.line:
                    continue
                col = len(lines(owner.path)[n - 1][: match.start()].encode("utf-16-le")) // 2 + 1
                add(owner.path, n, col, tr("VHDL 声明") if n == owner.lookup(word) else tr("VHDL 引用"))
        for mod in idx.modules.values():
            if cancel():
                return
            for entry in mod.links:
                if (
                    idx.unit(entry.module) is owner
                    and entry.name.casefold() == symbol
                    and (entry.role == tr("例化")) == module_target
                ):
                    add(mod.path, entry.line, entry.column, entry.role)
        for values in hits.values():
            values.sort()
        return hits, sum(map(len, hits.values())), 0

    buffers, tree = syntax_tree(
        owner.path, "\n".join(lines(owner.path)), idx.project.includes, idx.project.options.defines
    )
    sm = buffers.manager

    def scan(mod):
        if mod.header.name.valueText != owner.name:
            return

        def identifier(token):
            if token.valueText != word or token.isMissing:
                return
            loc = token.location
            if sm.isIncludedFileLoc(loc) or sm.isMacroLoc(loc):
                return
            n = sm.getLineNumber(loc)
            if n <= 0 or n > len(lines(owner.path)):
                return
            col = qt_column(lines(owner.path)[n - 1], sm.getColumnNumber(loc))
            if module_target:
                if loc == mod.header.name.location:
                    add(owner.path, n, col, tr("模块"))
                return
            formal = owner.link_at(word, n, col)
            if formal and not formal.implicit:
                return
            role = tr("声明") if n == owner.symbols.get(word) else tr("引用")
            add(owner.path, n, col, role)

        mod.visit(lookup_table={TokenKind.Identifier: identifier})

    tree.root.visit(lookup_table={SyntaxKind.ModuleDeclaration: scan})
    # A parent-side .port or .PARAMETER belongs to the child, not to a same-named local net.
    for mod in idx.modules.values():
        if cancel():
            return
        for entry in mod.links:
            if entry.module != owner.name or entry.name != word:
                continue
            if (entry.role == tr("例化")) == module_target:
                add(mod.path, entry.line, entry.column, entry.role)
    for values in hits.values():
        values.sort()
    return hits, sum(map(len, hits.values())), 0
