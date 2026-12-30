"""Selected waveform windows use the same absolute timestamps as the original."""

import csv
from unittest.mock import patch

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QApplication

from studio import ROOT, layout
from studio.measure import measure
from studio.segments import catalog, read_segment
from studio.ui.segments import SegmentDialog
from studio.vcd import compare, load_vcd
from studio.wave_data import Window
from tests.base import TempCase
from tests.test_ui import GuiCase, until

REF = ROOT / "assets/reference.vcd"
CLK = "tb_pulse_counter.clk"
COUNT = "tb_pulse_counter.count"
ALIAS = "tb_pulse_counter.u_pulse_counter.clk"


class SegmentTests(TempCase):
    def test_precision_and_carry(self):
        c = catalog(REF)
        self.assertEqual(c.parse("33.25ns"), 33250)
        self.assertEqual(c.parse("0.2 μs"), 200000)
        self.assertRaises(ValueError, c.parse, "0.0001ns")
        self.assertRaises(ValueError, c.parse, "-5ns")
        self.assertEqual(c.tail, 200000)
        a = read_segment(c, [CLK, ALIAS, COUNT], 45000, 112340)
        self.assertEqual((a.begin, a.end, a.duration), (45000, 112340, 67340))
        self.assertIs(a.signals[0].track, a.signals[1].track)
        self.assertEqual(list(a.signals[0].track.t[:2]), [40000, 45000])
        self.assertEqual(a.signals[0].track.at(44999), "0")
        self.assertEqual(a.signals[0].track.at(45000), "1")
        self.assertEqual(a.parse_time("45ns"), 45000)
        self.assertRaises(ValueError, a.parse_time, "44ns")
        first = load_vcd(REF)
        self.assertFalse(any(d.differences for d in compare(a, first, [CLK, ALIAS, COUNT])))
        self.assertEqual(
            measure(a.signals[0], 45000, 112340).rises, measure(first.signals[2], 45000, 112340).rises
        )

    def test_silent_and_different_units(self):
        s = "$timescale 1ns $end $scope module m $end $var wire 1 ! running $end $upscope $end $enddefinitions $end #0 1! #1 0! #2 1! #12 0! #14"
        a = read_segment(catalog(self.write("a.vcd", s)), ["m.running"], 4, 8)
        b = load_vcd(
            self.write("b.vcd", s.replace("1ns", "100ps").replace("#2 1!", "#2 0!").replace("#14", "#140"))
        )
        self.assertEqual(len(a.signals[0].track.t), 1)
        self.assertEqual((a.begin, a.end), (4, 8))
        diff = compare(a, b)[0]
        self.assertEqual((diff.checked, diff.differences, diff.first_fs), (1, 1, 4000000))
        other = read_segment(catalog(a.file), ["m.running"], 9)
        self.assertRaises(ValueError, compare, a, other)

    def test_dense_views_preserve_samples_aliases_and_times(self):
        text = "$timescale 1ps $end $var wire 1 ! q $end $var wire 1 ! a $end $enddefinitions $end\n"
        text += "".join(f"#{i} {i % 2}!\n" for i in range(5800))
        path = self.write("dense.vcd", text)
        whole = load_vcd(path)
        part = read_segment(catalog(path), ["a", "q"], 700, 4096)
        for trace in (whole, part):
            self.assertIs(trace.signals[0].track, trace.signals[1].track)
            self.assertIsNotNone(trace.signals[0].track.activity)
            for tick in range(700, 4097):
                self.assertEqual(trace.signals[0].track.at(tick), str(tick % 2))
        self.assertFalse(any(d.differences for d in compare(whole, part)))

    def test_split_tokens_and_value_types(self):
        s = """$comment test $end
$timescale 10 ps $end
$scope module dut $end
$var wire 4 ! bus [3:0] $end
$var real 64 # sample $end
$var string 8 $ sym $end
$upscope $end
$enddefinitions $end
$dumpvars b0101 ! r2.5 # sREADY $ $end
#20 b10zx ! b1101 ! r3.2 #
$comment #30 b0 ! $end
#50 bxxxx !
"""
        c = catalog(self.write("test.vcd", s))
        with patch("studio.segments.BATCH", 3):
            t = read_segment(c, ["dut.bus", "dut.sample", "dut.sym"], 18, 20)
        self.assertEqual(t.ticks_fs, 10000)
        self.assertEqual(t.signals[0].value(18, 2), "0101")
        self.assertEqual(t.signals[0].value(20, 2), "1101")
        self.assertEqual(t.signals[1].value(20), "3.2")
        self.assertEqual(t.signals[2].value(19), "READY")

    def test_reject_ambiguous_and_malformed(self):
        self.assertRaises(ValueError, catalog, self.write("bad.vcd", "not a VCD"))
        head = "$var wire 1 ! q $end $enddefinitions $end #0 0! "
        p = catalog(self.write("rev.vcd", head + "#21 1! #15 0!"))
        self.assertRaises(ValueError, read_segment, p, ["q"])
        dup = self.write("dup.vcd", "$var wire 1 & q $end " + head)
        self.assertRaises(ValueError, read_segment, catalog(dup), ["q"])
        c = catalog(REF)
        self.assertRaises(ValueError, read_segment, c, [CLK], 100, 20)
        self.assertRaises(ValueError, read_segment, c, [CLK], 210000)
        self.assertRaises(ValueError, read_segment, c, [])
        self.assertRaises(ValueError, read_segment, c, ["not_a_signal"])
        self.assertRaises(ValueError, read_segment, c, [CLK], max_events=8)
        self.assertRaises(ValueError, read_segment, c, [CLK], max_payload=5)
        self.assertRaises(InterruptedError, read_segment, c, [CLK], cancel=lambda: True)
        self.assertRaises(InterruptedError, catalog, REF, lambda: True)

    def test_drift(self):
        p = self.write("changing.vcd", REF.read_text())
        c = catalog(p)
        p.write_bytes(p.read_bytes() + b"\n")
        self.assertRaises(ValueError, read_segment, c, [CLK])
        c = catalog(p)

        calls = []

        def mutate(_):
            calls.append(_)
            self.assertLess(len(calls), 5)
            with p.open("ab") as f:
                f.write(b"\n")

        self.assertRaises(ValueError, read_segment, c, [CLK], progress=mutate)

    def test_header_crosses_buffer(self):
        s = "$comment " + "abcdef " * 9621 + "$end\n" + REF.read_text()
        cat = catalog(self.write("multi.vcd", s))
        a = read_segment(cat, [CLK])
        self.assertEqual(a.end, 200000)
        self.assertEqual(a.signals[0].value(101000), "0")


