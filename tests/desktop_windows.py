"""Isolated GPUI windows with an optional real Chromium peer. Never uses the user's profile."""

import argparse
import contextlib
import json
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from desktop import build, shell_trial, trial
from tests.project import fixture, structured_gate, verify_gate
from tests.test_runtime import agent
from workbench import server, workspace


class Windows(shell_trial.Client):
    def state(self, test=None):
        end = time.monotonic() + 15
        while True:
            state = self.send("mw-list")["info"]
            windows = {w["number"]: w for w in state["windows"]}
            if all(w["ready"] and not w["pending"] for w in windows.values()) and (
                test is None or test(state["active"], windows)
            ):
                return state["active"], windows
            if time.monotonic() > end:
                raise TimeoutError(state)

    def at(self, n, test=None):
        return self.state(lambda _, rows: n in rows and (not test or test(rows[n])))[1][
            n
        ]

    def step(self, n, cmd):
        self.send(f"mw-{n}-{cmd}")

    def add(self, n, cmd):
        _, old = self.state()
        start = time.perf_counter()
        if n is None:
            self.send("mw-new")
        else:
            self.step(n, cmd)
        active, current = self.state(lambda a, rows: a not in old and a in rows)
        self.step(active, "paint")
        elapsed = time.perf_counter() - start
        assert len(current) == len(old) + 1 and set(old) <= set(current)
        return active, current[active], elapsed

    def drop(self, n):
        self.step(n, "close")
        return self.state(lambda _, rows: n not in rows)


@contextlib.contextmanager
def laboratory(binary, output, *, count=30, history=300):
    with tempfile.TemporaryDirectory(prefix="stolz-windows-") as directory:
        base = Path(directory).resolve()
        target = build.target(sys.platform, build.platform.machine())
        files = build.sources(build.PRODUCTS["workbench"], build.ROOT)
        files.extend(
            (n, build.safe_path(build.ROOT, n))
            for n in ("desktop/__init__.py", "desktop/session.py")
        )
        program, _ = build.package(base, target, binary, [], files)
        with trial.laboratory(base, count=count, history=history) as (
            home,
            key,
            service,
        ):
            service.app.argv = agent("analysis")
            log = Counter()
            original = server.api

            def traced(instance, method, data):
                log[method] += 1
                return original(instance, method, data)

            output.mkdir(parents=True, exist_ok=True)
            with patch.object(server, "api", traced):
                start = time.perf_counter()
                client = Windows(program, home, output / "gui", "windows")
                try:
                    client.wait("ready")
                    client.start_seconds = time.perf_counter() - start
                    yield client, service, key, base, log
                    if client.proc.poll() is None:
                        client.send("quit")
                    assert not client.proc.wait(10)
                    assert service.app.store.get(key)["id"] == key
                finally:
                    shell_trial.stop(client.proc)


