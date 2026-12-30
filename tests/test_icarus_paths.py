"""Windows Icarus helpers have to remain usable through vvp and all exit paths."""

import os
import unittest
from unittest.mock import patch

from studio.simulate import _icarus_helpers
from tests.base import TempCase


@unittest.skipUnless(os.name == "nt", "Windows Icarus path behavior")
class HelperPaths(TempCase):
    def setUp(self):
        super().setUp()
        self.binary = self.write("工具 & simulator/bin/iverilog.exe", "fixture")
        self.write("工具 & simulator/lib/ivl/ivl.exe", "compiler")
        self.write("工具 & simulator/lib/ivl/ivlpp.exe", "preprocessor")
        self.write("工具 & simulator/lib/ivl/system.vpi", "plugin")
        self.write("工具 & simulator/lib/ivl/extra.txt", "not a compiler file")
        self.folder = self.root / "中文 & run"
        self.folder.mkdir()
        no_short_names = patch("studio.simulate.short_path", side_effect=str)
        no_short_names.start()
        self.addCleanup(no_short_names.stop)

    def test_unsafe_tool_directory(self):
        with _icarus_helpers(str(self.binary), self.folder, lambda: None) as args:
            self.assertEqual(args[0], "-B")
            self.assertRegex(args[1], r"^vs_ivl_[a-z0-9_]+$")
            temp = self.folder / args[1]
            self.assertEqual({f.name for f in temp.iterdir()}, {"ivl.exe", "ivlpp.exe", "system.vpi"})
            self.assertEqual((temp / "system.vpi").read_text(), "plugin")
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(self.binary.read_text(), "fixture")

    def test_cancel_while_preparing_and_after_launch(self):
        for before in (True, False):
            with self.subTest(before=before):
                def cancel():
                    if before:
                        raise InterruptedError()

                with self.assertRaises(InterruptedError):
                    with _icarus_helpers(str(self.binary), self.folder, cancel):
                        raise InterruptedError()
                self.assertEqual(list(self.folder.iterdir()), [])

    def test_short_path_and_ordinary_installation_do_not_copy(self):
        with patch("studio.simulate.short_path", return_value=r"C:\PROGRA~1\iverilog\lib\ivl"):
            with _icarus_helpers(str(self.binary), self.folder, lambda: None) as args:
                self.assertEqual(args, ["-B", r"C:\PROGRA~1\iverilog\lib\ivl"])
        for binary in (None, r"C:\iverilog\bin\iverilog.exe"):
            with _icarus_helpers(binary, self.folder, lambda: None) as args:
                self.assertEqual(args, [])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_shared_parent_uses_relative_path(self):
        relative = self.binary.parent.parent / "nested" / "run"
        relative.mkdir(parents=True)
        with _icarus_helpers(str(self.binary), relative, lambda: None) as args:
            self.assertEqual(args[0], "-B")
            self.assertEqual((relative / args[1]).resolve(), self.binary.parent.parent / "lib/ivl")
        self.assertEqual(list(relative.iterdir()), [])

    def test_user_supplied_tool_with_no_sibling_ivl(self):
        other = self.write("alternate tools/commands/driver.exe", "driver")
        with _icarus_helpers(str(other), self.folder, lambda: None) as args:
            self.assertEqual(args, [])
        self.assertEqual(list(self.folder.iterdir()), [])