class WaveReaderTests(TempCase):
    def setUp(self):
        super().setUp()
        from studio import wave_reader

        self.reader = wave_reader
        self.native = wave_reader.library() is not None
        self.small = patch.object(wave_reader, "MIN_BYTES", 1)
        self.small.start()
        self.addCleanup(self.small.stop)

    def example(self):
        text = (
            "$timescale 10ps $end\n$scope module demo $end\n"
            "$var wire 1 ! clk $end $var wire 1 ! mirror $end\n"
            "$var wire 4 # data [3:0] $end $var real 64 b sample $end\n"
            "$var string 1 $ tag $end $var wire 1 & idle $end\n"
            "$upscope $end $enddefinitions $end\n"
            "$dumpvars 0! bX0z1 # R2.5 b s起点 $ $end\n"
            "#10 1! B0010 # B0100 # $comment #12 0! $end\n"
            "#11 1! b0100 # r-0.25 b SREADY $\n"
            "#30 0! #31 Z! #32 X! #33 0! #49 b0000 #\n"
            "#18446744073709551615 1!"
        )
        return self.write("时段 选择.vcd", text)

    def same(self, left, right):
        self.assertEqual((left.begin, left.end, left.vcd_end), (right.begin, right.end, right.vcd_end))
        self.assertEqual((left.ticks_fs, left.note), (right.ticks_fs, right.note))
        self.assertEqual(left.signals, right.signals)
        for a, b in zip(left.signals, right.signals, strict=True):
            self.assertEqual(a.track.activity, b.track.activity)

    def test_fallback_and_same_tick(self):
        path = self.example()
        with patch.object(self.reader, "library", return_value=None):
            whole = load_vcd(path)
            part = read_segment(catalog(path), ["demo.data", "demo.clk"], 9, 15)
        self.assertEqual((whole.reader, part.reader), ("portable", "portable"))
        self.assertEqual(whole.end, (1 << 64) - 1)
        self.assertEqual(part.signals[0].track.at(10), "0100")
        self.assertEqual(part.signals[1].track.at(9), "0")
        self.assertEqual(whole.signals[4].track.at(11), "sREADY")

    def test_full_partial_and_truncated_byte_boundaries(self):
        path = self.example()
        cat = catalog(path)
        names = [v.path for v in reversed(cat.variables)]
        with patch.object(self.reader, "library", return_value=None):
            whole = load_vcd(path)
            limited = load_vcd(path, 7)
            part = read_segment(cat, names, 11, 39)
        for size in [1, 2, 7, 23, 128, 1024]:
            with self.subTest(block=size), patch.object(self.reader, "CHUNK", size):
                full = load_vcd(path)
                stop = load_vcd(path, 7)
                selected = read_segment(cat, names, 11, 39)
                self.same(whole, full)
                self.same(limited, stop)
                self.same(part, selected)
                self.assertTrue(stop.note)
                self.assertIs(full.signals[0].track, full.signals[1].track)
                self.assertIs(selected.signals[-1].track, selected.signals[-2].track)
                for trace in (full, stop, selected):
                    self.assertEqual(trace.reader, "native" if self.native else "portable")

    def test_native_matches_portable_on_synthetic_dump(self):
        lines = [
            "$timescale 1 ns $end $var wire 1 ! clk $end",
            "$var wire 12 @ data $end $var wire 12 @ alias $end $enddefinitions $end",
        ]
        for i in range(7050):
            bits = "1Z0X" if i % 2501 == 1 else format(i * 7 % 4096, "012b")
            lines.append(f"#{(i // 3) * 17} {i % 2}! b{bits} @")
        path = self.write("synthetic.vcd", "\n".join(lines))
        cat = catalog(path)
        for first, last in [(0, None), (14, 29100), (17, 17), (1500, 59999)]:
            with self.subTest(start=first, end=last):
                with patch.object(self.reader, "library", return_value=None):
                    expected = read_segment(cat, ["alias", "data", "clk"], first, last)
                actual = read_segment(cat, ["alias", "data", "clk"], first, last)
                self.same(expected, actual)
                self.assertEqual(actual.reader, "native" if self.native else "portable")
        with patch.object(self.reader, "library", return_value=None):
            original = load_vcd(path)
        self.same(original, load_vcd(path))

    def test_cancel_limits_and_late_write(self):
        path = self.example()
        cat = catalog(path)
        names = ["demo.tag", "demo.data", "demo.clk"]
        self.assertRaises(ValueError, read_segment, cat, names, max_events=1)
        self.assertRaises(ValueError, read_segment, cat, names, max_payload=2)
        seen = []
        with patch.object(self.reader, "CHUNK", 3):
            self.assertRaises(
                InterruptedError, read_segment, cat, names, progress=seen.append, cancel=lambda: bool(seen)
            )
        self.assertTrue(seen)
        self.assertNotIn(100, seen)
        self.assertTrue(read_segment(cat, names).signals)
        changed = []

        def append_once(value):
            if not changed:
                changed.append(value)
                with path.open("ab") as file:
                    file.write(b"\n")

        self.assertRaises(ValueError, read_segment, cat, names, progress=append_once)

    def test_unsupported_and_invalid_input(self):
        text = "$timescale 1ps $end $var wire 1 ! clk $end $enddefinitions $end\n"
        for suffix in (
            "#1 0! #0 1!",
            "#8 b",
            "#9 B11G !",
            "#9 1! $comment none",
            "#18446744073709551616 1!",
        ):
            cat = catalog(self.write("rejected.vcd", text + suffix))
            seen = []
            self.assertRaises(ValueError, read_segment, cat, ["clk"], progress=seen.append)
            self.assertEqual(seen, sorted(set(seen)))
            self.assertNotIn(100, seen)
        omitted = self.write("simple.vcd", "$var wire 1 ! clk $end\n#8 1!")
        trace = load_vcd(omitted)
        self.assertEqual(trace.reader, "portable")
        self.assertEqual(trace.signals[0].track.at(8), "1")


