"""Exercise the packaged terminal and browser on one isolated profile, including a clean restart."""

import json
import os
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from .webcase import click


@contextmanager
def session(browser, archive, base):
    home = base / "Локальный профиль"
    env = {
        key: value for key, value in os.environ.items()
        if key.upper() in {"SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "SYSTEMDRIVE", "LANG"}
    }
    env.update(HOME=str(base), LOCALAPPDATA=str(base), USERPROFILE=str(base), APPDATA=str(base),
               PATH=str(Path(sys.executable).parent), TEMP=str(base), TMP=str(base), TMPDIR=str(base),
               STOLZ_LANG="ru")
    args = [sys.executable, "-IB", str(archive), "--home", str(home)]

    def cli(*command):
        result = subprocess.run(
            [*args, *command, "--json"], cwd=base, env=env, input=b"", capture_output=True, timeout=15
        )
        assert result.returncode == 0, (command, result.returncode)
        response = json.loads(result.stdout)
        assert response["ok"] and response["schemaVersion"] == 1
        return response["data"]

    proc = subprocess.Popen(
        [*args, "--no-browser"], cwd=base, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        marker = home / "service.json"
        deadline = time.monotonic() + 15
        while True:
            assert proc.poll() is None and time.monotonic() < deadline
            try:
                info = json.loads(marker.read_text(encoding="utf-8"))
                break
            except (FileNotFoundError, json.JSONDecodeError):
                time.sleep(0.06)
        origin = f"http://127.0.0.1:{info['port']}"
        failures = []

        def local(route):
            if route.request.url.startswith(origin + "/"):
                route.continue_()
            else:
                failures.append("external request")
                route.abort()

        page = browser.new_page(locale="ru-RU")
        try:
            page.set_default_timeout(12000)
            page.route("**/*", local)
            page.on("pageerror", lambda _: failures.append("page error"))
            page.goto(origin + "/#" + info["token"])
            expect(page.locator("#shell")).to_be_visible()
            yield page, cli
            page.locator("#prefs").click()
            page.locator("[data-tab=runtime]").click()
            click(page, "stop")
            click(page, "confirm")
            assert proc.wait(timeout=12) == 0
            assert not failures, failures
        finally:
            page.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.communicate(timeout=10)


def prepare(page, cli, base):
    loc = page.locator
    expect(loc("#prefs")).to_contain_text("Настройки")
    click(page, "connections")
    expect(loc("#rdAuto")).to_be_checked()
    assert {"gigacode", "codex", "qwen"} <= {r["connection"] for r in cli("providers")["entries"]}
    click(page, "dismiss")

    loc("#addProject").click()
    click(page, "bpStart")
    loc("#bpName").fill("Доставка")
    loc("#bpParent").fill(str(base / "Новые проекты" / "Документы"))
    expect(loc("#bpGit")).to_have_value("none")
    expect(loc("#bpSpec")).not_to_be_checked()
    click(page, "bpPlan")
    click(page, "bpRun")
    expect(loc("#bread")).to_contain_text("Доставка")
    project, = cli("task", "projects")["items"]
    assert project["name"] == "Доставка"

    loc("#initiatives").click()
    click(page, "inNew")
    loc("#inGoal").fill("Подготовить расчёт доставки")
    loc("#inChecks").fill("Цена в форме совпадает с тарифом")
    for title, outcome in (("Тарифы", "Таблица цен"), ("Витрина", "Цена на странице заказа")):
        click(page, "inAdd")
        loc("#inExecutor").select_option("manual")
        loc("#inPart").fill(title)
        loc("#inOutcome").fill(outcome)
        loc("#inReady").fill("Тарифы согласованы")
        loc("#inWhy").fill("Отдельная проверка для " + title)
        loc("#inVerify").fill("Сравнить с условиями доставки")
    loc("[data-dep]").check()
    click(page, "inSave")
    expect(loc("#iniSaved")).to_contain_text("сохранён")
    assert not cli("task", "list")["items"]
    loc("#dismiss").click()
    return project["id"]


def run():
    archive = Path("dist/workbench/GigaAISDLC.pyz").resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="stolz-offline-") as directory, sync_playwright() as pw:
        base = Path(directory).resolve()
        browser = pw.chromium.launch(headless=True)
        try:
            with session(browser, archive, base) as (page, cli):
                project = prepare(page, cli, base)
            with session(browser, archive, base) as (page, cli):
                page.locator("#initiatives").click()
                click(page, "inOpen")
                expect(page.locator("#inGoal")).to_have_value("Подготовить расчёт доставки")
                click(page, "inReview")
                expect(page.locator("#modalName")).to_have_text("План и права задач")
                click(page, "inConfirm")
                expect(page.locator(".iniMain")).to_contain_text("Витрина")
                roots = cli("task", "list", "--project", project)["items"]
                assert len(roots) == 2 and all(r["state"] == "paused" for r in roots)
                page.locator("#dismiss").click()
            with session(browser, archive, base) as (page, cli):
                loc = page.locator
                assert cli("task", "list", "--project", project)["items"] == roots
                loc("#initiatives").click()
                click(page, "inOpen")
                expect(loc(".iniMain")).to_contain_text("Подготовить расчёт доставки")
                expect(loc(".iniMain")).to_contain_text("Тарифы")
                expect(loc(".iniMain")).to_contain_text("Витрина")
                loc("#dismiss").click()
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
        finally:
            browser.close()
        print("Isolated PYZ: providers, project, draft, approval, two restarts, languages, demo, confirmed stop OK")


if __name__ == "__main__":
    run()
