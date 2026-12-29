"""MX02. The same ten outcomes, budgets, failure and checks in both modes."""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate, verify_gate
from tests.test_runtime import agent
from workbench.engine import Engine
from workbench.operations import Mutation
from workbench.paths import digest
from workbench.providers import Dialog


class PairedRun(unittest.TestCase):
    def measure(self, split):
        with (
            tempfile.TemporaryDirectory(prefix="stolz-pair-") as directory,
            structured_gate(),
            verify_gate(),
        ):
            temp = Path(directory).resolve()
            project = temp / "project"
            home = temp / "home"
            targets = ["fees.py", "retail.py", *(f"region{n}.py" for n in range(3, 11))]
            base = fixture(project, len(targets))
            tasks = base / "tasks.md"
            body = tasks.read_text("utf-8")
            for n, name in enumerate(targets, 1):
                if n > 1:
                    (project / name).write_text(
                        "def price(x):\n    return int(x)\n", "utf-8"
                    )
                body = body.replace(
                    f"Check region {n} rounding", f"Correct the price in {name}"
                )
                if n > 1:
                    body = body.replace(
                        f"OpenSpec.current\n  - **DoD** — Confirm observed value for region {n}.",
                        f"1.{n - 1}\n  - **DoD** — Confirm observed value for region {n}.",
                    )
            tasks.write_text(body, "utf-8")
            app = Engine(home, agent("regions"))
            try:
                python = Path(sys.executable).resolve()
                rule = dict(
                    argv=[
                        str(python),
                        "-IB",
                        str(Path(__file__).with_name("rounding_observer.py").resolve()),
                    ],
                    sha256=digest(python.read_bytes()),
                )
                (home / "policy.json").write_text(
                    json.dumps(
                        dict(
                            maxSteps=50,
                            maxRestarts=1,
                            checks={"rounding": rule},
                            requiredCheck="rounding",
                            allowedRoots=[str(project)],
                        )
                    ),
                    "utf-8",
                )
                key = app.submit(
                    dict(
                        root=str(project),
                        goal="No publishing. Correct each listed price.",
                        mode="code",
                        route="cli",
                        change="add-prices",
                        write=targets,
                        split=split,
                    )
                )
                actions = []
                calls = []
                apply = Mutation.apply
                ask = Dialog.ask

                def lose_ack(mutation):
                    apply(mutation)
                    actions.append(mutation.path.name)
                    if len(actions) == 5:
                        raise OSError("injected loss of write acknowledgement")

                def counts(dialog, prompt, before):
                    calls.append(len(prompt))
                    return ask(dialog, prompt, before)

                start = time.perf_counter()
                interventions = 0
                with (
                    patch.object(Mutation, "apply", lose_ack),
                    patch.object(Dialog, "ask", counts),
                ):
                    for _ in range(20):
                        item = app.store.get(key)
                        if (
                            item.get("inflight")
                            and item["state"] == "blocked"
                            and not interventions
                        ):
                            self.assertEqual(len(actions), 5)
                            app.close()
                            app = Engine(home, agent("regions"))
                            app.control(key, "resume")
                            interventions += 1
                        elif item["state"] != "queued":
                            break
                        app.drive(key)
                t = app.store.get(key)
                self.assertEqual(t["state"], "done", t["reason"])
                self.assertEqual(interventions, 1)
                self.assertEqual(actions, targets)
                self.assertEqual(len(t["used_sessions"]), 10 if split == "auto" else 1)
                self.assertEqual(t["restarts"], 0)
                self.assertFalse(t.get("compaction"))
                entries = (t.get("plan") or {}).get("items", [])
                self.assertTrue(all(i["state"] == "verified" for i in entries))
                proofs = (
                    [i["evidence"] for i in entries]
                    if entries
                    else [t["proofs"][-1]["criteria"]]
                )
                self.assertEqual(len({k for p in proofs for k in p}), 10)
                self.assertEqual(len(calls), 30 if entries else 21)
                return dict(
                    split=split,
                    checks=sum(len(p) for p in proofs),
                    steps=t["steps"],
                    calls=len(calls),
                    characters=sum(calls),
                    sessions=len(t["used_sessions"]),
                    writes=len(actions),
                    resume=interventions,
                    seconds=round(time.perf_counter() - start, 2),
                )
            finally:
                app.close()

    def test_equal_obligations_and_lost_receipt(self):
        for split in ("manual", "auto"):
            with self.subTest(split=split):
                result = self.measure(split)
                if __name__ == "__main__":
                    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    unittest.main()