class SegmentWindow(GuiCase):
    def test_real_controls(self):
        w = self.window()
        wave = w.results.wave

        def choose():
            d = QApplication.activeModalWidget()
            if not isinstance(d, SegmentDialog):
                QTimer.singleShot(60, choose)
                return
            if d.job:
                QTimer.singleShot(60, choose)
                return
            d.empty()
            d.query.setText(".clk")
            d.matched()
            d.first.setText("45 ns")
            d.end.setText("110 ns")
            d.read()

        QTimer.singleShot(60, choose)
        wave.load(REF, segment=True)
        c = wave.canvas
        self.assertTrue(c.trace.segmented)
        self.assertEqual((c.left, c.span, c.trace.end), (45000, 65000, 110000))
        self.assertEqual(len(c.signals), 2)
        self.assertFalse(wave.view_key)
        self.assertEqual(c.tm(0), 45000)
        c.show_time(40000)
        self.assertEqual(c.a, 45000)
        c.zoom(0.22)
        c.show_time(110000)
        self.assertGreaterEqual(c.left, 45000)
        c.fit()
        profile = layout.capture(c)
        profile.update(a_fs=0, left_fs=0, span_fs=0)
        layout.apply(c, profile)
        self.assertEqual((c.a, c.left, c.span), (45000, 45000, 65000))
        data = Window.from_canvas(c)
        self.assertEqual((data.start, data.end), (45000, 110000))
        path = self.root / "segment.csv"
        data.write_csv(path)
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual((rows[1][0], rows[-1][0]), ("45000000", "110000000"))
        wave.load(REF)
        until(lambda: not wave.job)
        self.assertFalse(c.trace.segmented)

    def test_invalid_time(self):
        d = self.view(SegmentDialog(None, REF))
        until(lambda: not d.job)
        d.first.setText("88ns")
        d.end.setText("20ns")
        d.read()
        until(lambda: not d.job)
        self.assertIn("起止", d.note.text())
        d.empty()
        d.model.setData(d.model.index(0, 0), Qt.Checked, Qt.CheckStateRole)
        self.assertEqual(len(d.model.chosen), 1)
        d.only.setChecked(True)
        self.assertEqual(d.model.rowCount(), 1)
        d.reject()
