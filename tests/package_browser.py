"""Launch the isolated local pyz, switch languages offline and stop via the browser."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from .webcase import click


def run():
    archive = Path("dist/workbench/GigaAISDLC.pyz").resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="stolz-offline-") as directory:
        base = Path(directory).resolve()
        home = base / "Локальный профиль"
        env = dict(os.environ, TEMP=directory, TMP=directory, TMPDIR=directory)
        args = [
            sys.executable,
            "-IB",
            str(archive),
            "--no-browser",
            "--home",
            str(home),
        ]
        proc = subprocess.Popen(
            args, cwd=base, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
        try:
            marker = home / "service.json"
            deadline = time.monotonic() + 15
            while not marker.is_file() or not marker.stat().st_size:
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.06)
            info = json.loads(marker.read_text(encoding="utf-8"))
            origin = f"http://127.0.0.1:{info['port']}"
            failures = []
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                try:
                    page = browser.new_page()
                    page.set_default_timeout(12000)

                    def local(route):
                        if route.request.url.startswith(origin + "/"):
                            route.continue_()
                        else:
                            failures.append("external request")
                            route.abort()

                    page.route("**/*", local)
                    page.on("pageerror", lambda _: failures.append("page error"))
                    page.goto(origin + "/#" + info["token"])
                    loc = page.locator
                    expect(loc("#prefs")).to_contain_text("Настройки")
                    loc("#prefs").click()
                    loc("#language").select_option("en")
                    click(page, "saveSettings")
                    expect(loc("#prefs")).to_contain_text("Settings")
                    loc("#demo").click()
                    expect(loc("#flow .demoTip")).to_be_visible(timeout=18000)
                    expect(loc("#report table")).to_be_visible()
                    page.reload()
                    expect(loc("#prefs")).to_contain_text("Settings")
                    expect(loc("#flow .demoTip")).to_be_visible()
                    assert not failures, failures
                    loc("#prefs").click()
                    loc("[data-tab=runtime]").click()
                    click(page, "stop")
                    click(page, "confirm")
                    assert proc.wait(timeout=12) == 0
                finally:
                    browser.close()
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=10)
        print(
            "Isolated pyz, offline startup, two languages, tutorial table, reload and confirmed stop OK"
        )


if __name__ == "__main__":
    run()
