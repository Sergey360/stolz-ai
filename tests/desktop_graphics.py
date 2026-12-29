"""Read only per-process Windows GPU counters for the disposable benchmark."""

from __future__ import annotations

import argparse
import contextlib
import ctypes as c
import json
import re
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from ctypes import wintypes as w
from pathlib import Path

from desktop import build, compare, metrics, trial
from tests.desktop_background import publish


class Value(c.Structure):
    _fields_ = [("status", w.DWORD), ("value", c.c_double)]


class Row(c.Structure):
    _fields_ = [("name", w.LPWSTR), ("value", Value)]


def func(name, args):
    fn = getattr(c.WinDLL("pdh"), name)
    fn.argtypes = args
    fn.restype = w.DWORD
    return fn


def check(status):
    if status:
        raise RuntimeError(f"GPU counter error {status:#x}")


class Driver:
    def __init__(self):
        handle = w.HANDLE
        out = c.POINTER(handle)
        self.start = func("PdhOpenQueryW", [w.LPCWSTR, c.c_size_t, out])
        self.add = func("PdhAddEnglishCounterW", [handle, w.LPCWSTR, c.c_size_t, out])
        self.collect = func("PdhCollectQueryData", [handle])
        self.read = func(
            "PdhGetFormattedCounterArrayW",
            [handle, w.DWORD, w.LPDWORD, w.LPDWORD, c.c_void_p],
        )
        self.finish = func("PdhCloseQuery", [handle])
        self.query = handle()
        self.counters = {}
        check(self.start(None, 0, c.byref(self.query)))

    def register(self, pid):
        if pid in self.counters:
            return
        if type(pid) is not int or pid <= 0:
            raise ValueError("Invalid process")
        handles = []
        for group, name in [
            ("GPU Engine", "Utilization Percentage"),
            ("GPU Process Memory", "Dedicated Usage"),
            ("GPU Process Memory", "Shared Usage"),
        ]:
            path = rf"\{group}(pid_{pid}_*)\{name}"
            counter = w.HANDLE()
            check(self.add(self.query, path, 0, c.byref(counter)))
            handles.append(counter)
        self.counters[pid] = handles

    def rows(self, counter, pid):
        size = w.DWORD()
        n = w.DWORD()
        for _ in range(3):
            buf = c.create_string_buffer(size.value) if size.value else None
            status = self.read(counter, 0x200, c.byref(size), c.byref(n), buf)
            if status == 0x800007D2:
                continue
            if status in {0x800007D5, 0xC0000BBA, 0xC0000BC6, 0x800007D1}:
                return
            check(status)
            if not buf or n.value * c.sizeof(Row) > len(buf):
                return
            for row in (Row * n.value).from_buffer(buf):
                if (
                    row.name
                    and row.name.startswith(f"pid_{pid}_")
                    and row.value.status <= 1
                ):
                    yield row.name, row.value.value
            return
        raise RuntimeError("Counter size changed repeatedly")

    def snapshot(self, pids):
        for pid in pids:
            self.register(pid)
        check(self.collect(self.query))
        engines = {}
        memory = [0.0, 0.0]
        gpu_pids = set()
        aliases = set()
        for pid in pids:
            activity, *size = self.counters[pid]
            for label, rate in self.rows(activity, pid):
                info = re.search(r"_luid_(.+?)_eng_(\d+)_", label)
                if info:
                    slot = info.groups()
                    engines[slot] = engines.get(slot, 0) + rate
                    aliases.add(slot[0])
            for i, handle in enumerate(size):
                for _, value in self.rows(handle, pid):
                    memory[i] += value
                    gpu_pids.add(pid)
        self.adapters = aliases
        return {
            "engine": max(engines.values(), default=None),
            "dedicatedMiB": memory[0] / metrics.MIB,
            "sharedMiB": memory[1] / metrics.MIB,
            "gpuProcesses": len(gpu_pids),
            "adapters": len(aliases),
            "engines": len(engines),
        }

    def close(self):
        check(self.finish(self.query))


@contextmanager
def sampler():
    d = Driver()
    try:
        yield d
    finally:
        d.close()


