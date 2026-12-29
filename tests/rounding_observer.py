"""Independent check for the temporary price exercise. Never execute the generated code."""

import ast
import json
import sys
from pathlib import Path


def main():
    job = json.load(sys.stdin)
    root = Path(job["root"])
    candidates = {1: "fees.py", 2: "retail.py"}
    for n in range(3, 31):
        name = f"region{n}.py"
        if (root / name).is_file():
            candidates[n] = name
    expected = ast.parse("def price(x):\n    return round(x)")
    criteria = job.get("criteria", [])
    targets = {
        n: name
        for n, name in candidates.items()
        if not criteria
        or any(c["when"] == f"a price for region {n} is 1.6" for c in criteria)
    }
    if not targets:
        return 2
    for name in targets.values():
        actual = ast.parse((root / name).read_text(encoding="utf-8-sig"))
        if ast.dump(actual) != ast.dump(expected) or round(1.6) != 2:
            return 2
    observed = [
        c["id"]
        for n in targets
        for c in criteria
        if c["method"] == "check"
        and c["when"] == f"a price for region {n} is 1.6"
        and c["then"] == f"region {n} displays 2"
    ]
    print(json.dumps(dict(snapshot=job["snapshot"], passed=observed)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
