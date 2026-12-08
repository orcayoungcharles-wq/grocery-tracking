"""Shim so callers can import from meijer-parser.py (hyphenated filename).

Exports both the original parseMeijer API and parse_receipt
(app.py / test_pipeline.py).
"""
import importlib.util
import sys
from pathlib import Path

_path = Path(__file__).resolve().parent / "meijer-parser.py"
_spec = importlib.util.spec_from_file_location("meijer_parser", _path)
_mod = importlib.util.module_from_spec(_spec)
sys.modules["meijer_parser"] = _mod
_spec.loader.exec_module(_mod)

parseMeijer = _mod.parseMeijer
parse_receipt = _mod.parseMeijer  # alias used by app / pipeline
