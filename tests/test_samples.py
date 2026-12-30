"""Numerical waveform interpretation, step aggregation, and persistence."""

import math
import random
import unittest
from PyQt5.QtTest import QTest
from PyQt5.QtCore import Qt
from studio import layout
from studio.vcd import Track, Signal
from studio.samples import Series, Style, Stats, extrema
from studio.ui.plots import PlotDialog
from tests.test_ui import GuiCase, until


def signal(events, width=4, kind="reg"):
    s = Signal("tb.filtered", "filtered", width, Track(), kind=kind)
    for t, bits in events:
        s.track.push(t, bits)
    return s


class NumericTests(unittest.TestCase):
    def test_time_weighted_known_and_unknown(self):
        sig = signal([(2, "10"), (4, "x"), (7, "1110"), (12, "zzzz"), (14, "0"), (20, "111")])
        data = Series(sig, Style("s", 1))
        r = data.stats(1, 20)
        self.assertEqual((r.minimum, r.maximum, r.known, r.unknown), (-1, 1, 13, 6))
        self.assertAlmostEqual(r.mean, -3 / 13)
        self.assertAlmostEqual(r.rms, math.sqrt(7 / 13))
        self.assertEqual(data.stats(4, 7), Stats(unknown=3))
        self.assertEqual(data.stats(0, 2), Stats(unknown=2))
        self.assertEqual(data.stats(3, 4), Stats(1, 1, 1, 1, 1, 0))
        self.assertEqual(data.stats(20, 23), Stats(3.5, 3.5, 3.5, 3.5, 3, 0))
        self.assertRaises(ValueError, data.stats, 7, 7)
        self.assertEqual(Series(signal([]), Style()).stats(10, 100), Stats(unknown=90))

    def test_extrema_preserved(self):
        rnd = random.Random(2026)
        raw = [(i, format(i % 3, "b")) for i in range(2049)]
        raw[401] = (401, "1111")
        raw[1019] = (1019, "x")
        data = Series(signal(raw), Style())
        self.assertEqual(list(data.columns(0, 2048, 1)), [(0, 2, 0, 15, True)])
        self.assertEqual(data.limits(0, 399), (0, 2))
        for _ in range(600):
            a, b = sorted(rnd.sample(range(len(raw) + 1), 2))
            self.assertEqual(data.summary(a, b), extrema(data.y, a, b))
        self.assertRaises(InterruptedError, Series, data.sig, Style(), lambda: True)
        self.assertRaises(InterruptedError, data.stats, 0, 5, lambda: True)

    def test_ticks_past_float_integer_limit(self):
        start = 2**58
        seq = Series(signal([(start, "0"), (start + 1, "1"), (start + 2, "0")]), Style())
        self.assertEqual([r[1] for r in seq.columns(start, 4, 4)], [1, 0, 0, 0])
        self.assertEqual(seq.stats(start, start + 4).mean, 0.25)

    def test_two_complement_and_exact_labels(self):
        style = Style("s", 3, False)
        self.assertEqual(style.label("1000", 4), "-1")
        self.assertEqual(style.label("1111", 4), "-0.125")
        self.assertEqual(style.label("1", 4), "0.125")
        self.assertEqual(style.label("z", 4), "Z")
        self.assertEqual(style.label("01x0", 4), "X")
        self.assertEqual(Style().label("1" * 64, 64), str(2**64 - 1))
        self.assertEqual(
            Style("u", 64).label("1", 64),
            "0.0000000000000000000542101086242752217003726400434970855712890625",
        )
        self.assertEqual(Series(signal([]), style).limits(0, 10), (-1, 0.875))
        self.assertEqual(Series(signal([]), Style("u", 1, False)).limits(0, 10), (0, 7.5))
        for style in (Style("r"), Style("s", 5), Style("u", True), Style("q"), Style("s", 1, 1)):
            self.assertRaises(ValueError, style.check, signal([]))
        self.assertRaises(ValueError, Style().check, signal([], 65))
        self.assertRaises(ValueError, Style().check, signal([], 8, "string"))

    def test_real_numbers(self):
        data = Series(
            signal(
                [(2, "r3.3"), (4, "r-1.2"), (7, "rnan"), (9, "rinf"), (11, "r1e231"), (12, "r2.5")],
                64,
                "real",
            ),
            Style("r"),
        )
        r = data.stats(0, 12)
        self.assertEqual((r.minimum, r.maximum, r.known, r.unknown), (-1.2, 3.3, 5, 7))
        self.assertAlmostEqual(r.mean, 0.6)
        self.assertEqual(data.style.label("r1.2531e-06", 64), "1.2531e-06")
        self.assertEqual(data.limits(7, 11), (-1, 1))
        self.assertRaises(ValueError, Style("r", 1).check, data.sig)


class NumericWindow(GuiCase):
    def test_precision_preview_and_layout(self):
        w = self.window()
        c = w.results.wave.canvas
        sig = next(s for s in c.signals if s.name == "count")
        c.active = c.signals.index(sig)
        c.a = 150000
        c.b = 10000
        d = self.view(PlotDialog(c, sig), 826, 507)
        until(lambda: not d.job)
        self.assertEqual((d.first, d.last), (10000, 150000))
        self.assertEqual(d.values[1].text(), "7")
        d.mode.setCurrentIndex(1)
        d.frac.setValue(2)
        d.auto.setChecked(False)
        self.assertFalse(d.ok.isEnabled())
        QTest.mouseClick(d.compute, Qt.LeftButton)
        until(lambda: not d.job)
        self.assertTrue(d.ok.isEnabled())
        self.assertEqual([v.text() for v in d.values][:3], ["-1", "0.75", "1.75"])
        style = d.style
        d.accept()
        profile = layout.capture(c)
        profile["plots"] = {sig.path: ["s", 2, False]}
        layout.apply(c, profile)
        until(lambda: not c.plot_job)
        self.assertEqual(c.plots[sig.path], style)
        self.assertEqual(c.series[sig.path].style, style)
        self.assertEqual(layout.capture(c), profile)
        self.assertGreater(c.offsets[c.active + 1] - c.offsets[c.active], c.rh)
        self.assertEqual(
            c.row_at(c.header + c.offsets[c.active] + 46 - c.verticalScrollBar().value()), c.active
        )
        self.assertFalse(c.grab().isNull())
        self.assertRaises(ValueError, layout.apply, c, {**profile, "plots": {sig.path: ["u", 5, True]}})
        self.assertEqual(layout.capture(c), profile)
        c.reorder(c.active, 0)
        self.assertFalse(c.series or c.plots)
        layout.apply(c, profile)
        c.set_trace(c.trace)
        until(lambda: not c.plot_job)
        self.assertFalse(c.plots or c.series)
