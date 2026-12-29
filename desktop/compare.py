"""Developer benchmark for synthetic Windows profiles. Never accepts a user's profile.

Run from source with the optional psutil and Playwright tools already installed.
The normal offline build and all standard-library tests are independent of them.
"""

import argparse
import contextlib
import json
import multiprocessing as mp
import os
import platform
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

from desktop import build, metrics, trial
from workbench import VERSION, server

CLOCK = time.perf_counter
MP = mp.get_context("spawn")
SAMPLE = (" добавь разбивку по дням 📝" * 10)[:200]


def producer(command, stream):
    with command, stream:
        if command.recv():
            trial.produce(stream.send)
            command.recv()


def serve(control, stream, folder, count, history, reuse):
    """Keep measurement/automation overhead outside service and client groups."""
    with (
        control,
        stream,
        trial.laboratory(folder, count=count, history=history, reopen=reuse) as (
            _,
            key,
            service,
        ),
    ):
        original = server.Handler.send
        counts = {"bodyBytes": 0, "calls": 0, "snapshots": 0, "full": 0, "history": 0}
        lock = threading.Lock()

        def measured(handler, code, body, mime="application/json"):
            if handler.server is service:
                with lock:
                    counts["bodyBytes"] += len(body)
                    counts["calls"] += 1
                    if handler.path == "/api/workspace":
                        counts["snapshots"] += 1
                        if b'"reset":true' in body:
                            counts["full"] += 1
                    if handler.path == "/api/history":
                        counts["history"] += 1
            return original(handler, code, body, mime)

        with patch.object(server.Handler, "send", measured):
            control.send(service.url)
            while True:
                request = control.recv()
                if request == "exit":
                    break
                if request == "stream":
                    trial.consume(service.app, key, stream.recv)
                    continue
                if request == "result":
                    t = service.app.store.get(key)
                    page = service.app.store.page(key)
                    control.send(
                        {
                            "answer": bool(
                                t.get("decisions")
                                and "Месяц" in t["decisions"][-1]
                                and "!" in t["decisions"][-1]
                                and not t.get("question")
                            ),
                            "events": page["total"],
                            "issued": t["steps"],
                        }
                    )
                    continue
                if request == "reset":
                    with lock:
                        for k in counts:
                            counts[k] = 0
                control.send(counts.copy())


def finish(proc):
    proc.join(timeout=5)
    if proc.is_alive():
        proc.terminate()
        proc.join(5)
    if proc.exitcode != 0:
        raise RuntimeError("The test process did not exit cleanly.")


@contextlib.contextmanager
def laboratory(folder, *, case, reuse=False, timeout=15):
    count, history = (1000, 10000) if case == "stress" else (100, 300)
    ready, ctl = MP.Pipe()
    receive, send = MP.Pipe(duplex=False)
    guardian, agent = MP.Pipe()
    owner = MP.Process(target=serve, args=(ctl, receive, folder, count, history, reuse))
    emitter = (
        MP.Process(target=producer, args=(agent, send)) if case == "stream" else None
    )
    if emitter:
        emitter.start()
    start = CLOCK()
    owner.start()
    ctl.close()
    agent.close()
    receive.close()
    send.close()
    begun = False
    try:
        if not ready.poll(timeout):
            raise TimeoutError("Fixture startup exceeded the deadline")
        url = ready.recv()

        def call(name):
            nonlocal begun
            ready.send(name)
            if name == "stream":
                guardian.send(True)
                begun = True
                return None
            if not ready.poll(5):
                raise TimeoutError("No response from test service")
            return ready.recv()

        yield start, url, call, owner.pid, emitter.pid if emitter else None
    finally:
        if emitter:
            with contextlib.suppress(OSError):
                guardian.send(False)
        guardian.close()
        with contextlib.suppress(OSError):
            ready.send("exit")
        ready.close()
        if emitter and begun and emitter.is_alive():
            emitter.join(1)
            if emitter.is_alive():
                # On a client failure stop only this disposable generator.
                emitter.terminate()
                emitter.join(2)
                if owner.is_alive():
                    owner.terminate()
                    owner.join(2)
                raise RuntimeError("Aborted synthetic input")
        if emitter:
            finish(emitter)
        finish(owner)


