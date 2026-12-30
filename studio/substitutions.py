"""Run-local source selection. A substitution changes a fresh Project copy only."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from .hdl import inspect_file
from .i18n import tr
from .project import RTL, resource_paths

LIMIT = 48


def mappings(entries):
    if not isinstance(entries, (list, tuple)) or len(entries) > LIMIT:
        raise ValueError(tr("替代模型须为最多 {0} 条文件对应关系。", LIMIT))
    seen = {}
    for spec in entries:
        if not isinstance(spec, str) or spec.count("=>") != 1 or len(spec) > 4096:
            raise ValueError(tr("请按“原文件.v => 替代模型.v”填写工程相对路径，每条只使用一个 => 。"))
        a, b = (p.strip() for p in spec.split("=>"))
        for name in (a, b):
            p = Path(name)
            if (
                p.anchor
                or p.suffix.lower() not in RTL
                or ".." in p.parts
                or re.search(r'[<>:"|?*\x00-\x1f]', name)
                or any(
                    part.endswith((" ", ".")) or Path(part).is_reserved() or part.lower() == ".verilog-studio"
                    for part in p.parts
                )
            ):
                raise ValueError(tr("仅支持工程内 .v / .sv 相对路径，禁止上级路径和输出目录。  ") + name)
            key = p.as_posix().casefold()
            dest = name != a
            if key in seen and (not dest or not seen[key]):
                raise ValueError(tr("同一原始文件不能指定多次、参与连续替换或替换自身。  ") + name)
            seen[key] = dest
        yield a, b


def substitute(project, entries):
    p = deepcopy(project)
    if p.substitutions:
        raise ValueError(tr("此运行已选择替代模型。请从原始工程配置一次所有替换。"))
    active = p.sources
    used = {}
    exposed = {}
    changed = {}
    banned = {p.path(x): x for x in p.options.excluded}
    for old, new in mappings(entries):
        src, dest = p.path(old), p.path(new)
        for f in (src, dest):
            if (
                not f.is_relative_to(p.root)
                or f.suffix.lower() not in RTL
                or not f.is_file()
                or ".verilog-studio" in [k.lower() for k in f.relative_to(p.root).parts]
            ):
                raise ValueError(tr("文件不存在或不在工程源码目录内。  ") + p.rel(f))
            if f in used and (f == src or not used[f]):
                raise ValueError(tr("多个路径指向同一仿真文件。  ") + p.rel(f))
            used[f] = f != src
        if src not in active:
            raise ValueError(tr("被替换文件不在工程当前编译清单中。  ") + old)
        before = {m.name: m for m in inspect_file(p, src).modules}
        after = {m.name: m for m in inspect_file(p, dest).modules}
        common = sorted(before.keys() & after.keys())
        if not common:
            raise ValueError(tr("未能确认同名模块。请核对宏、路径及模块定义。  {0}  /  {1}", old, new))
        notes = []
        for name in common:
            ports1 = {v.name: v.direction for v in before[name].ports}
            ports2 = {v.name: v.direction for v in after[name].ports}
            if ports1 != ports2:
                notes.append(tr("{0} 的端口名或方向发生变化，需通过编译和展开检查。", name))
        others = sorted(before.keys() - after.keys())
        if others:
            notes.append(tr("文件内以下模块未被替代  ") + "、".join(others))
        exposed.setdefault(dest, set(after)).difference_update(common)
        p.substitutions.append(dict(original=p.rel(src), model=p.rel(dest), modules=common, notes=notes))
        p.warnings.extend(notes)
        changed[src] = dest
        banned[src] = p.rel(src)
        banned.pop(dest, None)
        p.add(dest)
    for item in p.substitutions:
        extra = exposed[p.path(item["model"])]
        if extra:
            note = tr("替代文件另含模块  ") + "、".join(sorted(extra))
            item["notes"].append(note)
            p.warnings.append(note)
            extra.clear()
    p.options.excluded = list(banned.values())
    dests = set(changed.values())
    p.options.order = list(dict.fromkeys(p.rel(changed.get(f, f)) for f in active if f not in dests))
    return p


@dataclass(frozen=True)
class Inputs:
    substitutions: list[str] = field(default_factory=list)
    resources: list[str] = field(default_factory=list)
    auto_models: bool = False
    relax: bool = False

    @property
    def custom(self):
        return bool(self.substitutions or self.resources or self.auto_models or self.relax)

    def validate(self, engine):
        if not isinstance(self.substitutions, list) or not isinstance(self.resources, list):
            raise ValueError(tr("替代模型与数据文件须分别使用字符串列表。"))
        list(mappings(self.substitutions))
        if len(self.resources) > 256 or not all(
            isinstance(s, str) and len(s) <= 4096 for s in self.resources
        ):
            raise ValueError(tr("请检查数据映射，最多 256 条。"))
        resource_paths(self.resources)
        if type(self.auto_models) != bool or type(self.relax) != bool:
            raise ValueError(tr("XSim 选项须为布尔值。"))
        if (self.auto_models or self.relax) and engine != "XSim":
            raise ValueError(tr("自动模型和放宽语言检查只适用于单独的 XSim 运行。"))
        return self

    def apply(self, project, engine):
        self.validate(engine)
        p = substitute(project, self.substitutions) if self.substitutions else deepcopy(project)
        if self.resources:
            p.options.resources = merge_data(p.options.resources, self.resources)
            for source, _ in resource_paths(self.resources):
                f = p.path(source)
                if not f.is_relative_to(p.root) or not f.is_file():
                    raise ValueError(tr("仿真输入文件不存在或位于工程外。  ") + source)
        p.options.xsim_relax |= self.relax
        p.options.validate()
        return p

    def bind(self, project, tools, stop, progress):
        if not self.auto_models:
            return project, None
        from .binding import propose

        plan = propose(project, project.options.top, tools, cancel=stop, progress=progress)
        for review in plan.review:
            progress(tr("待核对    ") + review)
        return plan.apply(project, cancel=stop), plan


def merge_data(old, new):
    """Replace by simulation destination. Conflicting targets in a single list remain errors."""
    merged = {}
    for entries in (old, new):
        for src, dest in resource_paths(entries):
            key = Path(dest).as_posix().casefold()
            merged[key] = src + " => " + dest if src != dest else src
    return list(merged.values())
