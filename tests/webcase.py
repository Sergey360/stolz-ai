"""Exercise the installed loopback UI, never the developer's profile or network."""

import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import sync_playwright, expect
from workbench.engine import Engine
from workbench.server import Server
from .project import fixture, structured_gate, verify_gate


def artifacts():
    path = Path(os.environ.get("AW_SCREENSHOTS", "dist/screens"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def click(page, name):
    selector = '[data-act="' + name + '"]'
    if page.locator("#modal[open]").count():
        selector = "#modal " + selector
    page.locator(selector).first.click()


def add(page, folder):
    page.locator("#addProject").click()
    page.locator("#root").fill(str(folder))
    click(page, "saveProject")
    expect(page.locator("#bread")).to_contain_text(folder.name)
    expect(page.locator("#entry")).to_be_enabled()
    click(page, "chooseScope")
    page.locator("#modal #change").select_option("add-prices")
    click(page, "assignScope")
    expect(page.locator("[data-act=chooseScope]")).to_contain_text("add-prices")


def until(check, timeout=12):
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "State transition timed out"
        time.sleep(0.04)


@contextmanager
def session(argv, *, count=1):
    with (
        tempfile.TemporaryDirectory(prefix="stolz ") as tmp,
        sync_playwright() as pw,
        structured_gate(),
        verify_gate(),
    ):
        base = Path(tmp).resolve()
        folder = base / "Сервис цен"
        folder.mkdir()
        fixture(folder, count)
        app = Engine(base / "profile", argv)
        app.start()
        errors = []
        try:
            with Server(app) as srv:
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    browser = pw.chromium.launch(headless=True)
                    context = browser.new_context(
                        viewport={"width": 1440, "height": 920}, locale="ru-RU"
                    )
                    context.set_default_timeout(10000)

                    def observe(p):
                        p.on("pageerror", lambda e: errors.append(str(e)))
                        p.on(
                            "console",
                            lambda msg: (
                                errors.append(msg.text)
                                if "content security policy" in msg.text.lower()
                                else None
                            ),
                        )

                    def block_external(route):
                        if not route.request.url.startswith(srv.origin + "/"):
                            errors.append("Unexpected outbound request")
                            route.abort()
                        else:
                            route.continue_()

                    context.route("**/*", block_external)
                    context.on("page", observe)
                    page = context.new_page()
                    try:
                        page.goto(srv.url)
                        expect(page.locator("#shell")).to_be_visible(timeout=7000)
                        yield page, app, folder, srv
                        assert not errors, errors
                    except BaseException:
                        if not page.is_closed():
                            print("UI errors:", errors, flush=True)
                            print(
                                "Visible screen:",
                                page.locator("body").inner_text(timeout=2000)[-1500:],
                                flush=True,
                            )
                            page.screenshot(path=artifacts() / "failure.png")
                        raise
                    finally:
                        browser.close()
                finally:
                    srv.shutdown()
                    th.join()
        finally:
            app.close()
