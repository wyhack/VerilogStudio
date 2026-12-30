"""Completion tests for code in the middle of an edit as well as existing indexed sources."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from studio import ROOT
from studio.hdl import Index, Module, Port
from studio.project import Project
from studio.intellisense import named_fields


class BindingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = Index(Project.open(ROOT / "examples/pulse_counter")).scan()
        cls.child = Module(
            "delay_unit",
            Path("delay_unit.v"),
            1,
            18,
            ports=[
                Port("clk", "input", "", False, 4, dtype="wire"),
                Port("din", "input", "[WIDTH-1:0]", True, 5, dtype="wire"),
                Port("dout", "output", "[WIDTH-1:0]", True, 6, dtype="reg"),
            ],
            parameters={"WIDTH": "8", "ID": "0"},
        )
        cls.index.modules[cls.child.name] = cls.child

    def lookup(self, sample):
        left, right = sample.split("|")
        return named_fields(self.index, left, right)

    def test_incomplete_port_and_existing_expression(self):
        result = self.lookup(
            "pulse_counter u_pulse_counter(\n    .clk    (clk),\n    .cou|nt  (bus[2:0]),\n    .carry  ()\n);"
        )
        self.assertEqual(result["module"], "pulse_counter")
        self.assertTrue(result["hasArgs"])
        self.assertFalse(result["parameter"])
        self.assertEqual([x[0] for x in result["items"]], ["rst_n", "enable", "count"])
        self.assertEqual(result["items"][-1][-1].count("[2:0]"), 1)
        self.assertIn("output", result["items"][-1][-1])

    def test_parameter_names_and_alignment(self):
        p = self.lookup("delay_unit #(\n    .ID    (5),\n    .W|\n)\nu_delay(")
        self.assertTrue(p["parameter"])
        self.assertEqual(p["items"], [["WIDTH", "parameter WIDTH = 8"]])
        self.assertEqual(p["pad"], 6)
        self.assertFalse(p["hasArgs"])

    def test_comments_arrays_and_nesting(self):
        sample = """// 例化中的注释与嵌套表达式
delay_unit #(
    .WIDTH (select_width(8, cfg(2)))
)
u_delay [1:0] (
    .clk  (get_clk("(.din(1))")),
    /* .dout (unconnected) */
    .din  ({a[1:0], f(.dout)}),
    .|
);
"""
        result = self.lookup(sample)
        self.assertEqual(result["items"], [["dout", "output reg signed [WIDTH-1:0] dout"]])
        self.assertFalse(result["hasArgs"])

    def test_skip_wrong_contexts(self):
        for sample in [
            "delay_unit u_a(\n    // .|",
            'delay_unit u_a(\n    .din ("x .|")',
            "delay_unit u_a(\n    .din (x.|)",
            "delay_unit u_a(\n    .din (c), /* .| */",
            "unknown_type u_a(\n    .|",
            "assign r = record.fi|;",
            "module delay_unit #(\n    .|",
            "if (foo) begin\n    .|\nend",
            "fake_call (\n    .|",
        ]:
            with self.subTest(text=sample):
                self.assertIsNone(self.lookup(sample))

    def test_existing_code_after_cursor_is_filtered(self):
        p = self.lookup("delay_unit u_delay(\n    .|,\n    .din  (din),\n    .clk  (clk)\n);")
        self.assertEqual([v[0] for v in p["items"]], ["dout"])
        self.assertIsNone(named_fields(None, ".", ""))

    def test_vhdl_port_case(self):
        entity = Module(
            "MPort",
            Path("mport.vhd"),
            1,
            5,
            ports=[Port("CLK", "in", "", False, 3), Port("Q", "out", "", False, 4)],
        )
        result = named_fields(
            SimpleNamespace(unit=lambda _: entity), "mport u_mport(\n    .clk (clk),\n    .", ""
        )
        self.assertEqual(result["items"], [["Q", "out Q"]])


if __name__ == "__main__":
    unittest.main()
