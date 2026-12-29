"""End-to-end browser checks. Uses local profiles and disposable desktop targets."""

import os
import sys
from unittest.mock import patch

from playwright.sync_api import expect

from tests.test_runtime import agent
from tests.webcase import add, artifacts, click, session, until
from workbench import preferences, shortcuts


def settings(page):
    loc = page.locator
    if not loc("#prefs").is_visible():
        loc("#paneToggle").click()
    loc("#prefs").click()
    expect(loc("#scale")).to_be_visible()


def check_visible(page, selector):
    element = page.locator(selector).first
    expect(element).to_be_visible()
    element.scroll_into_view_if_needed()
    box = element.bounding_box()
    viewport = page.viewport_size
    assert -1 <= box["x"] < viewport["width"] and box["x"] + box["width"] <= viewport["width"] + 1, (selector, box)
    assert 0 < box["height"] and box["y"] < viewport["height"] and box["y"] + box["height"] >= 0
    element.click(trial=True, timeout=3000)


def scale(page, n):
    settings(page)
    page.locator("#scale").select_option(str(n))
    click(page, "saveSettings")
    expect(page.locator("#modal")).to_be_hidden()
    page.wait_for_function("n => Number(getComputedStyle(document.documentElement).zoom) === n / 100", arg=n)
    if page.locator("#paneHide").is_visible() and page.locator("#paneToggle").is_visible():
        page.locator("#paneHide").click()


def zoom():
    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        click(page, "laterShortcuts")
        add(page, folder)
        loc("#entry").fill("Проверь округление цен")
        loc("#send").click()
        expect(loc("#report")).to_contain_text("truncates", timeout=20000)
        answer = "Какие ещё граничные случаи стоит проверить?"
        with page.expect_response("**/api/draft") as saved:
            loc("#entry").fill(answer)
        assert saved.value.ok
        other = page.context.new_page()
        other.goto(srv.url)
        expect(other.locator("#report")).to_contain_text("truncates")
        page.bring_to_front()
        settings(page)
        expect(loc("#scale")).to_have_value("100")
        page.screenshot(path=artifacts() / "interface-scale.png")
        loc("#dismiss").click()
        normal = loc("#send").bounding_box()["height"]
        for n in (100, 125, 150):
            page.set_viewport_size({"width": 1650, "height": 960})
            scale(page, n)
            other.wait_for_function(
                "n=>Number(getComputedStyle(document.documentElement).zoom)===n/100", arg=n, timeout=12000
            )
            assert abs(loc("#send").bounding_box()["height"] - normal*n/100) < 2
            expect(loc("#entry")).to_have_value(answer)
            expect(loc("#report")).to_contain_text("truncates")
            grip = loc("#grip").bounding_box()
            page.mouse.move(grip["x"] + grip["width"]/2, 200)
            page.mouse.down()
            with page.expect_response("**/api/settings") as stored:
                page.mouse.move(370*n/100, 200, steps=4)
                page.mouse.up()
            assert stored.value.ok
            assert abs(preferences.get(app.store)["width"] - 370) <= 1
            assert abs(loc("#rail").bounding_box()["width"] - 370*n/100) < 3
            loc("#grip").focus()
            with page.expect_response("**/api/settings"):
                page.keyboard.press("ArrowRight")
            assert abs(preferences.get(app.store)["width"] - 382) <= 1
            for w, h in ((1280, 720), (390, 844), (320, 525)):
                page.set_viewport_size(dict(width=w, height=h))
                for css in ("#entry", "#send", "#footHint [data-act=plan]"):
                    check_visible(page, css)
                expect(loc("#entry")).to_have_value(answer)
                assert loc("#reader").bounding_box()["height"] > 20
                if n == 150 and w == 390:
                    page.screenshot(path=artifacts() / "task-scale-mobile.png")
                settings(page)
                expect(loc("#scale")).to_have_value(str(n))
                check_visible(page, "#scale")
                check_visible(page, "#dialogFoot [data-act=saveSettings]")
                loc("#dismiss").click()
                if loc("#paneToggle").is_visible():
                    loc("#paneHide").click()
        other.close()
        page.set_viewport_size(dict(width=1440, height=920))
        page.reload()
        expect(loc("#entry")).to_have_value(answer)
        expect(loc("#report")).to_contain_text("truncates")
        assert preferences.get(app.store)["scale"] == 150
        # The browser's visual zoom is independent of the profile.
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1.25})
        assert abs(page.evaluate("visualViewport.scale") - 1.25) < 0.02
        # With pinch zoom the visual viewport can be panned away from the rail.
        # Check keyboard operation without a layout-viewport mouse coordinate.
        loc("#prefs").press("Enter")
        expect(loc("#scale")).to_have_value("150")
        loc("#scale").press("Home")
        expect(loc("#scale")).to_have_value("100")
        loc("#modal [data-act=saveSettings]").press("Enter")
        expect(loc("#modal")).to_be_hidden()
        page.wait_for_function("() => Number(getComputedStyle(document.documentElement).zoom) === 1")
        assert abs(page.evaluate("visualViewport.scale") - 1.25) < 0.02
        cdp.send("Emulation.setPageScaleFactor", {"pageScaleFactor": 1})
        cdp.detach()
        expect(loc("#entry")).to_have_value(answer)
        expect(loc("#report")).to_contain_text("truncates")
    print("Workspace scale, panel dragging, keyboard, narrow windows, browser zoom, restart and second tab OK")


