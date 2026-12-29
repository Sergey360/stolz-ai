"""Two windows, one disposable controller. Includes a dropped HTTP reply."""

import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from desktop import trial
from tests import test_stages
from workbench import preferences, removal
from workbench.server import Server


def fresh(browser, service):
    page = browser.new_page(locale="ru-RU", viewport={"width": 1240, "height": 830})
    page.set_default_timeout(7500)
    page.goto(service.url)
    expect(page.locator("#entry")).to_be_visible()
    return page


def control(page, key):
    return page.locator('#projects [data-act="removeTask"][data-id="' + key + '"]')


def root(browser):
    with (
        tempfile.TemporaryDirectory() as tmp,
        trial.laboratory(Path(tmp).resolve(), count=3) as (_, key, service),
    ):
        page = fresh(browser, service)
        expect(page.locator("#entry")).to_have_value(trial.DRAFT)
        page.locator("#currentState").click()
        expect(page.locator("#modal [data-act=dialog-cancel]")).to_have_count(0)
        page.locator("#modal [data-act=removeTask]").click()
        expect(page.locator("#modalName")).to_have_text("Удалить задачу из профиля?")
        expect(page.locator("#dialogText")).to_contain_text(trial.GOAL)
        page.keyboard.press("Escape")
        expect(page.locator("#entry")).to_have_value(trial.DRAFT)
        other = next(t["id"] for t in service.app.store.cards() if t["id"] != key)
        control(page, other).focus()
        page.keyboard.press("Enter")
        expect(page.locator("#dialogFoot [data-act=dismiss]")).to_be_focused()
        page.locator("#dialogFoot [data-act=confirmRemoval]").click()
        expect(control(page, other)).to_have_count(0)
        expect(page.locator("#entry")).to_have_value(trial.DRAFT)
        page.locator("#query").fill("продажах")
        control(page, key).locator("..").hover()
        control(page, key).click()
        store = service.app.store
        preferences.draft(
            store,
            {
                "address": f"task:{key}::chat",
                "revision": 1,
                "request": "fresh-draft",
                "body": "Another draft",
            },
        )
        page.locator("#dialogFoot [data-act=confirmRemoval]").click()
        expect(page.locator("#banner")).to_be_visible()
        assert store.get(key)
        page.reload()
        expect(page.locator("#entry")).to_have_value("Another draft")
        deliveries = []

        def lost(route):
            response = route.fetch()
            assert response.ok
            deliveries.append(True)
            route.abort()

        page.route("**/api/remove", lost)
        control(page, key).locator("..").hover()
        control(page, key).click()
        page.locator("#dialogFoot [data-act=confirmRemoval]").click()
        expect(control(page, key)).to_have_count(0)
        expect(page.locator("#entry")).to_have_value("")
        assert deliveries == [True]
        page.reload()
        expect(control(page, key)).to_have_count(0)
        expect(page.locator("#entry")).to_have_value("")
        page.close()
        print(
            "Root: keyboard return, adjacent task, stale draft, lost response and restart OK"
        )


def remote(browser):
    with (
        tempfile.TemporaryDirectory() as tmp,
        trial.laboratory(Path(tmp).resolve()) as (_, key, service),
    ):
        other = fresh(browser, service)
        expect(other.locator("#entry")).to_have_value(trial.DRAFT)
        other.route("**/api/draft", lambda route: route.abort())
        other.locator("#entry").fill("Keep this local draft")
        req = removal.preview(service.app, {"id": key})
        removal.confirm(
            service.app, {"id": key, "token": req["token"], "history": "delete"}
        )
        expect(other.locator("#orphanedText")).to_have_value(
            "Keep this local draft", timeout=12000
        )
        expect(other.locator("#entry")).to_have_value("")
        other.close()
        print("Remote deletion: copy-only local draft, no automatic transfer OK")


def lost_answer(browser, accepted, *, peer=False):
    from uuid import uuid4
    with (
        tempfile.TemporaryDirectory() as tmp,
        trial.laboratory(Path(tmp).resolve()) as (_, key, service),
    ):
        app = service.app
        task = app.store.get(key)
        trial.questions.pending(
            task,
            trial.questions.normalized(
                [{"question": trial.QUESTION, "options": ["Неделя", "Месяц"]}]
            ),
        )
        app.store.save(task, "question", trial.QUESTION)
        page = fresh(browser, service)
        sent = []

        def lost(route):
            sent.append(True)
            if accepted:
                if peer:
                    # An independent sender wins. Its decision is not a receipt for ours.
                    request = route.request.post_data_json
                    request["answerToken"] = uuid4().hex
                    request["text"] = [{"choices": [1], "text": ""}]
                    response = route.fetch(post_data=request)
                else:
                    response = route.fetch()
                assert response.ok
            route.abort()

        page.route("**/api/control", lost)
        page.locator("#pick-0").check()
        with page.expect_response("**/api/answer-status") as receipt:
            page.locator("#send").click()
        assert receipt.value.json()["accepted"] is (accepted and not peer)
        expect(page.locator("#asked")).to_have_count(0 if accepted else 1)
        if peer:
            expect(page.locator("#banner")).to_contain_text("Проверьте историю задачи")
            expect(page.locator("#orphanedText")).to_have_value("1. Неделя")
            page.locator('[data-act="closeDetached"]').click()
            assert "Месяц" in app.store.get(key)["decisions"][-1]
        elif accepted:
            expect(page.locator("#banner")).to_be_hidden()
            assert "Неделя" in app.store.get(key)["decisions"][-1]
        else:
            expect(page.locator("#banner")).to_be_visible()
            expect(page.locator("#pick-0")).to_be_checked()
        assert sent == [True]
        assert bool(app.store.get(key).get("question")) != accepted
        control(page, key).focus()
        page.keyboard.press("Enter")
        expect(page.locator("#dialogFoot [data-act=confirmRemoval]")).to_be_visible()
        page.keyboard.press("Escape")
        page.close()
        print("Lost answer receipt, no replay, removable after reconciliation", accepted)


