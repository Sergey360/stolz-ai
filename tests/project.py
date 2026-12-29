"""Small, self-contained OpenSpec projects. No access to a developer checkout."""

from pathlib import Path
from unittest.mock import patch


def fixture(root, count=1, *, explicit=True):
    root = Path(root)
    base = root / "openspec" / "changes" / "add-prices"
    specs = base / "specs" / "prices"
    specs.mkdir(parents=True)
    (root / "openspec" / "specs").mkdir()
    (root / "openspec" / "config.yaml").write_text("schema: spec-driven\n", "utf-8")
    (base / ".openspec.yaml").write_text(
        "schema: spec-driven\ncreated: 2026-01-01\n", "utf-8"
    )
    (base / "proposal.md").write_text(
        "## Why\nPrices must be reproducible.\n\n## What Changes\nCheck rounding.\n\n"
        "## Capabilities\n### New Capabilities\n- `prices`: round prices\n\n"
        "### Modified Capabilities\nNone\n\n## Impact\nOnly the local example.\n",
        "utf-8",
    )
    (base / "design.md").write_text(
        "## Context\nPrices.\n\n## Goals / Non-Goals\nNo publication.\n"
        "\n## Decisions\nUse local checks.\n\n## Risks / Trade-offs\nNone.\n",
        "utf-8",
    )
    tasks = ["## 1. Prices\n"]
    spec = ["## ADDED Requirements\n"]
    for i in range(1, count + 1):
        name = f"Price for region {i}"
        tasks.append(f"- [ ] 1.{i} Check region {i} rounding")
        if explicit:
            tasks += [
                f"  - **Основание** — [{name}](specs/prices/spec.md)",
                "  - **DoR** — OpenSpec.current",
                f"  - **DoD** — Confirm observed value for region {i}.",
            ]
        spec.append(
            f"### Requirement: {name}\nService SHALL handle region {i}.\n\n"
            f"#### Scenario: Example {i}\n- **WHEN** a price for region {i} is 1.6\n"
            f"- **THEN** region {i} displays 2\n"
        )
    (base / "tasks.md").write_text("\n".join(tasks) + "\n", "utf-8")
    (specs / "spec.md").write_text("\n".join(spec), "utf-8")
    (root / "fees.py").write_text("def price(x):\n    return int(x)\n", "utf-8")
    return base


def structured_gate():
    """Only substitute external process validation. Parsing, scope and checks stay live."""
    return patch.multiple("workbench.scope", spec_gate=lambda *args: dict(remaining=1))


def verify_gate():
    return patch("workbench.operations.spec_gate", return_value={"remaining": 1})
