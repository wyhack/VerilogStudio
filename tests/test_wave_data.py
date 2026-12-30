import csv
from types import SimpleNamespace
from studio import ROOT
from studio.vcd import load_vcd
from studio.wave_data import Window, safe_cell
from tests.base import TempCase


class WaveExportTests(TempCase):
    def demo(self):
        t = load_vcd(ROOT / "assets/reference.vcd")
        return SimpleNamespace(trace=t, signals=t.defaults(), radix=16, radices={}, a=120000, b=65000)

    def test_window_reversed_and_exact(self):
        pane = self.demo()
        data = Window.from_canvas(pane)
        self.assertEqual(list(data.times()), list(range(65000, 120001, 5000)))
        text = data.context()
        self.assertIn("115000000,115,1,1,1,0,1", text)
        self.assertIn("间隔 55 ns", text)
        self.assertNotIn("u_pulse_counter", text)
        pane.b = 120000
        self.assertEqual(list(Window.from_canvas(pane).times()), [120000])
        pane.b = 119013
        self.assertEqual(list(Window.from_canvas(pane).times()), [119013, 120000])
        pane.b = None
        self.assertRaises(ValueError, Window.from_canvas, pane, require_b=True)
        self.assertRaises(ValueError, Window.from_canvas(pane).context)
        # Include the asynchronous reset at 152 ns, between two clock edges.
        self.assertEqual(list(Window.from_canvas(pane).times()), sorted([*range(0, 200001, 5000), 152000]))

    def test_csv_cancel_and_escaping(self):
        pane = self.demo()
        path = self.write("数据区间.csv", "keep me")
        clip = Window.from_canvas(pane)
        self.assertRaises(InterruptedError, clip.write_csv, path, lambda: True)
        self.assertEqual(path.read_text(encoding="utf8"), "keep me")
        self.assertEqual(len(list(self.root.iterdir())), 1)
        self.assertRaises(ValueError, clip.write_csv, pane.trace.file)
        self.assertEqual(clip.write_csv(path), 12)
        with path.open("r", encoding="utf-8-sig", newline="") as fp:
            values = list(csv.reader(fp))
        self.assertEqual(values[0][:2], ["time_fs", "time_ns"])
        self.assertEqual(values[-1], ["120000000", "120", "0", "1", "1", "0", "1"])
        self.assertEqual(safe_cell("=42"), "'=42")
        self.assertEqual(safe_cell("-42"), "-42")

    def test_prompt_scope(self):
        pane = self.demo()
        pane.signals = pane.signals * 4
        self.assertRaises(ValueError, Window.from_canvas(pane).context)
        pane.trace.note = "truncated"
        self.assertRaises(ValueError, Window.from_canvas, pane)
