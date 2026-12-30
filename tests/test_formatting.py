from pathlib import Path
import unittest

from studio.formatting import format_instance, tokens
from studio.vcd import Trace, Track


# Deliberately compact BEFORE example to test the editor's reformat operation.
RAW = """module main;
    // 既有例化 🔧
    adder #(.WIDTH(8),.MASK(4'hA)) old_instance(.clk(clock), // 采样时钟
        // 数据组
        .input_a({a[1], b}),.b(1'b0), .out() // 输出未连接
    ); // 末尾
endmodule
"""


class FormattingTests(unittest.TestCase):
    def test_tokens_comments_and_qt_offsets(self):
        edit = format_instance(RAW, 4)
        self.assertEqual(
            edit.before, RAW.encode("utf-16-le")[edit.start * 2 : edit.end * 2].decode("utf-16-le")
        )
        self.assertEqual(tokens(edit.before), tokens(edit.after))
        self.assertEqual(len(tokens(edit.before)), edit.count)
        self.assertIn("    )\n    old_instance(\n", edit.after)
        self.assertIn("    // 数据组\n", edit.after)
        self.assertIn("    .out     ()", edit.after)
        self.assertTrue(edit.after.endswith("\n    );"))
        self.assertEqual(RAW.count("//"), edit.after.count("//") + 2)
        expanded = RAW.replace(edit.before, edit.after)
        self.assertEqual(tokens(RAW), tokens(expanded))
        self.assertEqual(format_instance(expanded, 6).after, edit.after)
        rows = [r for r in edit.after.splitlines() if r.lstrip().startswith(".")][2:]
        self.assertEqual(len(rows), 4)
        self.assertEqual(len(set(r.index("(") for r in rows)), 1)
        self.assertEqual(len(set(r.index(")") for r in rows[:-1])), 1)

    def test_unsupported_refuses(self):
        for code in (
            "m u (a,b);",
            "m u (.a, .b(b));",
            "m u (.*);",
            "m u (.a(`WIDTH));",
            "m u (.a(/* note */ a));",
            "m u (.a(x)), v(.a(b));",
            "m u (.a(x) .b(y));",
            "m u (.aa(\nabc));",
            "m u (.a((x)",
            "m u (.a(x)); m v (.b(y));",
        ):
            with self.subTest(code=code), self.assertRaises(ValueError):
                format_instance("module main;\n" + code + "\nendmodule\n", 2)
        self.assertRaises(ValueError, format_instance, RAW, 1)

    def test_parameterless_and_nested(self):
        txt = "module top;\n    uart u_tx (.x(test[0+:2]),.o(),.ctrl(func(a, b)));\nendmodule\n"
        fmt = format_instance(txt, 2)
        self.assertIn("    uart u_tx(\n", fmt.after)
        self.assertEqual(tokens(fmt.before), tokens(fmt.after))


class CursorTests(unittest.TestCase):
    def test_exact_cursor(self):
        t = Trace(Path("test"), ticks_fs=1000, end=200000)
        for raw, n in [
            ("120.123 ns", 120123),
            ("0.12 μs", 120000),
            ("120000ps", 120000),
            ("200", 200000),
            ("0.0000002 s", 200000),
            ("0", 0),
        ]:
            self.assertIs(type(t.parse_time(raw)), int)
            self.assertEqual(t.parse_time(raw), n)
            self.assertEqual(t.parse_time(t.exact(n)), n)
        for raw in ("100.000001 ns", "1 fs", "201 ns", "-1", "nan", "1/2", "e", "", "9" * 500):
            self.assertRaises(ValueError, t.parse_time, raw)
        t = Trace(Path("long"), ticks_fs=10, end=2**63 + 9)
        self.assertEqual(t.parse_time(t.exact(t.end)), t.end)
        from studio.segments import parse_tick
        from studio.simulate import failure_time

        self.assertEqual(parse_tick(t.exact(t.end), 10, "fs"), t.end)
        self.assertIs(type(parse_tick("45ns", 1000, "ps")), int)
        self.assertIs(type(failure_time("TEST_FAIL @ 77.014 ns")), int)
        self.assertEqual(failure_time("TEST_FAIL @ " + t.exact(t.end)), t.end * 10)

    def test_nearest_transition(self):
        track = Track()
        self.assertEqual(track.nearest(3), 3)
        for n, val in ((10, "0"), (20, "1"), (30, "0")):
            track.push(n, val)
        self.assertEqual(
            [track.nearest(x) for x in (0, 10, 14, 15, 16, 26, 40)], [10, 10, 10, 10, 20, 30, 30]
        )
