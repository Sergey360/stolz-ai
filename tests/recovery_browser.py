"""Disconnected browser, owner-controlled recovery and handoff screens."""

import json
from playwright.sync_api import expect

from workbench import conversation
from .test_runtime import agent
from .webcase import artifacts, click, session, until


def lost_ack():
    with session(agent("analysis")) as (page, app, root, _):
        key = app.submit(
            dict(
                root=str(root),
                mode="analysis",
                route="manual",
                change="add-prices",
                goal="Проверить продолжение диалога",
            )
        )
        loc = page.locator
        loc(".taskLink[data-id='" + key + "']").click()
        entry = loc("#entry")
        expect(entry).to_be_enabled()
        with page.expect_response("**/api/draft") as saved:
            entry.fill("Просмотри результаты, не меняй данные")
        assert saved.value.ok

        def lose_response(route):
            response = route.fetch(timeout=5000)
            assert response.ok
            route.abort()

        page.route("**/api/message", lose_response)
        page.route("**/api/message-status", lambda r: r.abort())
        loc("#send").click()
        expect(loc("[data-act=receipt]")).to_be_visible(timeout=9000)
        assert len(conversation.pending(app.store, app.store.get(key))) == 1
        page.unroute("**/api/message")
        page.unroute("**/api/message-status")
        page.once("dialog", lambda d: d.accept())
        page.reload()
        expect(loc("[data-act=receipt]")).to_be_visible()
        click(page, "receipt")
        expect(entry).to_have_value("")
        expect(entry).to_be_enabled()
        assert len(conversation.pending(app.store, app.store.get(key))) == 1
        click(page, "withdraw")
        until(lambda: not conversation.pending(app.store, app.store.get(key)))
        app.drive(key, dict(op="ask", text="Допустима ли тестовая публикация?"))
        expect(loc("#asked")).to_contain_text("публикация")
        with page.expect_response("**/api/draft") as saved:
            entry.fill("Только локальный тест")
        assert saved.value.ok
        t = app.store.get(key)
        app.control(
            key, "answer", [dict(text="Нет")], t["revision"], t["question"]["id"]
        )
        expect(loc("#asked")).to_have_count(0)
        expect(entry).to_have_value("")
        loc("#inspect").click()
        click(page, "earlierDrafts")
        click(page, "draftView")
        expect(loc("#dialogText")).to_contain_text("Только локальный тест")
        click(page, "clearDraft")
        click(page, "confirm")
        expect(loc("[data-act=draftView]")).to_have_count(0)
        print(
            "Lost acknowledgement, reload, no duplicate, obsolete answer isolation and explicit draft removal OK"
        )


def delayed_reply():
    with session(agent("slow-after-write")) as (page, app, root, _):
        (app.home / "policy.json").write_text(json.dumps(dict(turnSeconds=10)), "utf-8")
        key = app.submit(dict(root=str(root), change="add-prices", mode="code",
                              write=["fees.py"], split="manual", route="cli",
                              goal="Проверить ожидание после правки"))
        loc = page.locator
        loc(".taskLink[data-id='" + key + "']").click()
        status = loc(".turnInfo")
        expect(status).to_contain_text("Ответ задерживается", timeout=16000)
        expect(status).to_contain_text("Сохранена правка")
        expect(loc("[data-act=pause]")).to_be_visible()
        expect(loc("[data-act=reconcile]")).to_be_visible(timeout=20000)
        expect(loc("[data-act=resume]")).to_have_count(0)
        expect(status).to_contain_text("Ещё 1 попытка восстановления")
        loc("#prefs").click()
        loc("#language").select_option("en")
        click(page, "saveSettings")
        expect(status).to_contain_text("Edit saved")
        expect(status).to_contain_text("1 recovery left")
        expect(loc(".notices")).to_contain_text("Check what changed")
        expect(loc("[data-act=reconcile]")).to_be_visible()
        loc("#inspect").click()
        expect(loc("#dialogText")).to_contain_text("Last confirmation")
        assert app.store.get(key)["steps"] == 3
        print("RU/EN delayed reply, receipt, budget and reconciliation OK")


def recovery():
    with session(agent("bridge")) as (page, app, root, _):
        key = app.submit(
            dict(
                root=str(root),
                mode="analysis",
                route="acp",
                change="add-prices",
                goal="Проверить продолжение задачи после отказа ACP",
            )
        )
        loc = page.locator
        loc(".taskLink[data-id='" + key + "']").click()
        expect(loc("#flow")).to_contain_text("ACP")
        expect(loc("[data-act=useCli]")).to_be_visible()
        app.argv = agent("analysis")
        click(page, "useCli")
        expect(loc("#dialogText")).to_contain_text("ACP")
        click(page, "confirm")
        expect(loc("#report")).to_contain_text("truncates")
        assert app.store.get(key)["route"] == "cli"
        print("Explicit recovery from unsupported ACP before first prompt OK")


def progress():
    with session(agent("analysis")) as (page, app, root, _):
        (app.home / "policy.json").write_text(
            json.dumps({"progressRoots": [str(root)]}), "utf-8"
        )
        key = app.submit(
            dict(
                root=str(root),
                mode="code",
                route="manual",
                change="add-prices",
                write=["fees.py"],
                goal="Перейти на округление до ближайшего числа",
            )
        )
        app.drive(key, dict(op="replace", path="fees.py", old="int(x)", new="round(x)"))
        app.drive(key, dict(op="finish", text="Результат готов к проверке."))
        loc = page.locator
        loc(".taskLink[data-id='" + key + "']").click()
        click(page, "accept")
        click(page, "confirm")
        expect(loc("#currentState")).to_contain_text("Готово")
        click(page, "plan")
        click(page, "coverage")
        click(page, "markProgress")
        click(page, "confirm")
        expect(loc("#modal")).to_be_hidden()
        click(page, "plan")
        click(page, "coverage")
        expect(loc("#dialogText")).to_contain_text("Отмечено в OpenSpec")
        assert not loc("[data-act=markProgress]").count()
        page.screenshot(path=artifacts() / "coverage.png")
        print("Explicit one-item OpenSpec update and evidence map OK")


if __name__ == "__main__":
    lost_ack()
    delayed_reply()
    recovery()
    progress()
