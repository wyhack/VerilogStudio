"""Optional streaming VCD reader. Python owns the file, byte limits and cancellation."""

from __future__ import annotations

import ctypes as ct
import os
import sys
from array import array
from functools import lru_cache

from . import ROOT
from .i18n import tr

MIN_BYTES = 1024 * 1024
CHUNK = 256 * 1024
MAX_TICK = (1 << 64) - 1
MORE, END_OF_WINDOW, TRUNCATED = 0, 1, 2


@lru_cache(maxsize=1)
def library():
    if os.name != "nt" or ct.sizeof(ct.c_void_p) != 8:
        return None
    path = (ROOT if getattr(sys, "frozen", False) else ROOT / "build") / "native" / "vs_wave.dll"
    try:
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            return None
        api = ct.CDLL(str(path))
        ptr, data, size, tick = ct.c_void_p, ct.c_char_p, ct.c_size_t, ct.c_uint64
        pointer = ct.POINTER
        for symbol, args, result in (
            ("abi", [], ct.c_uint32),
            ("new", [data, size, size, tick, tick, tick, tick, ct.c_int], ptr),
            ("feed", [ptr, data, size, ct.c_int], ct.c_int),
            ("summary", [ptr, pointer(tick)], ct.c_int),
            ("track", [ptr, size, pointer(ptr), pointer(size), pointer(ptr), pointer(size)], ct.c_int),
            ("release", [ptr, size], None),
            ("delete", [ptr], None),
        ):
            func = getattr(api, "vs_wave_" + symbol)
            func.argtypes = args
            func.restype = result
        return api if api.vs_wave_abi() == 1 else None
    except (AttributeError, OSError, RuntimeError):
        return None


def _feed(api, handle, cat, cancel, progress):
    percent = -1
    with cat.file.open("rb") as stream:
        stream.seek(cat.offset)
        remaining = cat.size - cat.offset
        while True:
            if cancel():
                raise InterruptedError
            part = stream.read(min(CHUNK, remaining))
            if not part and remaining:
                return None
            remaining -= len(part)
            if progress:
                value = min(99, stream.tell() * 100 // max(cat.size, 1))
                if value != percent:
                    progress(value)
                    percent = value
            status = api.vs_wave_feed(handle, part, len(part), not remaining)
            if status != MORE or not remaining:
                return status


def _samples(api, handle, index, event_limit, byte_limit):
    times, values = ct.c_void_p(), ct.c_void_p()
    count, length = ct.c_size_t(), ct.c_size_t()
    if not api.vs_wave_track(
        handle, index, ct.byref(times), ct.byref(count), ct.byref(values), ct.byref(length)
    ):
        raise ValueError(tr("波形读取组件返回了不一致的数据。"))
    n, size = count.value, length.value
    if n > event_limit or size > byte_limit + n:
        raise ValueError(tr("波形读取组件返回了不一致的数据。"))
    stamps = array("Q")
    if not n and not size:
        return stamps, []
    if not times.value or not values.value or not n or not size:
        raise ValueError(tr("波形读取组件返回了不一致的数据。"))
    # Copy both spans while the scanner owns them. Never return borrowed pointers.
    stamps.frombytes(ct.string_at(times, n * 8))
    texts = ct.string_at(values, size).decode("utf-8", "replace").split("\n")
    if len(texts) != n:
        raise ValueError(tr("波形读取组件返回了不一致的数据。"))
    return stamps, texts


def read(cat, tracks, first, last, max_events, max_payload, cancel, progress=None, *, whole=False):
    """Return (last tick, kept events, status). Return None to use the portable parser."""
    if (
        cat.size < MIN_BYTES
        or not tracks
        or type(max_events) is not int
        or not 0 < max_events <= 3_000_000
        or type(max_payload) is not int
        or not 0 < max_payload <= 256 * 1024 * 1024
        or not 0 <= cat.offset <= cat.size
        or any(not code or len(code) > 256 or b"\n" in code for code in tracks)
    ):
        return None
    api = library()
    if not api:
        return None
    if cancel():
        raise InterruptedError
    packed = b"\n".join(tracks) + b"\n"
    handle = api.vs_wave_new(
        packed,
        len(packed),
        len(tracks),
        first,
        MAX_TICK if last is None else last,
        max_events,
        max_payload,
        whole,
    )
    if not handle:
        return None
    try:
        status = _feed(api, handle, cat, cancel, progress)
        if cancel():
            raise InterruptedError
        if status == 9 and not whole:  # over_limit
            raise ValueError(
                tr(
                    "选定范围超过 {0:,} 次变化或 {1} MiB 净载荷。请缩短时段或减少信号。",
                    max_events,
                    max_payload // 1024 // 1024,
                )
            )
        # Unsupported input goes back through the same diagnostic path as a
        # source-only build. Nothing has yet been copied into the display tracks.
        if status not in (MORE, END_OF_WINDOW, TRUNCATED):
            return None
        summary = (ct.c_uint64 * 4)()
        if not api.vs_wave_summary(handle, summary):
            return None
        end, events, _, payload = summary
        if events > max_events or payload > max_payload:
            raise ValueError(tr("波形读取组件返回了不一致的数据。"))
        copied = 0
        for index, track in enumerate(tracks.values()):
            if cancel():
                raise InterruptedError
            track.t, track.v = _samples(api, handle, index, events - copied, payload)
            copied += len(track.t)
            api.vs_wave_release(handle, index)
        if copied != events:
            raise ValueError(tr("波形读取组件返回了不一致的数据。"))
        if cancel():
            raise InterruptedError
        return end, events, status
    finally:
        api.vs_wave_delete(handle)