def desktop():
    with session(None) as (page, app, folder, srv):
        loc = page.locator
        desk = folder.parent / "temporary-desktop"
        desk.mkdir()
        original = shortcuts.install
        target = sys.platform if os.name == "nt" or sys.platform == "darwin" else "linux"

        def create(home, agent):
            assert home == app.home and agent is None
            return original(home, agent, desktop=desk, platform=target)

        with patch.object(shortcuts, "install", side_effect=create) as install:
            expect(loc("#shortcutOffer")).to_be_visible()
            page.screenshot(path=artifacts() / "shortcuts.png")
            click(page, "laterShortcuts")
            expect(loc("#shortcutOffer")).to_be_hidden()
            page.reload()
            expect(loc("#shortcutOffer")).to_be_visible()
            settings(page)
            loc("#language").select_option("en")
            click(page, "saveSettings")
            expect(loc("#shortcutOffer")).to_contain_text("Create shortcuts")
            page.set_viewport_size(dict(width=390, height=844))
            click(page, "hideShortcuts")
            expect(loc("#shortcutOffer")).to_be_hidden()
            page.reload()
            expect(loc("#entry")).to_be_enabled()
            expect(loc("#shortcutOffer")).to_be_hidden()
            install.assert_not_called()
            settings(page)
            loc("#scale").select_option("125")
            loc("#modal [data-tab=runtime]").click()
            with patch.object(shortcuts, "install", side_effect=shortcuts.ShortcutConflict("DO_NOT_SHOW")):
                click(page, "createShortcuts")
                expect(loc("#deskStatus")).to_contain_text("shortcut name")
                expect(loc("#deskStatus")).not_to_contain_text("DO_NOT_SHOW")
            click(page, "createShortcuts")
            expect(loc("#deskStatus")).to_contain_text("shortcuts are ready")
            loc("#modal [data-tab=general]").click()
            expect(loc("#scale")).to_have_value("125")
            assert preferences.get(app.store)["scale"] == 100
            click(page, "saveSettings")
            expect(loc("#modal")).to_be_hidden()
            install.assert_called_once_with(app.home, None)
    with session(None) as (page, app, folder, srv):
        with patch.object(shortcuts, "install") as install:
            click(page, "createShortcuts")
            expect(page.locator("#shortcutOffer")).to_be_hidden()
            install.assert_called_once()
            page.reload()
            expect(page.locator("#entry")).to_be_enabled()
            expect(page.locator("#shortcutOffer")).to_be_hidden()
            with patch.object(shortcuts, "__file__", str(folder / "moved")):
                page.reload()
                expect(page.locator("#shortcutOffer")).to_be_visible()
    print("Opt-in shortcut creation and settings, off, later, moved app, conflict and English OK")


