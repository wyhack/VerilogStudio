from studio import ROOT
from studio.project import Project
from studio.hdl import Index
from studio.references import references
from studio.vhdl import declarations
from tests.base import TempCase


class MixedNavigation(TempCase):
    def test_formal_and_local_identifiers(self):
        project = Project.open(ROOT / "examples/mixed_gate")
        index = Index(project).scan()
        model = project.root / "models/gated_word.vhd"
        tb = project.root / "sim/tb_gated_word.sv"
        self.assertIs(index.unit("GATED_WORD"), index.unit("gated_word"))
        self.assertEqual(index.definition("gated_word", tb, 12, 6), (model, 5))
        self.assertEqual(index.definition("data_out", tb, 15, 10), (model, 9))
        self.assertEqual(index.definition("data_out", tb, 15, 24), (tb, 8))
        self.assertEqual(index.definition("DATA_OUT", model, 17, 9), (model, 9))
        self.assertEqual(index.benches(), ["tb_gated_word"])
        for path, row, col, name in [(model, 9, 11, "DATA_OUT"), (tb, 15, 10, "data_out")]:
            hits, count, _ = references(index, {}, path, row, col, name)
            self.assertEqual(count, 3, hits)
            self.assertEqual([r[0] for r in hits[model]], [9, 17])
            self.assertEqual([r[0:2] for r in hits[tb]], [(15, 10)])
        per_module, count, _ = references(index, {}, tb, 12, 6, "gated_word")
        self.assertEqual(count, 2)
        self.assertIn(tb, per_module)

    def test_multiple_entities_and_comments(self):
        text = """-- entity decoy is
library ieee;
ENTITY Sample IS
  generic (Depth : integer := 4);
  port (A, b: in std_logic; C : out std_logic);
end entity;
architecture logic of Sample is
    signal Mid : std_logic;
begin
    Mid <= A;
    C <= Mid;
end architecture;
/* entity ignored is */
entity second is
    port (Next_val : in std_logic);
end entity;
"""
        parts = list(declarations(text))
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0][3], {"sample": 3, "depth": 4, "a": 5, "b": 5, "c": 5, "mid": 8})
        self.assertEqual(parts[1][3], {"second": 14, "next_val": 15})
        first = self.write("example.vhd", text)
        second = self.write("second.vhd", text)
        self.write("top.v", "module top;\nendmodule\n")
        project = Project.open(self.root)
        self.assertIsNone(Index(project).scan().unit("sample"))
        project.options.vhdl = [project.rel(first)]
        self.assertEqual(Index(project).scan().unit("sample").path, first)
        project.options.vhdl.append(project.rel(second))
        index = Index(project).scan()
        self.assertIsNone(index.unit("sample"))
        self.assertTrue(any("同名" in i.message for i in index.issues))
