"""Simulation alternatives must remain per-run, reproducible and visible in snapshots."""

from __future__ import annotations
from dataclasses import replace
import contextlib, io
from unittest.mock import patch
from studio import ROOT
from studio.batch import batch
from studio.project import Project
from studio.runner import Snapshot
from studio.storage import json_data, read_source, digest
from studio.substitutions import Inputs, substitute, merge_data
from studio.suite import Suite, run_suite
from studio.ui.substitutions import RunInputs
from studio.ui.files import example_directory
from studio.ui.workbench import Studio
from studio.ui.suite import SuiteDialog
from tests.base import TempCase
from tests.test_ui import GuiCase, until


GRAY = ROOT / "examples/gray_variants"
OLD = "rtl/gray_encoder.v"
MODEL = "sim/gray_model.v"
MAP = OLD + " => " + MODEL


class InputsTests(TempCase):
    def setUp(self):
        super().setUp()
        self.p = Project.open(GRAY)
        self.plan = Suite.read(GRAY / "regression.json")
        self.inputs = self.plan.cases[1].inputs

    def test_validation(self):
        for entry in (
            "abc",
            None,
            "no.sv => x.sv",
            OLD + " => " + OLD,
            MAP + " => test.v",
            OLD + " => ../sim/test.v",
            MODEL + " => " + OLD,
            OLD + " => " + str(GRAY / MODEL),
            OLD + " => tools.tcl",
            OLD + " => sim/tb_gray_encoder.sv",
            OLD + " => .verilog-studio/output.v",
        ):
            with self.subTest(spec=entry):
                self.assertRaises(ValueError, substitute, self.p, [entry])
        self.assertRaises(ValueError, substitute, self.p, [MAP, MAP])
        for settings in (
            Inputs(auto_models=1),
            Inputs(resources=[True]),
            Inputs(substitutions=[""]),
            Inputs(resources=["missing.xdc"]),
            Inputs(resources=["../sim/gray.mif"]),
            Inputs(auto_models=True),
            Inputs(relax=True),
        ):
            self.assertRaises(ValueError, settings.apply, self.p, "Icarus")
        self.assertRaises(ValueError, merge_data, [], ["a.mem => sample.mem", "b.mem => sample.mem"])
        self.assertEqual(
            merge_data(["a.mem => sample.mem"], ["b.mem => sample.mem"]), ["b.mem => sample.mem"]
        )
        self.assertRaises(
            ValueError,
            Suite.parse,
            self.plan.data() | {"cases": [{"name": "t", "top": "top", "inputs": {"exec": "a"}}]},
        )

    def test_multiple_definitions_single_destination(self):
        src = read_source(GRAY / OLD)
        self.write("first.v", src)
        self.write("second.v", src.replace("gray_encoder", "second"))
        self.write("sim/all.sv", src + "\n" + src.replace("gray_encoder", "second"))
        p = Project.open(self.root)
        r = substitute(p, ["first.v => sim/all.sv", "second.v => sim/all.sv"])
        self.assertEqual(r.sources, [self.root / "sim/all.sv"])
        self.assertEqual(len(r.substitutions), 2)
        self.assertFalse(r.substitutions[0]["notes"])
        self.assertRaises(ValueError, r.save)
        self.assertFalse(p.config.exists())
        self.assertEqual(len(p.sources), 3)
        self.assertIn("second", substitute(p, ["first.v => sim/all.sv"]).substitutions[0]["notes"][0])

    def test_real_simulations(self):
        old = self.p.config.read_bytes()
        good, bad = self.plan.cases[1:]
        plan = Suite(
            "替换测试",
            [
                self.plan.cases[0],
                good,
                replace(bad, enabled=True),
                replace(self.plan.cases[0], name="恢复原始"),
            ],
        )
        self.assertEqual(Suite.parse(plan.data()), plan)
        folder, report = run_suite(self.p, plan, self.root)
        cases = report["cases"]
        self.assertEqual([c["status"] for c in cases], ["passed", "passed", "failed", "passed"])
        self.assertIn("binary=9", cases[2]["runs"][0]["marker"])
        snaps = [json_data(folder / r["runs"][0]["snapshot"]) for r in cases]
        for s in (snaps[0], snaps[3]):
            self.assertFalse(s["substitutions"])
            self.assertFalse(s["data_files"])
            self.assertIn(OLD, s["sources"].values())
            self.assertNotIn(MODEL, s["sources"].values())
        self.assertEqual(snaps[1]["substitutions"][0]["modules"], ["gray_encoder"])
        self.assertIn(MODEL, snaps[1]["sources"].values())
        self.assertNotIn(OLD, snaps[1]["sources"].values())
        self.assertEqual(snaps[1]["data_files"]["gray.hex"], digest((GRAY / "vectors/gray.hex").read_bytes()))
        self.assertNotEqual(snaps[1]["data_files"], snaps[2]["data_files"])
        self.assertEqual(old, self.p.config.read_bytes())
        self.assertNotIn(GRAY / MODEL, self.p.sources)

    def test_cli_and_binary(self):
        out = self.root / "output"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(batch(GRAY, out, substitutions=[MAP], resources=self.inputs.resources), 0)
        row = json_data(out / "summary.json")
        self.assertEqual(row["substitutions"][0]["model"], MODEL)
        self.assertEqual(row["runs"][0]["status"], "passed")
        self.write("gray_encoder.v", read_source(GRAY / OLD))
        data = b"\x00\xff" * 550000
        (self.root / "iq.bin").write_bytes(data)
        p = Project.open(self.root)
        p.options.resources = ["iq.bin => vectors/iq.raw"]
        folder = self.root / "snap"
        folder.mkdir()
        Snapshot(p, folder).create("gray_encoder", lambda: False)
        self.assertEqual((folder / "vectors/iq.raw").read_bytes(), data)
        self.assertEqual(json_data(folder / "snapshot.json")["data_files"]["vectors/iq.raw"], digest(data))

    def test_options_stay_local(self):
        target = Inputs(auto_models=True, relax=True, substitutions=[MAP])
        branch = target.apply(self.p, "XSim")
        self.assertFalse(self.p.options.xsim_relax)
        self.assertTrue(branch.options.xsim_relax)
        with patch("studio.binding.propose") as scan:
            scan.return_value.apply.return_value = branch
            config, plan = target.bind(branch, object(), lambda: False, lambda _: None)
            self.assertEqual(config, branch)
            scan.assert_called_once()
            plan.apply.assert_called_once()