def consecutive(browser):
    with (
        tempfile.TemporaryDirectory() as tmp,
        trial.laboratory(Path(tmp).resolve(), count=2) as (_, key, service),
    ):
        store = service.app.store
        other = next(t["id"] for t in store.cards() if t["id"] != key)
        task = store.get(other)
        trial.questions.pending(
            task,
            trial.questions.normalized(
                [{"question": trial.QUESTION, "options": ["Неделя", "Месяц"]}]
            ),
        )
        store.save(task, "question", trial.QUESTION)
        page = fresh(browser, service)
        expect(page.locator("#entry")).to_have_value(trial.DRAFT)
        page.route("**/api/draft", lambda route: route.abort())
        page.locator("#entry").fill("Unsaved A")
        page.locator(f'#projects [data-act="open"][data-id="{other}"]').click()
        page.locator("#pick-0").check()
        detached = page.locator("#orphanedText")
        for target, recovered in ((key, "Unsaved A"), (other, "Unsaved A\n\nНеделя")):
            req = removal.preview(service.app, {"id": target})
            removal.confirm(
                service.app, {"id": target, "token": req["token"], "history": "delete"}
            )
            expect(detached).to_have_value(recovered, timeout=12000)
        page.keyboard.press("Escape")
        expect(detached).to_have_count(0)
        expect(page.locator("#entry")).to_have_value("")
        page.close()
        print("Consecutive removals: unsaved text and first choice until dismissal OK")


@contextmanager
def stage_case():
    suite = test_stages.Stages()
    suite.setUp()
    try:
        suite.start()
        task = suite.step()
        nav = preferences.groups(suite.app.store)
        preferences.navigate(
            suite.app.store,
            {"action": "open", "revision": nav["revision"], "id": suite.key},
        )
        (suite.home / ".shortcuts-hidden").touch()
        with Server(suite.app) as service:
            worker = threading.Thread(
                target=service.serve_forever, kwargs={"poll_interval": 0.05}
            )
            worker.start()
            try:
                yield suite, task, service
            finally:
                service.shutdown()
                worker.join(4)
    finally:
        suite.doCleanups()


def stage(browser, erase):
    with stage_case() as (suite, task, service):
        if erase:
            from workbench import workspace

            workspace.api(
                suite.app,
                "settings",
                {"values": {"language": "en", "scale": 125}, "revision": 0},
            )
        page = fresh(browser, service)
        page.locator("#currentState").click()
        page.locator("#modal [data-act=plan]").click()
        node = task["focus"]
        selector = '#modal [data-act=removeStage][data-id="' + node + '"]'
        page.locator(selector).click()
        expect(page.locator("#removeHistory")).not_to_be_checked()
        page.locator("#dialogFoot [data-act=plan]").click()
        page.locator('#modal .stageName[data-id="' + node + '"]').click()
        page.locator(selector).click()
        if erase:
            expect(page.locator("#modalName")).to_have_text(
                "Remove subtask from the plan?"
            )
            page.locator("#removeHistory").check()
        page.locator("#dialogFoot [data-act=confirmRemoval]").click()
        expect(page.locator(".planRow")).to_have_count(1)
        expect(page.locator("#modal [data-act=retired]")).to_have_count(
            0 if erase else 1
        )
        state = suite.get()
        assert state["state"] == "paused" and not state.get("focus")
        assert not any(row["id"] == node for row in state["plan"]["items"])
        assert state["steps"] == task["steps"]
        page.close()
        print(
            "Subtask: plan and detail, history",
            "erased EN" if erase else "preserved RU",
            "OK",
        )


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch(headless=True) as browser:
        root(browser)
        remote(browser)
        consecutive(browser)
        lost_answer(browser, False)
        lost_answer(browser, True)
        lost_answer(browser, True, peer=True)
        stage(browser, False)
        stage(browser, True)