def navigation(client, service, key, base, log):
    app = service.app
    first, items = client.state()
    assert len(items) == 1 and items[first]["text"] == trial.DRAFT
    assert items[first]["id"] == key
    client.step(first, "shot")
    group, row, _ = client.add(first, "group")
    assert row["target"]["kind"] == "project" and key in row["items"]
    client.step(group, "shot")
    picker, row, _ = client.add(first, "keyboard")
    assert row["target"]["kind"] == "picker" and not row["id"]
    client.step(picker, "search")
    client.at(picker, lambda w: w["query"] == "А")
    client.step(picker, "picker")
    client.step(picker, "choose")
    client.at(picker, lambda w: w["target"]["kind"] == "project")
    fourth, row, _ = client.add(None, "new")
    assert row["target"]["kind"] == "picker" and not row["id"]
    other = next(c["id"] for c in app.store.cards() if c["id"] != key)
    client.step(fourth, "select-" + other)
    client.at(fourth, lambda w: w["id"] == other)
    client.step(fourth, "shot")
    client.step(group, "activate")
    client.state(lambda a, _: a == group)
    client.second()
    active, items = client.state()
    assert active == group and len(items) == 4 and items[first]["text"] == trial.DRAFT
    client.step(first, "notice")
    client.state(lambda a, _: a == first)
    assert client.at(first)["text"] == trial.DRAFT
    assert not app.store.cards([key])[0]["seen"], (
        "hidden lab surfaces cannot read events"
    )
    assert log["new"] == log["message"] == log["control"] == 0
    workspace.api(
        app, "settings", {"values": {"language": "en", "scale": 150}, "revision": 0}
    )
    for n in items:
        client.step(n, "sync")
    client.state(
        lambda _, rows: all(
            w["scale"] == 150 and w["language"] == "en" for w in rows.values()
        )
    )
    client.step(first, "narrow")
    time.sleep(0.18)
    client.step(first, "compact")
    assert client.at(picker)["query"] == "А"
    assert client.at(first)["text"] == trial.DRAFT
    client.drop(first)
    client.second()
    active, rows = client.state()
    assert active in rows and len(rows) == 3 and rows[fourth]["id"] == other
    client.send("suspend")
    client.until(lambda r: r["suspended"], "suspend")
    if sys.platform == "win32":
        client.send("display")
        time.sleep(0.25)
        assert client.send("inspect")["suspended"]
    client.send("resume")
    client.until(lambda r: not r["suspended"], "resume")
    print(
        "Native picker, project, keyboard, labels, focus, second launch, shared settings, close, resume OK"
    )

    with structured_gate(), verify_gate():
        root = base / "Example"
        root.mkdir()
        fixture(root, 2)
        staged = app.submit(
            {
                "root": str(root),
                "mode": "analysis",
                "route": "cli",
                "goal": "Review all prices",
                "change": "add-prices",
                "split": "auto",
            }
        )
        app.drive(staged)
        app.drive(staged)
        task = app.store.get(staged)
        node = task["plan"]["items"][1]["id"]
        assert node != task.get("focus")
        client.step(fourth, "sync")
        client.at(fourth)
        client.step(fourth, "select-" + staged)
        client.at(fourth, lambda w: w["id"] == staged)
        client.step(fourth, "records-plan")
        client.step(fourth, "stages")
        stage, row, _ = client.add(fourth, "stage")
        assert row["preview"] and row["node"] == node and row["id"] == staged
        client.step(stage, "shot")
        client.step(fourth, "records-back")
        client.drop(stage)
        assert app.store.get(staged).get("focus") == task.get("focus")
        print(
            "Native non-active stage is read-only and does not change the root selection OK"
        )


def closing(client, service, key, base, log):
    """DC03–DC04. Run only on a disposable two-window service."""
    first, _ = client.state()
    second, row, _ = client.add(first, "current")
    assert row["text"] == trial.DRAFT
    client.step(first, "stop-open")
    client.at(first, lambda w: w["reviewStop"])
    client.step(second, "compose-mark")
    client.at(second, lambda w: w["composing"] and w["dirty"])
    client.step(first, "stop-confirm")
    client.at(first, lambda w: w["blockedStop"])
    assert not service.app.closing
    client.step(first, "stop-cancel")
    client.at(first, lambda w: w["stopHidden"])
    client.step(second, "close-window")
    held = client.at(second, lambda w: w["guard"])
    assert held["text"] == trial.DRAFT + "я"
    client.step(second, "close-no")
    client.step(second, "compose-end")
    saved = client.at(second, lambda w: not w["dirty"] and not w["composing"])
    assert saved["draft"] > row["draft"]
    assert saved["text"] == held["text"]

    # A different task saves while this one has unsaved local input.
    other = next(c["id"] for c in service.app.store.cards() if c["id"] != key)
    client.step(first, "select-" + other)
    client.at(first, lambda w: w["id"] == other)
    if sys.platform == "win32":
        client.step(second, "late-mark")
    else:
        client.step(second, "compose-mark")
        client.step(second, "close-window")
    held = client.at(second, lambda w: w["guard"] and w["composing"])
    client.step(second, "close-no")
    client.step(first, "type")
    client.at(first, lambda w: w["text"] == "!" and not w["dirty"] and w["draft"] > 0)
    client.step(second, "disconnect")
    client.send("mw-exit")
    stayed = client.at(second, lambda w: w["guard"] and w["offline"])
    assert stayed["text"] == held["text"] and stayed["dirty"]
    client.step(second, "close-no")
    client.step(second, "close-window")
    client.at(second, lambda w: w["guard"])
    client.step(second, "close-yes")
    client.state(lambda _, rows: list(rows) == [first])
    assert not log["message"] and not log["control"] and not service.app.closing
    print("DC03/DC04: composition, late input, cross-window guard, offline close and separate save OK")


