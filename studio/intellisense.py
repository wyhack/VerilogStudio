"""Conservative completion for partly typed named Verilog bindings, using the local project index."""

from __future__ import annotations

import re

# Avoid interpreting dots or parentheses inside strings, escaped names, or comments.
_LEXEME = re.compile(
    r'//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|"(?:\\[\s\S]|[^"\\])*(?:"|\Z)|'
    r"\\\S+|[a-zA-Z_][a-zA-Z_0-9$]*|\S"
)
_IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z_0-9$]*")
_FIELD = re.compile(r"\.[ \t]*([a-zA-Z_][a-zA-Z_0-9$]*)?\Z")
_LIMIT = 65536
_PAIRS = {")": "(", "]": "[", "}": "{"}


def _context(before, after):
    """Find the surrounding instance while a binding is incomplete or being edited."""
    field = _FIELD.search(before)
    if not field:
        return
    start = field.start()
    tokens, stack, pairs = [], [], {}
    dot = opening = None
    for hit in _LEXEME.finditer(before + after):
        token = hit[0]
        if token.startswith(("//", "/*")):
            continue
        i = len(tokens)
        if hit.start() == start:
            if token != "." or not stack or tokens[stack[-1]] != "(":
                return
            if tokens[-1] not in ("(", ","):
                return
            dot, opening = i, stack[-1]
        tokens.append(token)
        if token in ("(", "[", "{"):
            stack.append(i)
        elif token in _PAIRS:
            if stack and tokens[stack[-1]] == _PAIRS[token]:
                left = stack.pop()
                pairs[left] = i
                pairs[i] = left
                if left == opening:
                    break
            elif dot is not None:
                return
        elif token == ";":
            if dot is not None:
                break
            stack.clear()
    if dot is None or not opening:
        return
    # A parameter override can include nested calls, concatenations and selects.
    cursor = opening - 1
    parameter = tokens[cursor] == "#"
    if parameter:
        cursor -= 1
    else:
        while cursor >= 0:
            while cursor >= 0 and tokens[cursor] == "]":
                cursor = pairs.get(cursor, 0) - 1
            if cursor < 1 or not _IDENTIFIER.fullmatch(tokens[cursor]):
                return
            cursor -= 1
            if tokens[cursor] != ",":
                break
            # Later instance in a comma-separated declaration.
            if cursor < 1 or tokens[cursor - 1] != ")":
                return
            cursor = pairs.get(cursor - 1, 0) - 1
        if cursor >= 0 and tokens[cursor] == ")":
            cursor = pairs.get(cursor, 0) - 1
            if cursor < 1 or tokens[cursor] != "#":
                return
            cursor -= 1
    if cursor < 0 or not _IDENTIFIER.fullmatch(tokens[cursor]):
        return
    if cursor > 0 and tokens[cursor - 1] in ("module", "interface", "task", "function", "class", ".", "`"):
        return
    bound = set()
    at = opening + 1
    while at < len(tokens):
        word = tokens[at]
        if word in ("(", "[", "{"):
            at = pairs.get(at, len(tokens)) + 1
            continue
        if word in (")", ";"):
            break
        if word == "." and at != dot and at + 1 < len(tokens) and tokens[at - 1] in ("(", ","):
            bound.add(tokens[at + 1])
        at += 1
    # When completing the name of an existing port keep its parentheses, whitespace and expression.
    has_args = bool(re.match(r"[a-zA-Z_0-9$]*\s*\(", after))
    return tokens[cursor], parameter, bound, has_args


def describe_port(port):
    # The SystemVerilog parser may include both signedness and dimensions in the type.
    dtype = " ".join(port.dtype.split())
    width = port.width
    if width and "".join(dtype.split()).endswith("".join(width.split())):
        width = ""
    sign = "signed" if port.signed and not re.search(r"\bsigned\b", dtype) else ""
    return " ".join(s for s in (port.direction, dtype, sign, width, port.name, port.unpacked) if s)


def named_fields(index, before, after):
    """Return no proposal for ambiguous syntax. Never create a signal connection automatically."""
    if not index:
        return
    match = _context(before[-_LIMIT:], after[:_LIMIT])
    if not match:
        return
    name, parameter, connected, has_args = match
    module = index.unit(name)
    if module is None:
        return
    if parameter:
        definitions = [
            (k, ("parameter " + k + (" = " + str(v) if v else ""))) for k, v in module.parameters.items()
        ]
    else:
        definitions = [(p.name, describe_port(p)) for p in module.ports]
    choices = []
    width = 0
    if module.vhdl:
        connected = {v.casefold() for v in connected}
    for key, label in definitions:
        if not _IDENTIFIER.fullmatch(key):
            continue
        width = max(width, len(key))
        if (key.casefold() if module.vhdl else key) not in connected:
            choices.append([key, " ".join(label.split())[:280]])
            if len(choices) >= 4096:
                break
    return dict(
        module=module.name, parameter=parameter, items=choices, hasArgs=has_args, pad=min(width + 1, 48)
    )


def at_cursor(editor, index, offset):
    if not editor.hdl or not index:
        return
    from PyQt5.QtGui import QTextCursor

    doc = editor.document()
    size = doc.characterCount() - 1
    if type(offset) is not int or not 1 <= offset <= size:
        return
    cur = QTextCursor(doc)
    cur.setPosition(max(0, offset - _LIMIT))
    cur.setPosition(offset, QTextCursor.KeepAnchor)
    before = cur.selectedText().replace("\u2029", "\n")
    if not _FIELD.search(before):
        return
    cur.setPosition(offset)
    cur.setPosition(min(size, offset + _LIMIT), QTextCursor.KeepAnchor)
    after = cur.selectedText().replace("\u2029", "\n")
    return named_fields(index, before, after)
