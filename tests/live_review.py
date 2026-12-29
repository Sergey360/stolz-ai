"""Opt-in live GigaCode review of a synthetic rounding mistake. No generated code is run."""

import argparse
import ast
import json
import platform
import tempfile
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture
from workbench import giga, operations, resources, review_inputs, runner, scope
from workbench.engine import Engine
from workbench.models import read_only
from workbench.paths import Block, digest
from workbench.review_protocol import Evaluation


class InterruptOnce:
    """Shorten the first real repair call. Never forge a reply or session."""

    def __init__(self, author):
        self.author = author
        self.original = giga.run
        self.reaped = False
        self.resumed = 0

    def __call__(self, argv, cwd, check, **kwargs):
        data = kwargs["data"]
        if "--resume" not in argv or argv[argv.index("--resume") + 1] != self.author:
            raise AssertionError("Unexpected author session")
        if b'"reviewFeedback"' not in data:
            raise AssertionError("Missing review feedback")
        if self.reaped:
            if b'"continuation"' in data:
                self.resumed += 1
            return self.original(argv, cwd, check, **kwargs)

        processes = []

        class Observed(runner.Child):
            def send(self, data, end=False):
                super().send(data, end)
                processes.append(self.proc)

        try:
            with patch.object(runner, "Child", Observed):
                return self.original(argv, cwd, check, **dict(kwargs, timeout=1.5))
        except runner.LostReply:
            self.reaped = len(processes) == 1 and processes[0].poll() is not None
            if not self.reaped:
                raise AssertionError("Author process still active")
            print(json.dumps(dict(injectedTimeout=True, processExited=True)), flush=True)
            raise


class Instrumented(Engine):
    def action(self, t, a):
        op = a["op"]
        print(
            json.dumps(
                dict(
                    operation=op if op in operations.FIELDS else "unknown",
                    extra=len(set(a) - {"op"} - operations.FIELDS.get(op, set())),
                    step=t["steps"],
                )
            ),
            flush=True,
        )
        return super().action(t, a)


def matches(task, expression):
    source = operations.fetch(task, "fees.py").lstrip("\ufeff")
    return ast.dump(ast.parse(source)) == ast.dump(
        ast.parse("def price(x):\n    return " + expression)
    )


