from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from studio import ROOT


class TempCase(unittest.TestCase):
    def setUp(self):
        work = ROOT / "outputs" / "unittest"
        work.mkdir(parents=True, exist_ok=True)
        self._dir = TemporaryDirectory(dir=work)
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def write(self, name, text, encoding="utf-8"):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(text.encode(encoding))
        return path
