"""Verilog Studio desktop workbench."""

import sys
from pathlib import Path

VERSION = "2.2.0"
ROOT = Path(__file__).resolve().parent.parent
if not getattr(sys, "frozen", False) and (ROOT / ".deps").is_dir():
    sys.path.insert(0, str(ROOT / ".deps"))