def service(pipe, events, folder):
    with (
        pipe,
        events,
        trial.laboratory(folder, count=100, history=300) as (_, key, web),
    ):
        pipe.send(web.url)
        if pipe.recv() != "run":
            return
        store = web.app.store
        task = store.get(key)
        task["state"] = "running"
        while (item := events.recv()) is not None:
            task["steps"], text = item
            store.save(task, "read", text)
        task["state"] = "done"
        store.save(task)
        pipe.send(store.page(key)["total"])
        pipe.recv()


@contextmanager
def laboratory(folder, seconds):
    mp = compare.MP
    receive, send = mp.Pipe(False)
    control, child = mp.Pipe()
    gate, agent = mp.Pipe()
    engine = mp.Process(target=service, args=(child, receive, folder))
    generator = mp.Process(target=publish, args=(agent, send, seconds * 10))
    engine.start()
    generator.start()
    for channel in (send, receive, child, agent):
        channel.close()
    try:
        if not control.poll(20):
            raise TimeoutError("service startup")
        url = control.recv()
        yield url, control, gate, {"service": [engine.pid], "agent": [generator.pid]}
    finally:
        for channel in (gate, control):
            with contextlib.suppress(OSError):
                channel.send(False)
            channel.close()
        for proc in (generator, engine):
            proc.join(5)
            if proc.is_alive():
                proc.terminate()
                proc.join(4)


class Counters(compare.Samples):
    def __init__(self, roots, driver):
        super().__init__(roots)
        self.driver = driver
        self.video = []
        self.adapters = set()
        self.failure = None

    def cut(self):
        super().cut()
        pids = {
            pid
            for (pid, _), v in self.cuts[-1].processes.items()
            if v.group == "client"
        }
        try:
            self.video.append(self.driver.snapshot(pids))
            self.adapters.update(self.driver.adapters)
        except Exception as e:
            self.failure = e
            self.end.set()


def interval(roots, seconds, execute):
    with sampler() as driver:
        sample = Counters(roots, driver)
        sample.start()
        try:
            execute()
            until = time.perf_counter() + 4
            while len(sample.video) <= seconds and not sample.failure:
                if time.perf_counter() > until:
                    raise TimeoutError("GPU samples")
                time.sleep(0.025)
        finally:
            sample.stop()
        if sample.failure:
            raise sample.failure
    # The first counter value establishes the reference time.
    rows = sample.video[1 : seconds + 1]
    result = metrics.resources(sample.cuts[: seconds + 1], exclusive=False)
    busy = [v["engine"] for v in rows if v["engine"] is not None]
    gpu = [([v["engine"]], v["dedicatedMiB"] + v["sharedMiB"]) for v in rows]
    info = {
        "n": len(rows),
        "unavailable": len(rows) - len(busy),
        "gaps": result["gaps"],
        "average": statistics.fmean(busy) if busy else None,
        "dedicated": metrics.distribution([v["dedicatedMiB"] for v in rows]),
        "shared": metrics.distribution([v["sharedMiB"] for v in rows]),
        "video": metrics.distribution([v[1] for v in gpu]),
        "client": result["groups"]["client"],
        "seconds": result["seconds"],
    }
    return info, gpu, sample.adapters


@contextmanager
def native(folder, exe, seconds):
    config = "graphics-short" if seconds == 12 else "graphics"
    out = folder / "graphics"
    out.mkdir()
    with subprocess.Popen(
        [
            str(exe),
            "--lab",
            str(out),
            "--home",
            str(folder / "profile"),
            "--scenario",
            config,
        ],
        cwd=folder,
        stdin=subprocess.DEVNULL,
        **trial.hidden(),
    ) as proc:
        try:
            compare.wait_for_file(proc, out / "ready", time.perf_counter() + 20)

            def work():
                (out / "go").touch()
                compare.wait_for_file(
                    proc, out / "rest", time.perf_counter() + seconds + 15
                )

            def finish():
                (out / "stop").touch()
                if proc.wait(15):
                    raise RuntimeError("GL test exit")
                return json.loads((out / "metrics.json").read_text("utf8"))

            yield [proc.pid], work, finish
        finally:
            if proc.poll() is None:
                proc.terminate()