def mixed(client, service, key, base, log):
    from playwright.sync_api import expect, sync_playwright

    from tests.windows_browser import link
    from workbench import questions

    app = service.app
    first, items = client.state()
    second, row, _ = client.add(first, "current")
    assert row["text"] == items[first]["text"] == trial.DRAFT
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1390, "height": 867})
        page.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(service.origin + "/")
                else route.abort()
            ),
        )
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(service.url)
        entry = page.locator("#entry")
        expect(entry).to_have_value(trial.DRAFT)
        assert page.title() not in {f"{i} · Stolz AI" for i in (first, second)}
        page.screenshot(path=client.folder / "browser.png")

        with page.expect_response("**/api/draft") as saved:
            entry.fill("Версия из браузера")
        assert saved.value.ok
        client.step(first, "type")
        client.at(first, lambda w: w["conflict"])
        client.step(first, "compare")
        clash = client.at(first, lambda w: w["other"])
        assert (
            clash["text"] == trial.DRAFT + "!"
            and clash["other"]["body"] == "Версия из браузера"
        )
        client.step(first, "clash")
        client.step(first, "keep-local")
        mine = client.at(first, lambda w: not w["dirty"] and not w["conflict"])
        assert mine["text"] == trial.DRAFT + "!"
        client.step(second, "type")
        client.at(second, lambda w: w["conflict"])
        client.step(second, "compare")
        client.at(second, lambda w: w["other"])
        client.step(second, "reload")
        client.at(second, lambda w: not w["dirty"] and not w["conflict"])
        assert not log["message"] and not log["control"]
        print(
            "Two Rust editors and Chromium: explicit conflict choices, one common marker sequence OK"
        )

        other = next(c["id"] for c in app.store.cards() if c["id"] != key)
        item = app.store.get(other)
        questions.pending(item, questions.normalized([{"question": trial.QUESTION}]))
        item["question"]["auto"] = False
        item["state"] = "blocked"
        app.store.save(item, "question", trial.QUESTION)
        client.step(second, "select-" + other)
        client.at(second, lambda w: w["question"] == item["question"]["id"])
        client.step(first, "activate")
        client.step(second, "notice")
        client.state(lambda a, _: a == second)
        link(page, other).click()
        expect(page.locator("#asked")).to_contain_text(trial.QUESTION)
        client.step(second, "type")
        client.at(second, lambda w: not w["dirty"] and w["text"] == "!")
        # Reload before answering so Chromium legitimately claims the latest revision.
        page.reload()
        expect(page.locator("#entry")).to_have_value("!")
        entry.fill("Весь месяц")
        with page.expect_response("**/api/control") as decision:
            page.locator("#send").click()
        assert decision.value.ok
        client.step(second, "sync")
        retained = client.at(second, lambda w: w["conflict"] and w["detached"])
        assert retained["text"] == "!" and retained["dirty"]
        client.step(second, "send")
        assert len(app.store.get(other)["decisions"]) == 1
        assert log["control"] == 1 and not log["message"]
        client.step(second, "blocked")
        client.send("mw-exit")
        client.at(second, lambda w: w["guard"])
        assert len(client.state()[1]) == 2
        client.step(second, "close-no")
        assert client.at(second)["text"] == "!"
        client.step(second, "reload")
        client.at(second, lambda w: not w["conflict"] and not w["question"])
        assert not errors, errors
        browser.close()
        print(
            "One real answer, second draft protected, exit cancelled, stale submit suppressed OK"
        )


