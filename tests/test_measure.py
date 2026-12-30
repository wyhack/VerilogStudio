from studio import ROOT
from studio.vcd import load_vcd, Signal, Track
from studio.measure import bits_for, measure
from tests.base import TempCase


class MeasurementTests(TempCase):
    def test_literals(self):
        for value in ("7", "0x07", "3'h7", "3'b111", "3'o7", "3'd7", "'1"):
            self.assertEqual(bits_for(value, 3), "111")
        self.assertEqual(bits_for("8'hz9", 8), "zzzz1001")
        self.assertEqual(bits_for("8'b1_xz10", 8), "0001xz10")
        self.assertEqual(bits_for("0x1", 8), "00000001")
        for value in ("3'hF", "0x8", "8", "2'b11", "foo", "3'b4", "-1", "", "0zz"):
            self.assertRaises(ValueError, bits_for, value, 3)

    def test_demo_stats(self):
        t = load_vcd(ROOT / "assets/reference.vcd")
        signals = {s.name: s for s in t.defaults()}
        m = measure(signals["clk"], 0, t.end, "up")
        self.assertEqual((m.rises, m.falls, m.high, m.unknown), (20, 20, 100000, 0))
        self.assertEqual(m.matched, 20)
        self.assertIn("100 MHz", m.labels(t)[1])
        self.assertIn("50.0000%", m.labels(t)[0])
        self.assertEqual(measure(signals["count"], 0, t.end, "equal", "3'd7").points.tolist(), [105000])
        self.assertEqual(measure(signals["count"], 111000, t.end, "equal", "7").points.tolist(), [111000])
        self.assertEqual(measure(signals["rst_n"], 65000, t.end, "down").points.tolist(), [152000])
        self.assertRaises(ValueError, measure, signals["count"], 0, t.end, "down")
        self.assertRaises(InterruptedError, measure, signals["clk"], 0, t.end, cancel=lambda: True)

    def test_unknown_and_unstable_clocks(self):
        s = Signal("tb.clk", "clk", 1, Track())
        for t, v in [
            (0, "x"),
            (5, "1"),
            (10, "0"),
            (15, "1"),
            (20, "0"),
            (24, "1"),
            (30, "0"),
            (35, "1"),
            (39, "z"),
        ]:
            s.track.push(t, v)
        m = measure(s, 0, 44, "xz")
        self.assertEqual((m.matched, m.unknown, m.high), (2, 10, 20))
        self.assertEqual((m.rises, m.falls, m.shortest, m.longest), (3, 3, 9, 11))
        self.assertEqual(m.points.tolist(), [0, 39])
        self.assertEqual(measure(s, 1, 1, "xz").points.tolist(), [1])
        self.assertEqual(measure(s, 40, 43, "xz").unknown, 3)
        self.assertEqual(measure(s, 7, 11, "down").points.tolist(), [10])
        self.assertEqual(measure(s, 7, 11, "up").matched, 0)
