"""Opt-in native system integration tests. Only ever run against a disposable lab.

Use a --features lab binary. The actual OS menu and shortcut are present during
the test. No global input is simulated. The click targets our message receiver.
"""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from desktop import build, metrics, trial
from workbench import questions


class Client:
    def __init__(self, exe, home, folder, scenario):
        self.home = home
        self.exe = exe
        self.scenario = scenario
        self.folder = folder
        self.proc = self.start(self.folder)

    def start(self, folder):
        folder.mkdir()
        return subprocess.Popen(
            [
                str(self.exe),
                "--home",
                str(self.home),
                "--lab",
                str(folder),
                "--scenario",
                self.scenario,
            ],
            stdin=subprocess.DEVNULL,
            cwd=folder,
            **trial.hidden(),
        )

    def wait(self, name, timeout=22):
        leaf = self.folder / name
        end = time.perf_counter() + timeout
        while not leaf.exists():
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"Native client exited with {self.proc.returncode} before {name}"
                )
            if time.perf_counter() > end:
                raise TimeoutError(name)
            time.sleep(0.01)
        return leaf

    def send(self, command):
        tmp = self.folder / "next"
        tmp.write_text(command, "ascii")
        tmp.replace(self.folder / "command")
        leaf = self.wait("result.json")
        # Windows may expose the result name before the writer releases its
        # rename handle. Retry only the failed read or release, never the action.
        def available(operation):
            deadline = time.monotonic() + 1
            while True:
                try:
                    return operation()
                except PermissionError:
                    if sys.platform != "win32" or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.01)

        data = json.loads(available(leaf.read_bytes))
        available(leaf.unlink)
        if data.get("name") != command:
            raise RuntimeError("Unexpected response to " + command)
        return data

    def until(self, condition, label):
        end = time.perf_counter() + 18
        while True:
            result = self.send("inspect")
            if condition(result):
                return result
            if time.perf_counter() >= end:
                status = {k: v for k, v in result.items() if k != "info"}
                raise TimeoutError(label + " " + str(status))

    def close(self):
        self.send("close")
        self.until(lambda r: not r["view"], "close")

    def ready(self, key):
        row = self.until(
            lambda r: r["info"] and r["info"]["loaded"] and r["info"]["id"] == key,
            "draft",
        )
        if row["info"]["text"] != trial.DRAFT or row["info"]["offline"]:
            raise RuntimeError("The original draft must be available")
        return row

    def second(self):
        self.launches = getattr(self, "launches", 0) + 1
        guest = self.start(self.folder / f"second-{self.launches}")
        try:
            if guest.wait(12):
                raise RuntimeError("Second client refused activation")
        finally:
            stop(guest)


def stop(proc):
    if proc.poll() is None:
        proc.kill()
        proc.wait(6)


def lifecycle(client, store, key):
    before = client.ready(key)
    if not before["online"] or not before["tray"] or before["enabled"]:
        raise RuntimeError("Initial state")
    client.close()
    client.second()
    client.ready(key)
    client.send("refresh")
    client.until(lambda r: r["tray"], "re-register")
    client.send("suspend")
    client.until(lambda r: r["suspended"], "suspend")
    client.send("resume")
    client.until(lambda r: not r["suspended"], "resume")
    if before["shortcut"]:
        client.close()
        client.send("hotkey")
        client.ready(key)
    client.send("keys")
    client.until(lambda r: not r["shortcut"], "disable shortcut")
    client.send("keys")
    client.until(lambda r: r["shortcut"] == before["shortcut"], "restore shortcut")
    result = {
        "second": True,
        "reset": True,
        "resume": True,
        "hotkey": before["shortcut"],
    }
    if sys.platform == "win32":
        # Only the Windows lab deliberately requests an OS notice. No silent
        # macOS authorization prompt from a command-line test.
        client.send("toggle")
        client.until(lambda r: r["enabled"], "enable notices")
        client.close()
        other = next(c["id"] for c in store.cards() if c["id"] != key)
        item = store.get(other)
        questions.pending(item, questions.normalized([{"question": trial.QUESTION}]))
        item["question"]["auto"] = False
        store.save(item, "question", trial.QUESTION)
        expected = item["question"]["id"]
        client.send("pulse")
        client.until(
            lambda r: r["counts"]["questions"] == 1 and r["notice"], "submit OS notice"
        )
        client.send("toast")
        client.until(
            lambda r: (
                r["info"]
                and r["info"]["id"] == other
                and r["info"]["question"] == expected
            ),
            "open question",
        )
        if store.get(other)["question"]["id"] != expected:
            raise RuntimeError("A click cannot resolve a question")
        client.send("toggle")
        client.until(lambda r: not r["enabled"] and not r["notice"], "disable notices")
        result["neutralDeliveryRequest"] = True
        result["syntheticClick"] = True
    return result


def repeat(client, key):
    from desktop.compare import Samples

    batch = Samples({"client": [client.proc.pid], "service": [], "agent": []})
    durations = []
    growth = []
    for _ in range(30):
        client.close()
        batch.cut()
        growth.append(
            sum(p.resident for p in batch.cuts[-1].processes.values()) / metrics.MIB
        )
        durations.append(client.send("show")["info"]["seconds"])
        client.ready(key)
    return {"open": metrics.distribution(durations), "closedMiB": growth}


def observe(client, store, key):
    from desktop.compare import Samples

    batch = Samples({"client": [client.proc.pid], "service": [], "agent": []})
    stream = client.scenario == "background"
    client.close()
    time.sleep(30)
    steps = 18000 if stream else 0
    batch.start()
    try:
        if stream:
            anchor = time.monotonic()
            task = store.get(key)
            task["state"] = "running"
            for seq in range(1, steps + 1):
                task["steps"] = seq
                store.save(task, "read", f"Обновление отчёта {seq}")
                time.sleep(max(0, anchor + seq * 0.1 - time.monotonic()))
            task["state"] = "done"
            store.save(task, "result", "Итоги готовы")
        else:
            time.sleep(600)
        time.sleep(2)
    finally:
        series = batch.stop()
    after = client.send("show")
    client.ready(key)
    return {
        "metrics": series["groups"]["client"],
        "gaps": series["gaps"],
        "elapsed": series["seconds"],
        "samples": series["cuts"],
        "lowerBound": series["lowerBound"],
        "stream": steps,
        "restored": after["info"]["seconds"],
    }


def run(binary, case):
    with tempfile.TemporaryDirectory(prefix="stolz-panel-") as root:
        base = Path(root).resolve()
        target = build.target(sys.platform, build.platform.machine())
        inputs = build.sources(build.PRODUCTS["workbench"], build.ROOT)
        inputs.extend(
            (n, build.safe_path(build.ROOT, n))
            for n in ("desktop/__init__.py", "desktop/session.py")
        )
        program, _ = build.package(base, target, binary, [], inputs)
        with trial.laboratory(base, count=100, history=300) as (home, key, service):
            client = Client(program, home, base / "gui", case)
            try:
                client.wait("ready")
                if case == "shell":
                    result = lifecycle(client, service.app.store, key)
                elif case == "cycles":
                    result = repeat(client, key)
                else:
                    result = observe(client, service.app.store, key)
                client.send("quit")
                if client.proc.wait(10):
                    raise RuntimeError("Nonzero exit")
                service.app.store.get(key)
                return result
            finally:
                stop(client.proc)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--case", choices=("shell", "cycles", "quiet", "background"), default="shell"
    )
    args = parser.parse_args()
    print(json.dumps(run(args.binary.resolve(strict=True), args.case)))