def measure(roots, log, *, wait=time.sleep, seconds=12):
    from desktop.compare import Samples

    batch = Samples({"client": roots, "service": [], "agent": []})
    wait(0.7)
    before = log.copy()
    batch.start()
    try:
        wait(seconds + 0.3)
    finally:
        stats = batch.stop()
    values = stats["groups"]["client"]
    return {
        "elapsed": round(stats["seconds"], 2),
        "samples": stats["cuts"],
        "gaps": stats["gaps"],
        "lowerBound": stats["lowerBound"],
        "residentMiB": round(values["residentMiB"]["median"], 1),
        "p95MiB": round(values["residentMiB"]["p95"], 1),
        "images": stats["images"]["client"],
        "privateMiB": round(values["privateMiB"]["median"], 1),
        "cpuCorePercent": round(values["cpuOneCorePercent"], 2),
        "processes": stats["processes"]["client"],
        "calls": dict(log - before),
    }


def resources(client, service, key, base, log):
    """Short smoke measurements. They cannot establish production performance budgets."""
    from playwright.sync_api import sync_playwright

    from desktop import compare
    from tests.windows_browser import launch

    result = {"native": {}, "browser": {}}

    def observe(group, label, roots, **kwargs):
        if group == "native":
            client.send("mw-measure")
        sample = measure(roots, log, **kwargs)
        result[group][label] = sample
        print(group, label, json.dumps(sample), flush=True)
        return sample

    native = result["native"]
    native["firstSeconds"] = client.start_seconds
    first, _ = client.state()
    roots = [client.proc.pid]
    added = []
    native["addedSeconds"] = []
    for count in (1, 2, 4):
        while len(added) < count - 1:
            n, row, duration = client.add(first, "current")
            assert row["text"] == trial.DRAFT
            native["addedSeconds"].append(duration)
            added.append(n)
        sample = observe("native", f"open{count}", roots)
        assert 1 <= sample["calls"].get("workspace", 0) <= 5, sample
        # On Windows each helper may also have an OS console host or a Python launcher.
        assert sample["processes"] == native["open1"]["processes"], sample
        assert log["native-trial"] == 2, log
    client.send("suspend")
    client.until(lambda r: r["suspended"], "suspend")
    assert not observe("native", "suspended4", roots)["calls"].get("workspace")
    begin = time.perf_counter()
    client.send("resume")
    client.until(lambda r: not r["suspended"], "resume")
    client.state(
        lambda _, rows: (
            len(rows) == 4 and all(w["text"] == trial.DRAFT for w in rows.values())
        )
    )
    native["resumeSeconds"] = time.perf_counter() - begin
    for n in added:
        client.drop(n)
    observe("native", "returned1", roots)
    native["growth"] = []
    for _ in range(5):
        cycle = [client.add(first, "current")[0] for _ in range(3)]
        for n in cycle:
            client.drop(n)
        native["growth"].append(measure(roots, log, seconds=2)["residentMiB"])
    client.close()
    parked = observe("native", "parked", roots)
    assert parked["processes"] < native["open1"]["processes"] and not parked[
        "calls"
    ].get("workspace")
    client.send("quit")
    assert client.proc.wait(10) == 0

    with (
        sync_playwright() as pw,
        compare.web(pw, service.url, time.perf_counter()) as (page, ms, roots, version),
    ):
        web = result["browser"]
        web.update(firstSeconds=ms / 1000, version=version, addedSeconds=[], growth=[])
        tabs = [page]

        def delay(seconds):
            page.wait_for_timeout(seconds * 1000)

        def extra():
            start = time.perf_counter()
            other = launch(page, page.locator("#openWindow"))
            other.locator("#entry").wait_for()
            other.wait_for_function(
                "() => document.querySelector('#entry').value.length > 0"
            )
            assert other.locator("#entry").input_value() == trial.DRAFT
            web["addedSeconds"].append(time.perf_counter() - start)
            return other

        for count in (1, 2, 4):
            while len(tabs) < count:
                tabs.append(extra())
            assert all(tab.evaluate("!document.hidden") for tab in tabs)
            observe("browser", f"open{count}", roots, wait=delay)
        for tab in tabs:
            tab.evaluate("""() => {
                Object.defineProperty(document, 'hidden', { value: true, configurable: true });
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
        assert not observe("browser", "simulatedHidden4", roots, wait=delay)[
            "calls"
        ].get("workspace")
        begin = time.perf_counter()
        for tab in tabs:
            with tab.expect_response("**/api/workspace"):
                tab.evaluate("""() => {
                    delete document.hidden;
                    document.dispatchEvent(new Event('visibilitychange'));
                }""")
            assert tab.locator("#entry").input_value() == trial.DRAFT
        web["resumeSeconds"] = time.perf_counter() - begin
        for tab in tabs[1:]:
            tab.close()
        observe("browser", "returned1", roots, wait=delay)
        for _ in range(5):
            cycle = [extra() for _ in range(3)]
            for tab in cycle:
                tab.close()
            web["growth"].append(
                measure(roots, log, wait=delay, seconds=2)["residentMiB"]
            )
    assert not log["new"] and not log["control"] and not log["message"]
    print("Measurements", json.dumps(result), flush=True)


def repeated(client, service, key, base, log):
    import psutil

    from desktop.metrics import MIB, distribution

    original, _ = client.state()
    family = psutil.Process(client.proc.pid)
    samples = []
    opens = []
    previous = log["native-trial"]
    for turn in range(31):
        if turn:
            extra = []
            for _ in range(3):
                n, row, duration = client.add(original, "current")
                assert row["text"] == trial.DRAFT
                extra.append(n)
                opens.append(duration)
            for n in extra:
                client.drop(n)
        assert client.at(original)["text"] == trial.DRAFT
        assert log["native-trial"] == previous
        time.sleep(0.35 if turn % 5 else 1.5)
        processes = [family, *family.children(recursive=True)]
        sample = {
            "round": turn,
            "handles": family.num_handles()
            if sys.platform == "win32"
            else family.num_fds(),
            "private": round(
                sum(getattr(p.memory_info(), "private", 0) for p in processes) / MIB, 1
            ),
            "resident": round(
                sum(p.memory_full_info().uss for p in processes) / MIB, 1
            ),
            "threads": family.num_threads(),
            "children": len(processes) - 1,
        }
        samples.append(sample)
        if turn % 5 == 0:
            print("After", json.dumps(sample), flush=True)
    client.close()
    time.sleep(1.7)
    print(
        "Repeated",
        json.dumps(
            {
                "samples": samples,
                "opens": distribution(opens),
                "parkedHandles": family.num_handles()
                if sys.platform == "win32"
                else family.num_fds(),
            }
        ),
    )


def run(binary, output, case):
    with laboratory(binary, output) as lab:
        {
            "navigation": navigation,
            "mixed": mixed,
            "closing": closing,
            "resources": resources,
            "repeated": repeated,
        }[case](*lab)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--case",
        choices=("navigation", "mixed", "closing", "resources", "repeated"),
        default="navigation",
    )
    args = parser.parse_args()
    run(args.binary.resolve(strict=True), args.output.resolve(), args.case)
