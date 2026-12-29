"""Create a disposable OpenSpec project without touching Git, a profile or the network."""

from datetime import date
from pathlib import Path

from .paths import Block, component, folder


def _write(target, text):
    with target.open("x", encoding="utf-8", newline="\n") as out:
        out.write(text.rstrip() + "\n")


def _change(root, name, purpose, cases):
    change = root / "openspec" / "changes" / name
    spec = change / "specs" / name
    spec.mkdir(parents=True)
    _write(
        change / ".openspec.yaml",
        f"schema: spec-driven\ncreated: {date.today().isoformat()}",
    )
    _write(
        change / "proposal.md",
        f"""## Why
{purpose}

## What Changes
Verify only the selected synthetic case.

## Capabilities
### New Capabilities
- `{name}`: {purpose}

### Modified Capabilities
None.

## Impact
Disposable training project only.
""",
    )
    _write(
        change / "design.md",
        """## Context
Local OpenSpec training.

## Goals / Non-Goals
Keep changes confined to the requested synthetic files. No publication.

## Decisions
Use directly observable price examples.

## Risks / Trade-offs
This exercise cannot qualify production data or real business rules.
""",
    )
    tasks = ["## 1. Training\n"]
    specs = ["## ADDED Requirements\n"]
    for ix, (title, goal, ready, when, then) in enumerate(cases, 1):
        tasks.extend(
            [
                f"- [ ] 1.{ix} {goal}",
                f"  - **Основание** — [{title}](specs/{name}/spec.md)",
                f"  - **DoR** — {ready}",
                f"  - **DoD** — {then}",
            ]
        )
        specs.append(
            f"### Requirement: {title}\nThe exercise SHALL ensure that {then}\n\n"
            f"#### Scenario: Confirm {title}\n- **WHEN** {when}\n- **THEN** {then}\n"
        )
    _write(change / "tasks.md", "\n".join(tasks))
    _write(spec / "spec.md", "\n".join(specs))


def create(path, *, price="105"):
    root = Path(path)
    if not path or not root.is_absolute() or ".." in root.parts or root == root.parent:
        raise Block("Укажите абсолютный путь к новой учебной папке")
    component(root.name)
    root = folder(str(root.parent)) / root.name
    try:
        root.mkdir(mode=0o700)
    except FileExistsError as e:
        raise Block("Учебная папка уже существует. Выберите новое имя.") from e
    (root / "openspec" / "specs").mkdir(parents=True)
    _write(root / "openspec" / "config.yaml", "schema: spec-driven")
    _write(root / "price.py", "price = 0")
    _write(root / "service.txt", f"The price is {price}.")
    for filename in ("fees.py", "retail.py"):
        _write(root / filename, "def price(x):\n    return int(x)")
    _change(
        root,
        "set-price",
        "Use a separate price in each training branch.",
        [
            (
                "Branch price",
                "Set the requested value in price.py",
                "OpenSpec.current",
                "the owner requests a number for this branch",
                "price.py contains only the requested price assignment.",
            )
        ],
    )
    _change(
        root,
        "record-price",
        "Read the service price and record one number.",
        [
            (
                "Price note",
                "Copy the number from service.txt to @note",
                "OpenSpec.current",
                "service.txt contains a price",
                "the chosen note contains only that number.",
            )
        ],
    )
    _change(
        root,
        "add-prices",
        "Round a catalog price and its receipt.",
        [
            (
                "Catalog price",
                "Replace int(x) with round(x) in fees.py",
                "OpenSpec.current",
                "a catalog price is 1.6",
                "the catalog price is 2.",
            ),
            (
                "Receipt price",
                "Replace int(x) with round(x) in retail.py",
                "1.1",
                "the same item is on one receipt",
                "the receipt price also equals 2.",
            ),
        ],
    )
    return root