class Samples:
    def __init__(self, roots):
        self.roots = roots
        self.cuts = []
        self.end = threading.Event()
        self.kinds = {group: set() for group in metrics.GROUPS}
        self.sampler = threading.Thread(target=self.collect)

    def cut(self):
        import psutil

        now = CLOCK()
        rows = {}
        complete = True
        for group, roots in self.roots.items():
            for pid in roots:
                try:
                    root = psutil.Process(pid)
                    procs = [root, *root.children(recursive=True)]
                except psutil.Error:
                    complete = False
                    continue
                for proc in procs:
                    try:
                        key = (proc.pid, proc.create_time())
                        with proc.oneshot():
                            native = proc.memory_info()
                            private = getattr(native, "private", None)
                            uss = proc.memory_full_info().uss
                            cpu = proc.cpu_times()
                            self.kinds[group].add(proc.name())
                        if private is None:
                            complete = False
                        rows[key] = metrics.Measurement(
                            group, uss, private or 0, cpu.user + cpu.system
                        )
                    except (psutil.Error, AttributeError, OSError):
                        complete = False
        self.cuts.append(metrics.Cut(now, rows, complete))

    def collect(self):
        start = CLOCK()
        while True:
            self.cut()
            delay = max(0, start + len(self.cuts) - CLOCK())
            if self.end.wait(delay):
                return

    def start(self):
        self.sampler.start()

    def stop(self):
        self.end.set()
        self.sampler.join(5)
        if self.sampler.is_alive():
            raise TimeoutError("Measurements did not finish")
        result = metrics.resources(self.cuts, exclusive=False)
        result["images"] = {g: sorted(k) for g, k in self.kinds.items()}
        result["processes"] = {
            g: max(
                (sum(r.group == g for r in c.processes.values()) for c in self.cuts),
                default=0,
            )
            for g in metrics.GROUPS
        }
        return result


def remaining(start):
    seconds = 15 - (CLOCK() - start)
    if seconds <= 0:
        raise TimeoutError("Window readiness deadline")
    return seconds


@contextlib.contextmanager
def web(pw, url, start, *, channel=None):
    import psutil
    from playwright.sync_api import expect

    own = psutil.Process()
    old = {p.pid for p in own.children(recursive=True)}
    with pw.chromium.launch(headless=True, channel=channel, timeout=remaining(start) * 1000) as browser:
        page = browser.new_page(
            viewport={"width": 1180, "height": 800},
            device_scale_factor=1.25,
            color_scheme="dark",
            locale="ru-RU",
            service_workers="block",
        )
        page.set_default_timeout(10000)
        page.goto(url, timeout=remaining(start) * 1000)
        expect(page.locator("#entry")).to_have_value(
            trial.DRAFT, timeout=remaining(start) * 1000
        )
        expect(page.locator("#entry")).to_be_editable(timeout=remaining(start) * 1000)
        expect(page.locator(".taskLink.active")).to_contain_text(
            trial.GOAL, timeout=remaining(start) * 1000
        )
        expect(page.locator("#report table")).to_be_visible(
            timeout=remaining(start) * 1000
        )
        expect(page.locator("#report pre")).to_be_visible(
            timeout=remaining(start) * 1000
        )
        entry = page.locator("#entry")
        entry.focus(timeout=remaining(start) * 1000)
        expect(entry).to_be_focused(timeout=remaining(start) * 1000)
        latency = (CLOCK() - start) * 1000
        new = {p.pid: p for p in own.children(recursive=True) if p.pid not in old}
        roots = [pid for pid, p in new.items() if p.ppid() not in new]
        if not roots:
            raise RuntimeError("Unknown browser process tree")
        yield page, latency, roots, browser.version


def startup(pw, program, folder, url, when, client):
    if client == "browser":
        with web(pw, url, when) as (_, ms, _, _):
            return ms
    # Take the sample when the first usable frame is drawn, before window shutdown.
    with subprocess.Popen(
        [str(program), "--smoke", "--home", str(folder / "profile")],
        cwd=program.parent,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        **trial.hidden(),
    ) as child:
        samples = []

        def read_ready():
            if child.stdout.readline(80).strip() == b"STOLZ_READY":
                samples.append((CLOCK() - when) * 1000)

        listener = threading.Thread(target=read_ready)
        listener.start()
        try:
            code = child.wait(timeout=remaining(when))
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=4)
            listener.join(2)
        if code or len(samples) != 1:
            raise RuntimeError("Missing or invalid editor readiness")
        return samples[0]


