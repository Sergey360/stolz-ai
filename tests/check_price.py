"""Example trusted check. Never execute generated Python."""

import ast
import json
import sys
from pathlib import Path

data = json.load(sys.stdin.buffer)
actual = ast.parse((Path(data["root"]) / "fees.py").read_text("utf8"))
expected = ast.parse("def price(x): return round(x)")
sys.exit(int(ast.dump(actual) != ast.dump(expected)))