@contextmanager
def browser(url, seconds):
    from playwright.sync_api import sync_playwright

    with (
        sync_playwright() as pw,
        compare.web(pw, url, time.perf_counter(), channel="chromium") as (
            page,
            _,
            roots,
            version,
        ),
    ):
        state = page.evaluate("""() => {
            const gl=document.createElement("canvas").getContext("webgl");
            if(!gl)return false;
            const dbg=gl.getExtension("WEBGL_debug_renderer_info");
            if(!dbg)return false;
            const kind=gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL);
            gl.getExtension("WEBGL_lose_context")?.loseContext();
            return /Direct3D11|D3D11/i.test(kind)&&!/swiftshader|basic render|llvmpipe/i.test(kind)
        }""")
        if not state:
            raise RuntimeError("Browser acceleration cannot be matched.")
        entry = page.locator("#entry")
        page.mouse.move(120, 420)
        scrolls = 0
        expected = trial.DRAFT

        def work():
            nonlocal scrolls, expected
            start = time.perf_counter()
            for i in range(seconds):
                time.sleep(max(0, start + i - time.perf_counter()))
                ch = " " if i % 6 == 0 else "а"
                page.keyboard.insert_text(ch)
                expected += ch
                top = page.locator("#projects").evaluate("el=>el.scrollTop")
                page.mouse.wheel(0, 96 if i % 10 < 5 else -96)
                page.wait_for_timeout(110)
                if top != page.locator("#projects").evaluate("el=>el.scrollTop"):
                    scrolls += 1
                if entry.input_value() != expected:
                    raise RuntimeError("Browser input")
                # Render the isolated page, without writing any frames to disk.
                page.screenshot(timeout=2500)
            time.sleep(max(0, start + seconds - time.perf_counter()))

        def finish():
            if entry.input_value() != expected:
                raise RuntimeError("Browser lost text")
            return {
                "version": version,
                "devicePixelRatio": page.evaluate("window.devicePixelRatio"),
                "keys": seconds,
                "scrolls": scrolls,
            }

        yield roots, work, finish


def measure(root, binary, kind, seconds):
    folder = root / kind
    folder.mkdir()
    with laboratory(folder, seconds) as (url, control, gate, roots):
        session = (
            native(folder, binary, seconds)
            if kind == "native"
            else browser(url, seconds)
        )
        with session as (pids, work, finish):
            roots["client"] = pids

            def stream():
                control.send("run")
                gate.send(True)
                work()
                if not control.poll(7) or control.recv() != seconds * 10 + 300:
                    raise RuntimeError("Stream incomplete")

            time.sleep(2)
            active = interval(roots, seconds, stream)
            print(kind, "work", json.dumps(active[0]), flush=True)
            time.sleep(5)
            rest = interval(roots, seconds, lambda: time.sleep(seconds))
            status = finish()
            print(kind, "rest", json.dumps(rest[0]), flush=True)
            print(kind, "input", json.dumps(status), flush=True)
            return status, active, rest


def run(binary, short):
    if sys.platform != "win32":
        raise SystemExit("Windows counters are required.")
    with tempfile.TemporaryDirectory(prefix="stolz-graphics-") as tmp:
        base = Path(tmp).resolve()
        target = build.target(sys.platform, build.platform.machine())
        files = build.sources(build.PRODUCTS["workbench"], build.ROOT)
        files.extend(
            (n, build.safe_path(build.ROOT, n))
            for n in ("desktop/__init__.py", "desktop/session.py")
        )
        exe, _ = build.package(base, target, binary, [], files)
        seconds = 12 if short else 600
        one, two = [measure(base, exe, kind, seconds) for kind in ("native", "browser")]
        matched = (
            one[0]["devicePixelRatio"] == two[0]["devicePixelRatio"]
            and all(report[0]["scrolls"] == seconds for report in [one, two])
            and one[0]["events"] == 300 + 10 * seconds
            and all((report[1][0]["average"] or 0) > 0 for report in [one, two])
        )
        result = {"match": matched}
        for n, name in enumerate(("work", "rest"), 1):
            a, x, adapter = one[n]
            b, y, other = two[n]
            same = adapter == other and len(adapter) == 1
            result[name] = dict(
                sameAdapter=same,
                **metrics.graphics(
                    x,
                    y,
                    comparable=matched
                    and same
                    and not (
                        a["unavailable"] or b["unavailable"] or a["gaps"] or b["gaps"]
                    ),
                ),
            )
        print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    run(args.binary.resolve(strict=True), args.short)