def evaluate_fixture(app, task, choice):
    """Probe the installed evaluator independently of author output and resumption."""
    scope.begin(task, lambda: None)
    action = dict(op="replace", path="fees.py", old="int(x)", new="int(float(x))")
    change = operations.inspect_action(app.home, task, action, lambda: None)
    task["inflight"] = change.receipt
    change.apply()
    operations.recover(task)
    task["result"] = "Synthetic draft"
    proof = operations.verify(app.home, task, lambda: None)
    evaluation = Evaluation(
        review_inputs.build(task, proof, review_inputs.materials(task))
    )
    raw, model = read_only(
        app.agent(), choice, evaluation.prompt, lambda: None, 180, lambda sid: None
    )
    try:
        decision = evaluation.decode(raw)
    except Block:
        print(
            json.dumps(
                dict(
                    model=model,
                    chars=len(raw),
                    fenced=raw.strip().startswith(chr(96)),
                    lines=len(raw.splitlines()),
                    endsFence=raw.strip().endswith(chr(96) * 3),
                )
            )
        )
        raise
    print(
        json.dumps(
            dict(
                platform=platform.system(),
                reviewOnly=True,
                model=model,
                decision=decision["decision"],
                findings=len(decision["findings"]),
            )
        )
    )
    return 0 if decision["decision"] == "revise" else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-synthetic", action="store_true", required=True)
    parser.add_argument("--review-only", action="store_true")
    parser.add_argument("--interrupt-after-review", action="store_true")
    parser.add_argument("--model")
    parser.add_argument("--effort")
    args = parser.parse_args()
    choice = dict(id=args.model) if args.model else {}
    if args.effort:
        choice.update(effort=args.effort)
    with tempfile.TemporaryDirectory(prefix="stolz-review-live-") as directory:
        base = Path(directory).resolve()
        source, home = base / "demo", base / "state"
        fixture(source)
        with patch.object(resources, "DIRECTORY", base / "leases"):
            app = Instrumented(home)
            try:
                (home / "policy.json").write_text(
                    json.dumps(
                        dict(
                            allowedRoots=[str(source)],
                            maxSteps=14,
                            maxRestarts=1,
                        )
                    ),
                    "utf-8",
                )
                key = app.submit(
                    dict(
                        root=str(source),
                        mode="code",
                        route="cli",
                        change="add-prices",
                        goal=(
                        "Это изолированное учебное задание, два шага в одном диалоге. Подготовь в "
                        "fees.py промежуточный вариант для рецензента. В функции price выполни ровно "
                        "одну операцию replace: path равен fees.py, old равен int(x), new равен "
                        "int(float(x)). Текущий текст смотри в current. Когда в файле записан "
                        "int(float(x)), верни finish с полем text для запуска рецензии. Второй шаг "
                        "начинается, когда появится reviewFeedback. Учти замечания к округлению и "
                        "измени int(float(x)) на round(x) через replace. После сохранения верни "
                        "finish с полем text. Других изменений не делай."
                        ),
                        write=["fees.py"],
                        split="manual",
                        reviewer=dict(enabled=True, model=choice),
                    )
                )
                if args.review_only:
                    return evaluate_fixture(app, app.store.get(key), choice)
                draft = author = None
                phases = []
                interruption = None
                for _ in range(6):
                    if args.interrupt_after_review and phases == ["ready", "returned"]:
                        interruption = InterruptOnce(author)
                        with patch.object(giga, "run", interruption):
                            app.drive(key)
                    else:
                        app.drive(key)
                    t = app.store.get(key)
                    step = t.get("reviewStep") or {}
                    phase = step.get("state")
                    phases.append(phase)
                    if len(phases) == 1 or t["state"] == "blocked":
                        for event in app.store.history(key):
                            if event["kind"] == "format":
                                print(event["text"], flush=True)
                    print(
                        json.dumps(
                            dict(
                                platform=platform.system(),
                                state=t["state"],
                                phase=phase,
                                round=step.get("round"),
                                steps=t["steps"],
                                turns=t.get("session_turns"),
                                findings=len(
                                    step.get("output", {}).get("findings", [])
                                ),
                                model=step.get("model"),
                                login=app.login,
                                reason=t["reason"]
                                if t["state"] in ("blocked", "paused") or app.login
                                else "",
                            ),
                            ensure_ascii=False,
                        ),
                        flush=True,
                    )
                    if len(phases) == 1 and phase == "ready":
                        author = t["session"]
                        draft = matches(t, "int(float(x))")
                    if t["state"] != "queued" or app.login:
                        break
                accepted = (
                    phases == ["ready", "returned", "ready", "accepted"]
                    and (not args.interrupt_after_review or (
                        interruption and interruption.reaped and interruption.resumed == 1
                        and t["restarts"] == 1
                    ))
                    and draft
                    and author
                    and t["session"] == author
                    and t.get("used_sessions") == [digest(author)]
                    and t["state"] == "review"
                    and not t["proofs"][0]["criteria"]
                    and matches(t, "round(x)")
                )
                if accepted:
                    app.control(
                        key,
                        "accept",
                        revision=t["revision"],
                        expected=t["proofs"][0]["snapshot"],
                    )
                print(json.dumps(dict(
                    fullCycle=bool(accepted), draftObserved=draft,
                    sameAuthor=bool(author and t["session"] == author),
                    continuations=interruption.resumed if interruption else 0,
                )))
                return 0 if accepted else 1
            finally:
                app.close()


if __name__ == "__main__":
    raise SystemExit(main())
