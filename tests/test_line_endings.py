"""Deterministic tests for mixed line breaks during source editing."""

from random import Random
from pathlib import Path
import unittest

from studio.storage import Document, _endings


def normalize(s):
    return s.replace("\r\n", "\n").replace("\r", "\n")


class Roundtrip(unittest.TestCase):
    def verify(self, original, edited):
        eol, marks = _endings(original)
        doc = Document(Path("layout.txt"), normalize(original), "utf-8", eol, "", marks)
        self.assertEqual(doc.disk_text(doc.text), original)
        self.assertEqual(normalize(doc.disk_text(edited)), edited)

    def test_mixed_paste_insert_delete(self):
        rng = Random(153)
        choices = ["\r", "\n", "\r\n", "q", "数据", "\u00a0", "\u2029", "X", "\n\n", "🌊"]
        for _ in range(6000):
            text = "".join(rng.choice(choices) for _ in range(rng.randrange(0, 60)))
            lines = normalize(text).split("\n")
            for _ in range(rng.randrange(1, 9)):
                if lines and rng.randrange(2):
                    del lines[rng.randrange(len(lines))]
                else:
                    lines.insert(rng.randrange(len(lines) + 1), rng.choice(["", "中文", "X", "\u2028"]))
            self.verify(text, "\n".join(lines))

    def test_large_document_preserves_line_count(self):
        text = "x\r\n\na\r" * 55000
        stable = normalize(text)
        self.assertEqual(stable.count("\n"), 165000)
        for edited in ("new\n" + stable, stable[2:], stable + "\n", stable[:-3]):
            self.verify(text, edited)

    def test_empty_lines_can_never_collapse(self):
        for a in ("\n", "\r\n", "\r"):
            for b in ("\n", "\r\n", "\r"):
                original = "a" + a + "b" + b + "c"
                for changed in ["a\n\nc", "\n\n", "\n\n\n", "one", "", "a\nb\nc\n"]:
                    self.verify(original, changed)
