from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys

from studio import ROOT
from studio.batch import batch
from studio.storage import json_data
from tests.base import TempCase


class BatchTests(TempCase):
    def run_batch(self, path, code=0, **args):
        with redirect_stdout(io.StringIO()):
            rc = batch(path, self.root / "reports", **args)
        self.assertEqual(rc, code)
        data = json_data(self.root / "reports" / "summary.json")
        self.assertEqual(data["exit_code"], rc)
        self.assertEqual(json_data(Path(data["report"])), data)
        return data

    def test_all_tops_and_check(self):
        demo = ROOT / "examples/pulse_counter"
        before = {p: p.read_bytes() for p in demo.rglob("*") if p.is_file()}
        data = self.run_batch(demo, all_tests=True)
        self.assertEqual(data["status"], "passed")
        self.assertEqual(len(data["runs"]), 2)
        for r in data["runs"]:
            self.assertTrue(Path(r["log"]).is_file())
            self.assertTrue(Path(r["wave"]).is_file())
            snapshot = json_data(Path(r["snapshot"]))
            self.assertEqual(snapshot["options"]["top"], r["top"])
        again = self.run_batch(demo, checking=True, tops=["tb_hold", "tb_hold"], timeout=24)
        self.assertEqual(again["status"], "checked")
        self.assertEqual(len(again["runs"]), 1)
        self.assertEqual(json_data(Path(data["report"])), data)
        self.assertEqual(before, {p: p.read_bytes() for p in demo.rglob("*") if p.is_file()})

    def test_status_timeout_and_overrides(self):
        folder = self.root / "design"
        self.write(
            "design/tb_step.sv",
            """module tb_step;
    // 检查本次命令行测试配置
    initial begin
`ifdef NEGATIVE
        $display("TEST_FAIL");
`else
        if ($test$plusargs("GOOD")) begin
            $display("TEST_PASS");
        end
`endif
        $finish;
    end

endmodule
""",
        )
        self.assertEqual(self.run_batch(folder, code=3)["status"], "inconclusive")
        self.assertEqual(self.run_batch(folder, code=1, defines=["NEGATIVE"])["status"], "failed")
        self.assertEqual(self.run_batch(folder, plusargs=["+GOOD"])["status"], "passed")
        bad = self.run_batch(folder, timeout=0, code=2)
        self.assertIn("超时", bad["error"])
        self.assertEqual(self.run_batch(folder, tops=["bad;command"], code=2)["status"], "error")
        self.assertFalse((folder / ".verilog-studio").exists())

    def test_preserve_unrelated_report(self):
        other = self.write("reports/summary.json", '{"my_file":1}')
        with redirect_stdout(io.StringIO()):
            self.assertEqual(batch(ROOT / "examples/pulse_counter", other.parent), 2)
        self.assertEqual(json_data(other), {"my_file": 1})

    def test_script_dispatch(self):
        demo = ROOT / "examples/pulse_counter"
        out = self.root / "命令行 测试"
        result = subprocess.run(
            [
                sys.executable,
                str(ROOT / "run_studio.py"),
                str(demo),
                "--batch",
                str(out),
                "--top",
                "tb_hold",
                "--check",
                "--backend",
                "Icarus",
            ],
            capture_output=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((out / "summary.json").read_text(encoding="utf-8"))["status"], "checked")