def launches(pw, program, folder, case, n, clients):
    """Cold includes service construction, warm reuses one live owner across clients."""
    rows = {name: [] for name in clients}
    with contextlib.ExitStack() as stack:
        if case == "warm":
            _, url, *_ = stack.enter_context(laboratory(folder, case=case))
        else:
            with trial.laboratory(folder, count=100, history=300):
                pass
        for turn in range(n):
            for name in clients if turn % 2 == 0 else clients[::-1]:
                ms = None
                try:
                    if case == "warm":
                        ms = startup(pw, program, folder, url, CLOCK(), name)
                    else:
                        with laboratory(folder, case=case, reuse=True) as (
                            when,
                            url,
                            *_,
                        ):
                            ms = startup(pw, program, folder, url, when, name)
                except Exception as exc:  # noqa: BLE001 - keep failed launches in the distribution.
                    print(
                        "Launch failed:",
                        case,
                        name,
                        turn + 1,
                        type(exc).__name__,
                        flush=True,
                    )
                    ms = None
                rows[name].append(ms)
    return {
        name: dict(firstMs=times[0], **metrics.readiness(case, times))
        for name, times in rows.items()
    }


def wait_for_file(proc, leaf, deadline):
    while not leaf.exists():
        if proc.poll() is not None or CLOCK() > deadline:
            raise TimeoutError("Native fixture did not become ready")
        time.sleep(0.015)


def run_native(program, home, out, case, call, roots):
    args = [str(program), "--home", str(home), "--lab", str(out), "--scenario", case]
    start = CLOCK()
    with subprocess.Popen(
        args, cwd=program.parent, stdin=subprocess.DEVNULL, **trial.hidden()
    ) as proc:
        try:
            if case in ("stream", "idle"):
                wait_for_file(proc, out / "ready", start + 15)
                sample = Samples(dict(roots, client=[proc.pid]))
                call("reset")
                sample.start()
                try:
                    if case == "stream":
                        call("stream")
                    else:
                        time.sleep(601)
                        (out / "stop").touch()
                    code = proc.wait(timeout=83)
                finally:
                    cost = sample.stop()
            else:
                cost = None
                code = proc.wait(timeout=45)
            if code:
                raise RuntimeError("Native exercise failed")
            result = json.loads((out / "metrics.json").read_text("utf8"))
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=6)
    if cost:
        result["cost"] = cost
    return result


def web_stress(page, out):
    from playwright.sync_api import expect

    for i in range(8):
        page.locator('[data-act="more"]').first.click()
        expect(page.locator(".taskLink")).to_have_count(min(1000, (i + 2) * 120))
    unique = page.locator(".taskLink").evaluate_all(
        "els=>new Set(els.map(e=>e.dataset.id)).size"
    )
    expect(page.locator("#flow li[data-n]")).to_have_count(60)
    for count in (120, 180, 240):
        page.locator('[data-act="earlier"]').first.click()
        expect(page.locator("#flow li[data-n]")).to_have_count(count)
    entry = page.locator("#entry")
    entry.press("End")
    page.keyboard.insert_text("?")
    expect(entry).to_have_value(trial.DRAFT + "?")
    page.screenshot(path=out / "stress.png")
    if unique != 1000:
        raise RuntimeError("Repeated cards")
    return {"uniqueTasks": unique, "events": 10000, "previousPages": 3, "pageSize": 60}


def web_stream(page, out):
    from playwright.sync_api import expect

    entry = page.locator("#entry")
    entry.press("Control+End")
    deadline = CLOCK()
    samples = []
    progress = []
    expected = trial.DRAFT
    for i, ch in enumerate(SAMPLE):
        time.sleep(max(0, deadline + 0.285 * i - CLOCK()))
        start = CLOCK()
        page.keyboard.insert_text(ch)
        result = entry.evaluate(
            "(el)=>new Promise(resolve=>requestAnimationFrame(()=>resolve(el.value)))"
        )
        ms = (CLOCK() - start) * 1000
        expected += ch
        if result != expected:
            raise RuntimeError("Text was lost or reordered")
        samples.append(ms)
        if i in (35, 70, 110, 150, 190):
            latest = page.locator("#flow li[data-n]").evaluate_all(
                "els=>Math.max(0,...els.map(e=>Number(e.dataset.n)))"
            )
            if latest <= (progress[-1] if progress else 300):
                raise RuntimeError("Starved stream")
            progress.append(latest)
    expect(page.locator("#asked")).to_have_text(trial.QUESTION, timeout=12000)
    expect(entry).to_have_value("")
    page.locator("#pick-1").check()
    entry.fill("!")
    page.screenshot(path=out / "question.png")
    page.locator("#send").click()
    expect(page.locator("#asked")).to_have_count(0, timeout=12000)
    expect(entry).to_have_value(expected, timeout=12000)
    page.screenshot(path=out / "after.png")
    return {"answer": True, "draft": True, "times": samples, "progress": progress}