class InputsWindow(GuiCase):
    def test_temporary_configuration(self):
        w = self.view(Studio(example_directory(variants=True)), 1430, 850)
        until(lambda: w.project and not w.loading)
        s = self.view(SuiteDialog(w), 1080, 680)
        self.assertEqual(len(s.rows), 3)
        r = self.view(RunInputs(w, w.project, "Icarus", s.rows[1].top, s.rows[1].inputs, once=True), 816, 630)
        r.accept()
        until(lambda: not r.job)
        self.assertIn("gray_encoder", r.info.toPlainText())
        self.assertTrue(r.isVisible())
        r.data.setPlainText("vectors/gray.hex => gray.hex")
        self.assertIsNone(r.preview)
        r.review()
        until(lambda: not r.job)
        r.sim.setChecked(True)
        r.accept()
        s.reject()
        self.assertEqual(r.result(), r.Accepted)
        self.assertFalse(r.checking)
        w.launch(False, inputs=r.value)
        until(lambda: not w.running, limit=60)
        self.assertEqual(w.batch_results[-1].status, "passed")
        self.assertIn(w.project.path(OLD), w.project.sources)
        self.assertNotIn(w.project.path(MODEL), w.project.sources)
        self.assertTrue(json_data(w.batch_results[-1].folder / "snapshot.json")["substitutions"])
