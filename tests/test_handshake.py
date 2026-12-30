"""Cross-check clock/handshake semantics independently of testbench PASS markers."""

from __future__ import annotations

import csv
from dataclasses import replace
import os
import random
import shutil
from unittest.mock import patch

from studio import ROOT
from studio.handshake import Handshake, suggest, display, MAX_DISPLAY
from studio.project import Project
from studio.runner import Tools
from studio.simulate import Run
from studio.vcd import Trace, Signal, Track, load_vcd
from tests.base import TempCase


class HandshakeTest(TempCase):
    def setUp(self):
        super().setUp()
        self.trace = Trace(self.root / "trace.vcd", end=40, ticks_fs=1000)
        self.clk = self.signal("aclk", [(i * 5, str(i % 2)) for i in range(9)])
        self.valid = self.signal("m_axis_tvalid", [(0, "1")])
        self.ready = self.signal("m_axis_tready", [(0, "0"), (15, "1")])
        self.reset = self.signal("aresetn", [(0, "1")])
        self.data = self.signal("m_axis_tdata", [(0, "0011"), (25, "1011")], 4)
        self.last = self.signal("m_axis_tlast", [(0, "0"), (25, "1")])
        self.plan = Handshake(self.trace, **suggest(self.trace.signals))

    def signal(self, name, stimulus, width=1):
        s = Signal("tb." + name, name, width, Track())
        self.trace.signals.append(s)
        self.drive(s, stimulus)
        return s

    def drive(self, s, values):
        s.track = Track()
        for t, v in values:
            s.track.push(t, v)

    def test_pre_edge_and_transfer(self):
        stats = self.plan.check()
        self.assertEqual(stats.edges, 4)
        self.assertEqual(stats.held, 2)
        self.assertIsNone(stats.first_error)
        self.assertEqual([b.tick for b in stats.samples["transfer"]], [25, 35])
        self.assertEqual([b.data for b in stats.samples["transfer"]], ["0011", "1011"])
        self.assertEqual([b.extra for b in stats.samples["transfer"]], ["0", "1"])
        self.assertEqual([b.tick for b in replace(self.plan, falling=True).beats()], [10, 20, 30, 40])
        self.assertEqual(display("1011"), "0xB")
        self.assertEqual(display("10xz"), "0b10XZ")

    def test_boundary_and_multi_bit_hold(self):
        self.drive(self.data, [(0, "11"), (12, "10")])
        self.drive(self.last, [(0, "0"), (11, "1")])
        r = replace(self.plan, start=15, end=15).check()
        self.assertEqual((r.violations, r.held, r.edges), (1, 1, 1))
        b = r.first_error
        self.assertEqual(b.previous, 5)
        self.assertEqual((len(b.errors), b.data), (2, "0010"))
        self.assertEqual(b.focus, self.data.path)
        self.assertFalse(replace(self.plan, start=16, end=24).check().edges)

    def test_stall_followed_by_ready_still_requires_hold(self):
        self.drive(self.data, [(0, "0"), (23, "1")])
        b = self.plan.check().first_error
        self.assertEqual((b.kind, b.tick), ("transfer", 25))
        self.drive(self.valid, [(0, "1"), (23, "0")])
        b = self.plan.check().first_error
        self.assertEqual((b.kind, b.tick, b.focus), ("idle", 25, self.valid.path))
        self.assertIn("撤销", b.note)

    def test_unknown_payload_and_partial_proof(self):
        self.drive(self.data, [(0, "0011"), (13, "00zx")])
        stats = self.plan.check()
        self.assertEqual((stats.violations, stats.uncertain), (0, 3))
        self.drive(self.data, [(0, "0011"), (12, "1x11")])
        one = replace(self.plan, end=15).check()
        self.assertEqual((one.violations, one.uncertain), (1, 1))
        self.assertIn("含 X/Z", one.first_error.note)
        self.drive(self.valid, [(0, "0")])
        self.assertEqual(self.plan.check().uncertain, 0)

    def test_reset_and_bad_clock(self):
        self.drive(self.valid, [(0, "1"), (10, "0")])
        self.drive(self.reset, [(0, "1"), (9, "0"), (22, "1")])
        stats = self.plan.check()
        self.assertEqual((stats.violations, stats.counts["reset"]), (0, 1))
        self.assertEqual(replace(self.plan, active_low=False).check().counts["reset"], 3)
        self.drive(self.reset, [(0, "1"), (11, "0"), (12, "1")])
        r = self.plan.check()
        self.assertEqual((r.violations, r.uncertain), (0, 1))
        self.assertIn("拍间复位", r.first_doubt.note)
        self.drive(self.reset, [(0, "1")])
        self.drive(self.clk, [(0, "0"), (5, "1"), (7, "x"), (12, "0"), (15, "1")])
        r = self.plan.check()
        self.assertEqual((r.edges, r.violations, r.uncertain), (2, 0, 1))
        self.assertEqual(r.first_doubt.kind, "gap")
        self.assertEqual(replace(self.plan, start=10).check().first_doubt.tick, 10)
        self.assertIsNone(replace(self.plan, start=14).check().first_error)

    def test_controls_and_optional_signals(self):
        self.drive(self.ready, [(0, "z"), (10, "1")])
        self.drive(self.valid, [(0, "1"), (20, "x")])
        r = replace(self.plan, reset=None, data=None, extra=None).check()
        self.assertEqual((r.violations, r.uncertain, r.counts["transfer"]), (0, 3, 1))
        self.drive(self.reset, [(0, "x")])
        self.assertEqual(self.plan.check().counts["unknown"], 4)
        self.assertRaises(ValueError, replace, self.plan, valid=self.ready)
        self.assertRaises(ValueError, replace, self.plan, valid=self.data, data=None)
        self.assertRaises(ValueError, replace, self.plan, start=41)
        self.assertRaises(ValueError, replace, self.plan, ready=replace(self.ready))
        self.assertRaises(InterruptedError, self.plan.check, lambda: True)
        self.trace.note = "truncated"
        self.assertRaises(ValueError, replace, self.plan, valid=self.valid)

    def test_selects_matching_channel(self):
        a = self.signal("s_axis_tvalid", [(0, "0")])
        b = self.signal("s_axis_tready", [(0, "1")])
        req = suggest(self.trace.signals, b)
        self.assertIs(req["valid"], a)
        self.assertIsNone(req["data"])
        self.assertEqual(suggest(self.trace.signals)["valid"].name, "m_axis_tvalid")
        self.assertNotIn("valid", suggest([a, self.ready]))

    def test_csv_and_stop(self):
        p = self.write("逐拍.csv", "original")
        self.assertRaises(InterruptedError, self.plan.write_csv, p, lambda: True)
        self.assertEqual(p.read_text(), "original")
        self.assertEqual(self.plan.write_csv(p), 4)
        with p.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[3][0:3], ["25000", "24000", "传输"])
        self.assertIn("data=tb.m_axis_tdata", rows[0])
        self.assertEqual(rows[3][7:9], ["0b0011", "0b0"])
        self.assertRaises(ValueError, self.plan.write_csv, self.trace.file)

    def test_large_filter_keeps_late_failures(self):
        n = MAX_DISPLAY + 30
        self.trace.end = n * 2
        self.plan = replace(self.plan, end=self.trace.end)
        self.drive(self.clk, [(i, str(i % 2)) for i in range(n * 2 + 1)])
        self.drive(self.ready, [(0, "0")])
        self.drive(self.data, [(0, "1"), (2 * n - 2, "0")])
        self.drive(self.last, [(0, "0")])
        r = self.plan.check()
        self.assertEqual((r.edges, len(r.samples["all"]), r.violations), (n, MAX_DISPLAY, 1))
        self.assertEqual(r.samples["problems"][0].tick, 2 * n - 1)

    def test_random_against_independent_cycle_oracle(self):
        rng = random.Random(7261)
        n = 1400
        self.trace.end = n * 2
        self.plan = replace(self.plan, end=self.trace.end)
        self.drive(self.clk, [(i, str(i % 2)) for i in range(n * 2 + 1)])
        rows = [
            (rng.getrandbits(1), rng.getrandbits(1), rng.getrandbits(4), rng.getrandbits(1)) for _ in range(n)
        ]
        for j, s in enumerate((self.valid, self.ready, self.data, self.last)):
            self.drive(s, [(i * 2, bin(v[j])[2:]) for i, v in enumerate(rows)])
        expected = [
            i * 2 + 1
            for i, (a, b) in enumerate(zip(rows, rows[1:]), 1)
            if a[0] and not a[1] and (not b[0] or a[2:] != b[2:])
        ]
        actual = [b.tick for b in self.plan.beats() if b.errors]
        self.assertEqual(actual, expected)
        for _ in range(25):
            left, right = sorted(rng.sample(range(2 * n), 2))
            partial = replace(self.plan, start=left, end=right)
            self.assertEqual(
                [b.tick for b in partial.beats() if b.errors], [t for t in expected if left <= t <= right]
            )

    def test_real_stream_and_two_faults(self):
        with patch.dict(os.environ, {"VERILOG_STUDIO_HOME": str(self.root / "private")}):
            if not Tools.discover().iverilog:
                self.skipTest("Icarus installation required")
            p = Project.open(shutil.copytree(ROOT / "examples/stream_stage", self.root / "流接口 例子"))
            for flag, violations in [("", 0), ("+BREAK_HOLD", 2), ("+BREAK_VALID", 1)]:
                p.options.plusargs = [flag] if flag else []
                result = Run(p, "tb_stream_stage").start()
                t = load_vcd(result.wave)
                stats = Handshake(t, **suggest(t.defaults())).check()
                self.assertEqual(stats.violations, violations)
                self.assertEqual(stats.uncertain, 0)
                if flag:
                    self.assertEqual(result.status, "failed")
                    self.assertEqual(result.failure_fs, 45_000_000)
                    self.assertEqual(stats.first_error.tick * t.ticks_fs, result.failure_fs)
                else:
                    self.assertEqual(result.status, "passed")
                    self.assertIn("TEST_PASS 9 checks", result.marker)
                    self.assertEqual([int(b.data, 2) for b in stats.samples["transfer"]], [0x31, 0x82, 0xE7])