def run_web(pw, url, out, case, call, roots):
    with web(pw, url, CLOCK()) as (page, _, pids, version):
        page.screenshot(path=out / "browser.png")
        result = {
            "version": version,
            "devicePixelRatio": page.evaluate("window.devicePixelRatio"),
        }
        if case == "stress":
            result.update(web_stress(page, out))
        else:
            sample = Samples(dict(roots, client=pids))
            call("reset")
            sample.start()
            try:
                if case == "idle":
                    page.wait_for_timeout(601000)
                elif case == "stream":
                    call("stream")
                    result.update(web_stream(page, out))
                else:
                    raise ValueError(case)
            finally:
                result["cost"] = sample.stop()
    return result


def exercise(pw, program, folder, client, case, out):
    out.mkdir()
    with laboratory(folder, case=case, timeout=60) as (_, url, call, service, agent):
        roots = {"service": [service], "agent": [agent] if agent else []}
        if client == "browser":
            data = run_web(pw, url, out, case, call, roots)
        else:
            data = run_native(program, folder / "profile", out, case, call, roots)
        traffic = call("traffic")
        data["traffic"] = traffic
        if case == "stream":
            final = call("result")
            if not final["answer"] or final["events"] < 902 or final["issued"] != 600:
                raise RuntimeError("Incomplete question or stream")
            data["final"] = final
            data["input"] = metrics.readiness("input", data.pop("times"))
        if "cost" in data:
            data["memory"] = metrics.limits(
                data["cost"],
                "idle" if case == "idle" else "visible",
                repeated_full_reads=traffic["full"],
            )
        return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--binary", type=Path, help="Local test build compiled with --features lab"
    )
    parser.add_argument("--out", type=Path, required=True, help="New output folder")
    parser.add_argument(
        "--client", choices=("browser", "native", "both"), default="both"
    )
    parser.add_argument(
        "--case", choices=("warm", "cold", "stream", "stress", "idle"), required=True
    )
    parser.add_argument("--attempts", type=int, default=20)
    options = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This collector reports Windows counters only.")
    clients = ["native", "browser"] if options.client == "both" else [options.client]
    if "native" in clients and not options.binary:
        parser.error("Provide --binary or use --client browser.")
    if not 1 <= options.attempts <= 1000:
        parser.error("Use 1..1000 attempts.")
    out = options.out.resolve()
    out.mkdir(parents=True)
    import psutil

    report = {
        "version": VERSION,
        "os": platform.version(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "logical": psutil.cpu_count(),
        "memoryMiB": psutil.virtual_memory().total / metrics.MIB,
        "case": options.case,
        "offscreen": True,
        "scale": 100,
        "viewport": [1180, 800],
        "gpu": "unmeasured",
        "results": {},
    }
    with (
        tempfile.TemporaryDirectory(prefix="stolz-study-") as tmp,
        contextlib.ExitStack() as stack,
    ):
        root = Path(tmp).resolve()
        program = None
        if "native" in clients:
            inputs = build.sources(build.PRODUCTS["workbench"], build.ROOT)
            inputs.extend(
                (name, build.safe_path(build.ROOT, name))
                for name in ("desktop/__init__.py", "desktop/session.py")
            )
            program, _ = build.package(
                root,
                "x86_64-pc-windows-msvc",
                options.binary.resolve(strict=True),
                [],
                inputs,
            )
        pw = None
        if "browser" in clients:
            from playwright.sync_api import sync_playwright

            pw = stack.enter_context(sync_playwright())
        if options.case in ("warm", "cold"):
            report["results"] = launches(
                pw, program, root, options.case, options.attempts, clients
            )
        else:
            for name in clients:
                folder = root / name
                folder.mkdir()
                try:
                    report["results"][name] = exercise(
                        pw, program, folder, name, options.case, out / name
                    )
                except Exception as exc:
                    report["results"][name] = {
                        "failed": True,
                        "error": type(exc).__name__,
                    }
                    print("Scenario failed:", name, type(exc).__name__, flush=True)
                    if os.environ.get("STOLZ_TEST_TRACE") == "1":
                        raise
    print(json.dumps(report, ensure_ascii=False), flush=True)
    (out / "summary.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if any(
        v.get("failed")
        or v.get("failures")
        or v.get("input", {}).get("state") == "failed"
        for v in report["results"].values()
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