def choose_folder(page, folder):
    page.locator("#addProject").click()
    page.locator("#root").fill(str(folder))
    click(page, "saveProject")
    expect(page.locator("#entry")).to_be_enabled()
    expect(page.locator("[data-act=chooseScope]")).to_be_visible()


def ordinary():
    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        choose_folder(page, folder)
        expect(loc("[data-act=chooseScope]")).to_contain_text("Без OpenSpec")
        click(page, "chooseScope")
        expect(loc("#change")).to_have_value("")
        loc("#change").select_option("add-prices")
        expect(loc("#work-0")).to_be_checked()
        loc("#change").select_option("")
        click(page, "assignScope")
        loc("#entry").fill("Объясни расчёт")
        loc("#send").click()
        expect(loc("#report")).to_contain_text("truncates", timeout=20000)
        expect(loc("#footHint")).to_contain_text("Без OpenSpec")
        expect(loc("#flow [data-act=bind]")).to_have_count(0)
        t = app.store.all()[0]
        assert t["state"] == "done" and t["withoutSpec"]
        click(page, "plan")
        expect(loc("#dialogText")).to_contain_text("подзадач", ignore_case=True)
        expect(loc("#modal [data-act=bind]")).to_have_count(0)
        loc("#dismiss").click()
        loc("#entry").fill("А сегодня?")
        loc("#entry").press("Control+Enter")
        expect(loc("#flow .user").last).to_contain_text("А сегодня?", timeout=12000)
        until(lambda: app.store.get(t["id"])["state"] == "done")
        assert app.store.get(t["id"])["session"] == t["session"]
        assert app.store.get(t["id"])["revision"] == 2

    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        (app.home / "policy.json").write_text('{"requireSpec":true}', encoding="utf-8")
        other = folder.parent / "Empty"
        other.mkdir()
        choose_folder(page, other)
        expect(loc("#formTop")).to_contain_text("требует OpenSpec")
        loc("#entry").fill("Согласуем требования")
        loc("#send").click()
        expect(loc("#flow [data-act=bind]")).to_be_visible()
        loc("#entry").fill("Останется в черновике")
        expect(loc("#send")).to_be_disabled()
        loc("#entry").press("Control+Enter")
        expect(loc("#entry")).to_have_value("Останется в черновике")
        assert app.store.all()[0]["state"] == "planning"
    print("Optional sole change, explicit deselection, same-session continuation, required binding and draft OK")


def manual_stage():
    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        click(page, "laterShortcuts")
        add(page, folder)
        loc("#entry").fill("Проанализируй расчёт цены")
        loc("#send").click()
        expect(loc("#report")).to_contain_text("truncates", timeout=18000)
        parent = app.store.all()[0]
        expect(loc("#footHint [data-act=plan]")).to_be_visible()
        page.screenshot(path=artifacts() / "start-stage.png")
        loc("#footHint [data-act=plan]").click()
        page.screenshot(path=artifacts() / "add-stage.png")
        click(page, "newStage")
        loc("#stageGoal").fill("Проверь округление до целого на одном примере и опиши результат")
        loc("#out-0").check()
        loc("#stageMethod").select_option("owner")
        page.screenshot(path=artifacts() / "stage-settings.png")
        loc("#modal [data-act=addStage][data-start]").click()
        expect(loc("#modal")).to_be_hidden()
        until(lambda: app.store.get(parent["id"]).get("focus"))
        expect(loc("#flow .runControls [data-act=stage]")).to_be_visible(timeout=20000)
        task = app.store.get(parent["id"])
        assert task["focus"] and task["session"] != parent["session"]
        assert task["plan"]["items"][0]["author"] == "owner"
    print("Manual subtask, outcome, check, start and separate session OK")


if __name__ == "__main__":
    desktop()
    ordinary()
    manual_stage()
    zoom()
