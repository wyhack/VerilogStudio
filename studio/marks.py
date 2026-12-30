"""Wave bookmarks always refer to absolute femtoseconds, independent of display precision."""

from __future__ import annotations

from dataclasses import dataclass

from .i18n import display_label, tr

TAGS = (tr("关注"), tr("异常"), tr("已确认"), tr("参考"))
LIMIT = 256


@dataclass(frozen=True)
class Mark:
    label: str
    a: int
    b: int | None = None
    signal: str = ""
    tag: str = TAGS[0]

    def check(self):
        for value in (self.a,) if self.b is None else (self.a, self.b):
            if type(value) is not int or not 0 <= value <= 10**40:
                raise ValueError(tr("书签时间必须为非负整数飞秒。"))
        if (
            not isinstance(self.label, str)
            or not 1 <= len(self.label.strip()) <= 160
            or not isinstance(self.signal, str)
            or len(self.signal) > 4096
            or self.tag not in TAGS
            or any(ord(ch) < 32 or 0xD800 <= ord(ch) <= 0xDFFF for ch in self.label + self.signal)
        ):
            raise ValueError(tr("波形书签内容无效。请填写 1～160 个字的单行备注并选择类型。"))
        return self

    @property
    def start(self):
        return self.a if self.b is None else min(self.a, self.b)

    @property
    def end(self):
        return self.a if self.b is None else max(self.a, self.b)

    def available(self, t):
        return (
            self.start >= t.begin * t.ticks_fs
            and self.end <= t.end * t.ticks_fs
            and self.start % t.ticks_fs == self.end % t.ticks_fs == 0
        )

    def times(self, t):
        if not self.available(t):
            raise ValueError(tr("书签超出当前载入范围，或无法精确对齐时间步长。请选择完整波形或其他区间。"))
        return self.a // t.ticks_fs, self.b // t.ticks_fs if self.b is not None else None


def decode(source):
    if not isinstance(source, list) or len(source) > LIMIT:
        raise ValueError(tr("波形书签无效或超过 {0} 条。", LIMIT))
    marks = []
    for item in source:
        if not isinstance(item, dict):
            raise ValueError(tr("波形书签格式无效。"))
        try:
            fields = dict(item)
            if isinstance(fields.get("tag"), str):
                fields["tag"] = display_label(fields["tag"])
            marks.append(Mark(**fields).check())
        except TypeError as exc:
            raise ValueError(tr("书签字段不正确。")) from exc
    return sorted(marks, key=lambda x: x.start)
