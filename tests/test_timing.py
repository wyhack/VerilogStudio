import json
from studio import ROOT
from studio.insights import timing_command, timing_export
from studio.timing import read_bundle, rtl_term, differences, discover, adjacent
from studio.storage import read_source
from studio.ui.timing import TimingDialog
from tests.base import TempCase
from tests.test_ui import GuiCase, until, Qt

LAB = ROOT / "assets/reports"
DEMO = LAB / "demo_capture_timing_summary_routed.rpt"


class TimingTests(TempCase):
    def test_demo(self):
        evidence = read_bundle(LAB)
        self.assertEqual(evidence.summary["setup_failed"], 3)
        self.assertEqual(evidence.summary["WNS"], -0.813)
        self.assertEqual(evidence.summary["THS"], 0.0)
        self.assertEqual(evidence.checks["no_input_delay"], 2)
        self.assertEqual(evidence.resources[2]["used"], 4.5)
        self.assertEqual(evidence.rules[0]["count"], 2)
        self.assertEqual(evidence.clocks[0]["frequency"], 250)
        self.assertEqual(sum(p.failed for p in evidence.paths), 3)
        self.assertEqual(len(evidence.groups), 2)
        self.assertTrue(evidence.violated)
        self.assertFalse(evidence.warnings)
        p = evidence.paths[0]
        self.assertEqual((p.fanout, p.ratio, p.delay, p.levels), (16, 74.201, 4.663, 8))
        self.assertIn("m_data", p.end)
        self.assertEqual(rtl_term(p.end), "m_data")
        self.assertEqual(rtl_term("u_foo/rst_reg_replica/C"), "rst")
        self.assertIn("布线", p.tip)
        self.assertEqual(discover(LAB), [DEMO])
        self.assertEqual(len(adjacent(DEMO)), 2)
        self.assertRaises(InterruptedError, read_bundle, DEMO, [], lambda: True)

    def test_timing_only_and_safety(self):
        src = self.write(
            "timing.rpt",
            """| Command  : report_timing -from clk_a
Slack (VIOLATED) : -0.128ns
  Source:     =A+5
  Destination: <script>alert(0)</script>
  Path Type: Recovery (Max at Slow Process Corner)
  Clock Path Skew: -0.135ns
""",
        )
        r = read_bundle(src)
        self.assertTrue(r.violated)
        self.assertEqual(r.paths[0].skew, -0.135)
        self.assertTrue(r.warnings)
        self.assertIn("释放", r.paths[0].tip)
        out = timing_export(self.root, r)
        self.assertNotIn("<script>", read_source(out))
        self.assertIn("'=A+5", read_source(self.root / "timing.csv"))
        self.assertRaises(FileExistsError, timing_export, self.root, r)

    def test_hold_only(self):
        # Clock table order from a missing setup group. A blank WNS stays blank.
        names = [
            "From Clock",
            "To Clock",
            "WNS(ns)",
            "TNS(ns)",
            "TNS Failing Endpoints",
            "TNS Total Endpoints",
            "WHS(ns)",
            "THS(ns)",
            "THS Failing Endpoints",
            "THS Total Endpoints",
        ]
        row = ["clk_host_long", "clk_req_long", "", "", "", "", "-0.50", "-0.50", "1", "3"]
        widths = [18, 19, 10, 10, 24, 23, 10, 10, 24, 23]

        def table_row(values):
            return "  ".join(
                s.ljust(w) if i < 2 else s.rjust(w) for i, (s, w) in enumerate(zip(values, widths))
            )

        s = "| Inter Clock Table\n" + "\n".join(
            [table_row(names), table_row(["-" * len(s) for s in names]), table_row(row)]
        )
        src = self.write("hold.rpt", s + "\n\nSlack (VIOLATED) : -0.50ns\n")
        r = read_bundle(src)
        self.assertEqual(r.groups[0]["WHS"], -0.50)
        self.assertIsNone(r.groups[0]["WNS"])
        self.assertEqual(r.groups[0]["capture"], "clk_req_long")
        self.assertTrue(r.violated)

    def test_incomplete_and_return_codes(self):
        pic = read_source(DEMO)
        s = pic[: pic.index("Timing constraints")].replace("-0.813 -1.154 3", "0.12 0.000 0")
        p = self.write("timing.rpt", s)
        self.assertFalse(read_bundle(p).violated)
        self.assertEqual(timing_command(p, self.root / "n"), 3)
        safe = self.write("met.rpt", s.replace("no_input_delay (2)", "no_input_delay (0)"))
        self.assertEqual(timing_command(safe, self.root / "m"), 0)
        partial = self.write(
            "partial.rpt", s.replace("0.924", "N/A").replace("no_input_delay (2)", "no_input_delay (0)")
        )
        self.assertEqual(timing_command(partial, self.root / "p"), 3)
        self.assertEqual(timing_command(DEMO, self.root / "v", safe), 1)
        data = json.loads(read_source(self.root / "v/timing.json"))
        self.assertEqual(data["differences"][0]["change"], -0.933)
        self.assertEqual(timing_command(self.write("bad.rpt", "x"), self.root / "b"), 2)

    def test_mismatch_and_error(self):
        a = read_bundle(DEMO)
        b = read_bundle(
            self.write(
                "other.rpt", read_source(DEMO).replace("demo_capture", "demo_v2").replace("1234", "1256")
            )
        )
        self.assertTrue(any("顶层" in m for m in differences(a, b)[1]))
        self.assertTrue(any("端点数" in m for m in differences(a, b)[1]))
        p = self.write("other_util.rpt", read_source(adjacent(DEMO)[0]).replace("demo_capture", "other"))
        self.assertRaises(ValueError, read_bundle, DEMO, [p])
        self.assertRaises(ValueError, read_bundle, self.write("bin.rpt", "data\x00x"))
        self.assertRaises(ValueError, read_bundle, self.write("xl.rpt", "1" * 16888))

    def test_cdc_table(self):
        cdc = self.write(
            "sync.rpt",
            """| Command : report_cdc
| Severity | ID | Description | Endpoints |
| Critical | CDC-1 | Missing sync stage | 3 |
| Warning | CDC-2 | Check attributes | 25 |
""",
        )
        r = read_bundle(DEMO, [cdc])
        self.assertEqual([m["count"] for m in r.rules], [3, 25])


class TimingGui(GuiCase):
    def test_ui(self):
        w = self.window()
        d = self.view(TimingDialog(w, DEMO), 1130, 754)
        until(lambda: not d.job, 30)
        self.assertEqual(d.paths.count(), 3)
        self.assertEqual(d.paths.selected().fanout, 16)
        d.query.setText("m_valid")
        self.assertEqual(d.paths.count(), 1)
        self.assertEqual(d.paths.selected().fanout, 121)
        d.query.clear()
        d.paths.sortByColumn(0, Qt.DescendingOrder)
        self.assertEqual(d.paths.selected().slack, -0.125)
        d.group.selectRow(1)
        d.drill()
        self.assertEqual(d.paths.count(), 2)
        d.refine()
        self.assertEqual(d.paths.count(), 6)
        d.load(DEMO, compare=True)
        until(lambda: not d.job)
        self.assertEqual(d.comparison.count(), 12)
        d.clear_base()
        self.assertFalse(d.previous)
        self.assertEqual(d.resources.count(), 4)
        d.search(False)
        self.assertTrue(d.term)
        self.assertEqual(d.result(), d.Accepted)
