from studio import ROOT
from studio.review import Proposal, splice
from studio.project import Project
from studio.storage import read_source
from tests.base import TempCase


class ReviewTests(TempCase):
    def setUp(self):
        super().setUp()
        self.p = Project.open(ROOT / "examples/pulse_counter")
        self.dut = self.p.root / "rtl/pulse_counter.v"
        self.tb = self.p.root / "sim/tb_pulse_counter.v"
        self.s = read_source(self.tb)
        self.memory = {self.dut: read_source(self.dut), self.tb: self.s}
        i = self.s.index(".count")
        self.edit = Proposal(self.p, "tb_pulse_counter", self.memory, self.tb, i, i + 6)

    def test_port_error_and_repair_in_memory(self):
        broken = self.edit.check(".count_extra")
        self.assertEqual(broken.after.errors, 1)
        self.assertEqual(broken.before.errors, 0)
        self.assertIn("端口名不存在", broken.render(self.p))
        self.memory[self.tb] = self.s.replace(".count", ".wrong")
        fixed = self.edit.check(".count")
        self.assertTrue(fixed.gone)
        self.assertEqual(fixed.after.errors, 0)
        self.assertEqual(fixed.before.errors, 1)
        self.assertIn("原文", fixed.render(self.p))
        self.assertEqual(read_source(self.tb), self.s)

    def test_preserve_other_open_changes(self):
        self.memory[self.dut] = self.memory[self.dut].replace("3'd0", "missing_register")
        result = self.edit.check(".count")
        self.assertTrue(result.before.errors)
        self.assertEqual(result.after.errors, result.before.errors)
        self.assertFalse(result.new)
        self.assertIn("已有", result.render(self.p))

    def test_refuse_out_of_scope_or_changed_include(self):
        self.assertRaises(InterruptedError, self.edit.check, ".other", lambda: True)
        self.assertRaisesRegex(ValueError, "include", self.edit.check, '`include "extra.vh"\n')
        self.edit.top = "tb_hold"
        self.assertRaisesRegex(ValueError, "没有参与", self.edit.check, ".other")

    def test_header_and_unicode(self):
        from tests.test_dependencies import RTL

        text = "/* 符号 🔎 */\n`define ENABLE_DATA 1\n"
        h = self.write("cfg.vh", text)
        self.write("dut.v", '`include "cfg.vh"\n' + RTL)
        proj = Project.open(self.root)
        n = len(text[:-2].encode("utf-16-le")) // 2
        self.assertEqual(splice(text, n, n + 1, "0"), text[:-2] + "0\n")
        self.assertRaises(ValueError, splice, "📊", 1, 1, "x")
        stable = Proposal(proj, "sample_ip", {h: text}, h, n, n + 1)
        self.assertEqual(stable.check("0").after.errors, 0)
        self.assertEqual(read_source(h), text)

    def test_generated_tb_is_never_saved(self):
        proposal = Proposal(
            self.p, "tb_pulse_counter", self.memory, self.dut, 0, 0, "pulse_counter", "tb_pulse_counter_ai"
        )
        s = self.s.replace("tb_pulse_counter", "tb_pulse_counter_ai")
        old = list(self.p.files)
        self.assertEqual(proposal.check(s).after.errors, 0)
        result = proposal.check(s.replace(".count", ".fake_port"))
        self.assertIn("端口名不存在", result.render(self.p))
        self.assertRaises(ValueError, proposal.check, s.replace("$finish", '$fopen("untrusted.dat")'))
        self.assertEqual(self.p.files, old)
        self.assertFalse((self.tb.parent / "tb_pulse_counter_ai.sv").exists())
