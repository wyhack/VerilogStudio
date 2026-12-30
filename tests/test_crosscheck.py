import json
from studio.crosscheck import crosscheck
from studio.project import Project
from studio.runner import Result, Snapshot
from studio.storage import json_data, save_json
from tests.base import TempCase


WAVE = """$timescale 1ns $end
$scope module tb_main $end
$var wire 1 ! clk $end
$var wire 2 % code [1:0] $end
$var wire 1 + ready $end
$upscope $end
$enddefinitions $end
#0
0!
b00 %
1+
#5
1!
b10 %
#10
0!
b11 %
"""


class CrossChecks(TempCase):
    def pair(self, other=WAVE, hash_b="same"):
        pair = []
        for tool, content, source_hash in (("Icarus", WAVE, "same"), ("XSim", other, hash_b)):
            run_dir = self.root / tool
            wave = self.write(f"{tool}/sample.vcd", content)
            pair.append(Result("tb_main", tool, "仿真", run_dir, status="passed", wave=wave))
            save_json(
                run_dir / "snapshot.json",
                {
                    "top": "tb_main",
                    "sources": {"src/vs00000.sv": "tb.sv"},
                    "data_files": {},
                    "options": {"backend": tool, "top": "tb_main", "defines": ["TEST=1"]},
                    "sha256_utf8_lf": {"src/vs00000.sv": source_hash},
                },
            )
        return pair

    def test_actual_snapshots_share_dialect_plan_but_reject_drift(self):
        self.write("design/tb_main.v", "module tb_main;\nendmodule\n")
        self.write("design/data.hex", "0f\n")
        project = Project.open(self.root / "design")
        project.options.top = "tb_main"
        project.options.resources = ["data.hex"]
        a, b = self.pair()
        for result in (a, b):
            project.options.backend = result.backend
            Snapshot(project, result.folder).create("tb_main", lambda: False)
        manifest = b.folder / "snapshot.json"
        recorded = json_data(manifest)
        self.assertEqual(recorded["xsim_types"], {"src/vs00000.v": "sv"})
        self.assertEqual(json_data(a.folder / "snapshot.json")["xsim_types"], recorded["xsim_types"])
        self.assertEqual(crosscheck(a, b).state, "matched")
        for field, changed in (
            ("xsim_types", {"src/vs00000.v": "verilog"}),
            ("data_files", {"data.hex": "different"}),
            ("options", {**recorded["options"], "defines": ["TEST=1"]}),
            ("options", {**recorded["options"], "plusargs": ["+SEED=7"]}),
            ("compiled", []),
        ):
            with self.subTest(field=field, changed=changed):
                save_json(manifest, {**recorded, field: changed})
                self.assertEqual(crosscheck(a, b).state, "unknown")

    def test_different_units_and_unchecked(self):
        a, b = self.pair(WAVE.replace("1ns", "1ps").replace("#5\n", "#5000\n").replace("#10\n", "#10000\n"))
        report = crosscheck(a, b)
        self.assertEqual(report.state, "matched")
        self.assertEqual((report.points, len(report.rows)), (7, 3))
        b.status = "complete"
        self.assertEqual(crosscheck(a, b).state, "unchecked")
        b.status = "failed"
        self.assertEqual(crosscheck(a, b).state, "failed")
        a.top = "other"
        self.assertEqual(crosscheck(a, b).state, "unknown")

    def test_first_difference_and_report(self):
        a, b = self.pair(WAVE.replace("b10 %", "b00 %").replace("#10\n0!", "#10\n1!"))
        report = crosscheck(a, b)
        self.assertEqual(report.state, "different")
        self.assertEqual(report.rows[0].first_fs, 5000000)
        self.assertEqual(report.rows[0].name, "tb_main.code")
        self.assertIn("XSim", report.rows[0].detail)
        report.write()
        data = json.loads((b.folder / "crosscheck.json").read_text(encoding="utf-8"))
        self.assertEqual(data["signals"][0]["differences"], 1)

    def test_mismatch_refusal_and_cancellation(self):
        self.assertEqual(crosscheck(*self.pair(hash_b="changed")).state, "unknown")
        for variant in [
            WAVE + "#15\n",
            WAVE.replace("1+", ""),
            WAVE.replace("ready", "ready2"),
            WAVE.replace("2 % code", "3 % code"),
        ]:
            self.assertEqual(crosscheck(*self.pair(variant)).state, "incomplete")
        self.assertEqual(crosscheck(*self.pair("bad")).state, "unknown")
        self.assertRaises(InterruptedError, crosscheck, *self.pair(), cancel=lambda: True)
