"""Full PF03 run on Windows. The service, client and producer have separate PIDs.

Use a --features lab executable. The opt-in --notices requests two neutral OS
notifications in a disposable profile. No system input or user path is read.
"""

import argparse
import collections
import contextlib
import json
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from desktop import build, compare, shell_trial, trial
from workbench import questions, server


def publish(command, pipe, steps):
    with command, pipe:
        if command.recv():
            trial.produce(pipe.send, pieces=steps)
            command.recv()


def serve(control, events, base, steps):
    with (
        control,
        events,
        trial.laboratory(base, count=100, history=300) as (_, key, service),
    ):
        store = service.app.store
        a, b = [v["id"] for v in store.cards() if v["id"] != key][:2]
        with store.mutex, store.db:
            store.db.execute("UPDATE cards SET seen=stamp")
        for task_id in (key, a, b):
            task = store.get(task_id)
            task.update(state="manual", result="")
            store.save(task)
        job = store.get(key)
        emitted = []
        calls = collections.Counter()
        api = server.api

        def measured(instance, method, data):
            reply = api(instance, method, data)
            if instance is service:
                calls[method] += 1
                if method == "desktop-feed" and reply.get("notice"):
                    emitted.append(reply["notice"]["kind"])
            return reply

        with patch.object(server, "api", measured):
            control.send(key)
            if control.recv() != "start":
                return
            calls.clear()
            job["state"] = "running"
            while (message := events.recv()) is not None:
                seq, text = message
                job["steps"] = seq
                store.save(job, "read", text)
                if seq == steps // 4:
                    waiting = store.get(a)
                    questions.pending(
                        waiting, questions.normalized([{"question": trial.QUESTION}])
                    )
                    store.save(waiting, "question", trial.QUESTION)
                elif seq == steps // 2:
                    finished = store.get(b)
                    finished.update(
                        state="done",
                        result="Готово",
                        generation=finished["generation"] + 1,
                    )
                    store.save(finished, "result", "Готово")
                elif seq == steps * 3 // 4:
                    store.notify(b)
            job["state"] = "manual"
            store.save(job)
            control.send("complete")
            if control.recv() != "report":
                return
            inbox = store.attention()
            expected = [i["id"] for i in inbox] == [a, b] and bool(
                store.get(a).get("question")
            )
            control.send({"events": emitted, "calls": dict(calls), "inbox": expected})
            if control.recv() != "pages":
                return
            before = None
            count = pages = 0
            remaining = steps
            while True:
                page = store.page(key, before)
                if not page["items"]:
                    raise ValueError("Unexpected empty history page")
                for event in reversed(page["items"]):
                    if remaining:
                        if not event["text"].startswith(f"Строка {remaining} · "):
                            raise ValueError("Missing or repeated history item")
                        remaining -= 1
                pages += 1
                count += len(page["items"])
                before = page["items"][0]["n"]
                if not page["more"]:
                    break
            control.send({"pages": pages, "total": count, "remaining": remaining})
            control.recv()


def request(pipe, value, deadline=15):
    pipe.send(value)
    if not pipe.poll(deadline):
        raise TimeoutError(value)
    return pipe.recv()


def exercise(program, base, notices, short):
    steps = 240 if short else 18000
    mp = compare.MP
    stream, writer = mp.Pipe(False)
    control, owner_end = mp.Pipe()
    gate, producer_end = mp.Pipe()
    owner = mp.Process(target=serve, args=(owner_end, stream, base, steps))
    producer = mp.Process(target=publish, args=(producer_end, writer, steps))
    owner.start()
    producer.start()
    for channel in (owner_end, writer, stream, producer_end):
        channel.close()
    try:
        if not control.poll(20):
            raise TimeoutError("service")
        key = control.recv()
        client = shell_trial.Client(
            program, base / "profile", base / "view", "background"
        )
        try:
            client.wait("ready")
            client.ready(key)
            if notices:
                client.send("toggle")
                client.until(lambda r: r["enabled"], "enable")
            client.close()
            time.sleep(2 if short else 30)
            samples = compare.Samples(
                {
                    "client": [client.proc.pid],
                    "service": [owner.pid],
                    "agent": [producer.pid],
                }
            )
            samples.start()
            try:
                gate.send(True)
                if request(control, "start", steps / 10 + 60) != "complete":
                    raise RuntimeError("Producer failed")
                time.sleep(4)
                status = client.send("inspect")
                first = request(control, "report")
            finally:
                cost = samples.stop()
            if (
                not first["inbox"]
                or first["events"] != (["question", "result"] if notices else [])
                or status["view"]
                or status["counts"]["questions"] != 1
                or first["calls"].get("workspace")
                or first["calls"].get("history")
            ):
                raise RuntimeError("Background delivery: " + json.dumps(first))
            opened = client.send("show")
            client.ready(key)
            history = request(control, "pages")
            if history["remaining"] or history["total"] != 300 + steps:
                raise RuntimeError("Loss of history")
            if notices:
                client.send("toggle")
                client.until(lambda r: not r["enabled"], "disable")
            client.send("quit")
            if client.proc.wait(10):
                raise RuntimeError("Exit failed")
            return {
                "steps": steps,
                "background": first,
                "history": history,
                "metrics": cost,
                "restored": opened["info"]["seconds"],
            }
        finally:
            shell_trial.stop(client.proc)
    finally:
        for pipe in gate, control:
            with contextlib.suppress(OSError):
                pipe.send(False)
            pipe.close()
        for proc in producer, owner:
            proc.join(5)
            if proc.is_alive():
                proc.terminate()
                proc.join(5)


def run(binary, notices=False, short=False):
    if sys.platform != "win32":
        raise SystemExit("Windows counters are required.")
    with tempfile.TemporaryDirectory(prefix="stolz-background-") as root:
        base = Path(root).resolve()
        target = build.target(sys.platform, build.platform.machine())
        inputs = build.sources(build.PRODUCTS["workbench"], build.ROOT)
        inputs.extend(
            (n, build.safe_path(build.ROOT, n))
            for n in ("desktop/__init__.py", "desktop/session.py")
        )
        program, _ = build.package(base, target, binary, [], inputs)
        return exercise(program, base, notices, short)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--short",
        action="store_true",
        help="24 s functional run without performance attribution",
    )
    parser.add_argument(
        "--notices",
        action="store_true",
        help="Request neutral OS notifications during the test",
    )
    args = parser.parse_args()
    print(json.dumps(run(args.binary.resolve(strict=True), args.notices, args.short)))
