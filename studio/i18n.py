"""Process-wide display language, fixed before the first application window is built."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_active = "zh"


def language() -> str:
    return _active


def english() -> bool:
    return _active == "en"


def preferred(home: Path) -> str:
    try:
        value = (home / "language.txt").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return "zh"
    return value if value in ("zh", "en") else "zh"


def choose(home: Path, lang: str) -> None:
    if lang not in ("zh", "en"):
        raise ValueError("Unsupported display language")
    from .storage import atomic_write

    atomic_write(home / "language.txt", lang.encode("ascii"))


def configure(lang: str):
    """Configure a new process, before importing modules with localized menu definitions."""
    global _active
    if lang not in ("zh", "en"):
        raise ValueError("Unsupported display language")
    _active = lang


@lru_cache(maxsize=1)
def catalog():
    from .english import MESSAGES

    return MESSAGES


def tr(message: str, *args) -> str:
    """Only application-authored templates enter the catalog. Substitutions remain intact."""
    if _active == "en":
        message = catalog().get(message, message)
    return message.format(*args) if args else message


def html_language() -> str:
    return "en" if english() else "zh-CN"


@lru_cache(maxsize=1)
def _storage_names():
    # Format v1 stores some labels in Chinese. Keep those bytes compatible with
    # older versions. This table applies only to enumerations, never user text.
    labels = (
        "关注",
        "异常",
        "已确认",
        "参考",
        "错误",
        "警告",
        "规范",
        "提示",
        "索引",
        "编码规范",
        "驱动检查",
        "语法",
        "语义检查",
        "仿真依赖",
        "RTL 跨域检查",
        "严重",
        "重要",
        "建议",
        "保存前",
        "合并前",
        "另存前",
    )
    return {catalog()[key]: key for key in labels}


def stored_label(label: str) -> str:
    if not label or not label.isascii():
        return label
    return _storage_names().get(label, label)


def display_label(label: str) -> str:
    return tr(stored_label(label))
