"""Review simple set_property/get_ports forms statically. Never source a Tcl file."""

import ast
import operator
import re
from collections import defaultdict
from pathlib import Path

from .hdl import Issue, Module
from .i18n import tr

OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.floordiv,
    ast.FloorDiv: operator.floordiv,
}


def constant(s, defs):
    def resolve(node):
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name) and node.id in defs:
            return defs[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            return OPERATORS[type(node.op)](resolve(node.left), resolve(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -resolve(node.operand)
        raise ValueError

    if len(s) > 150:
        raise ValueError
    try:
        return resolve(ast.parse(s.strip(), mode="eval").body)
    except (RecursionError, ArithmeticError, SyntaxError) as exc:
        raise ValueError from exc


def ports_for(mod: Module):
    expected, unresolved, params = {}, {}, {}
    for key, value in mod.parameters.items():
        try:
            params[key] = constant(value, params)
        except ValueError:
            pass
    for port in mod.ports:
        if not port.width and not port.unpacked:
            expected[port.name] = port
            continue
        m = re.fullmatch(r"\[([^:\]]+):([^:\]]+)\]", port.width)
        try:
            if not m or port.unpacked:
                raise ValueError
            a, b = constant(m[1], params), constant(m[2], params)
            if abs(a - b) > 16383:
                raise ValueError
            for bit in range(min(a, b), max(a, b) + 1):
                expected[f"{port.name}[{bit}]"] = port
        except ValueError:
            unresolved[port.name] = port
    return expected, unresolved


GET = re.compile(r"\[\s*get_ports\s+(?:-quiet\s+)?(?:\{([^}]+)\}|\"([^\"]+)\"|([^\s\]]+(?:\])?))\s*\]", re.I)
PROP = re.compile(r"\b(PACKAGE_PIN|IOSTANDARD|LOC)\s+(?:\{([^{}]+)\}|\"([^\"]+)\"|([^\s{}]+))", re.I)


def review(mod: Module, inputs: dict[Path, str]):
    expected, unresolved = ports_for(mod)
    issues, pins, found = [], {}, defaultdict(dict)

    def warn(p, n, msg, level=tr("警告")):
        issues.append(Issue(level, p, n, msg, source="XDC"))

    for name, p in unresolved.items():
        warn(mod.path, p.line, tr("{0} 维数依赖表达式或数组，需人工核对各位约束。", name), tr("提示"))
    for path, text in inputs.items():
        joined = ""
        first = 1
        for n, raw in enumerate(text.splitlines(), 1):
            if not joined:
                first = n
            joined += raw.strip()
            if joined.endswith("\\"):
                joined = joined[:-1] + " "
                continue
            line, joined = joined, ""
            if not line or line.startswith("#") or not re.match(r"set_property\b", line, re.I):
                continue
            line = re.split(r";\s*#", line, 1)[0]
            if not re.search(r"\b(?:PACKAGE_PIN|IOSTANDARD|LOC)\b", line, re.I):
                continue
            g = GET.search(line)
            if not g or ";" in line or "$" in line or len(GET.findall(line)) != 1:
                warn(path, first, tr("复杂 Tcl 表达式未展开，请在 Vivado 中复核此行。"), tr("提示"))
                continue
            names = next(s for s in g.groups() if s).replace("\\", "").split()
            props = list(PROP.finditer(line[: g.start()]))
            if not props:
                warn(path, first, tr("未解析管脚属性，请复核语句。"), tr("提示"))
            for raw_name in names:
                if raw_name.endswith("[*]"):
                    names_found = [x for x in expected if x.startswith(raw_name[:-2])]
                elif "*" in raw_name or "?" in raw_name:
                    warn(path, first, tr("未展开通配符 {0}，请复核。", raw_name), tr("提示"))
                    continue
                else:
                    names_found = [raw_name]
                if not names_found:
                    warn(path, first, tr("{0} 没有匹配任何端口。", raw_name))
                for name in names_found:
                    if name not in expected and name.split("[")[0] not in unresolved:
                        warn(path, first, tr("顶层 {0} 中未找到端口 {1}。", mod.name, name))
                    for m in props:
                        kind = "IOSTANDARD" if m[1].upper() == "IOSTANDARD" else "PACKAGE_PIN"
                        value = next(v for v in m.groups()[1:] if v).upper()
                        old = found[name].get(kind)
                        if old:
                            mode = tr("重复设置") if old == value else tr("约束冲突")
                            warn(
                                path,
                                first,
                                f"{name} {mode} {kind}，{old} / {value}。",
                                tr("警告") if old == value else tr("错误"),
                            )
                        found[name][kind] = value
                        if kind == "PACKAGE_PIN":
                            if value in pins and pins[value] != name:
                                warn(
                                    path,
                                    first,
                                    tr("管脚 {0} 同时绑定到 {1} 和 {2}。", value, pins[value], name),
                                    tr("错误"),
                                )
                            pins[value] = name
    for name, port in expected.items():
        missing = [kind for kind in ("PACKAGE_PIN", "IOSTANDARD") if kind not in found[name]]
        if missing:
            warn(mod.path, port.line, tr("{0} 缺少 {1}。", name, "、".join(missing)))
    return found, issues
