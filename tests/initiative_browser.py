"""INI01–05. A single loopback service, two independent editors and a terminal client."""

import json
from unittest.mock import patch

from playwright.sync_api import expect

from tests.api_endpoint import completion, endpoint
from tests.test_runtime import agent
from tests.test_terminal import launch
from tests.webcase import artifacts, click, session, until
from workbench import teams


def fill(page, title, outcome):
    for name, value in {
        "Part": title, "Outcome": outcome, "Ready": "Утверждены ставки и правила округления",
        "Why": "Для проверки " + title, "Verify": "Сопоставить тестовые цены с таблицей",
    }.items():
        page.locator("#in" + name).fill(value)


def item(page, name):
    el = page.locator(".iniTrail .iniNode").filter(has_text=name)
    el.click()
    expect(el).to_have_attribute("aria-pressed", "true")


def accept(page, text, file=False):
    click(page, "inAccept")
    page.locator("#iniEvidence").fill("Проверены дробные значения")
    page.locator("#iniText").fill(text)
    if file:
        page.locator(".iniMore summary").last.click()
        page.locator("#iniFiles").fill("fees.py")
        page.locator("#iniShare").fill("fees.py")
    click(page, "inConfirm")
    expect(page.locator("#dialogText")).to_contain_text(text)
    click(page, "inConfirm")
    expect(page.locator(".iniMain")).to_contain_text("Проверены дробные значения")


def run():
    with patch("workbench.clients.directories", return_value=[]), session(agent("analysis")) as (
        page, app, folder, srv
    ):
        loc = page.locator
        root = folder.parent / "Доставка"
        root.mkdir()
        (root / "fees.py").write_text("def price(x): return int(x)")
        app.configure(2)
        marker = app.home / "service.json"
        marker.write_text(json.dumps({"port": srv.server_port, "token": srv.token}), "utf-8")
        marker.chmod(0o600)
        loc("#addProject").click()
        loc("#root").fill(str(root))
        click(page, "saveProject")
        expect(loc("#bread")).to_contain_text(root.name)
        loc("#initiatives").click()
        expect(loc(".iniBlank")).to_be_visible()
        click(page, "inNew")
        goal = "Показывать одинаковую стоимость доставки в приложении и на сайте"
        loc("#inGoal").fill(goal)
        loc("#inDecisions").fill("Тарифы берём из расчётного сервиса")
        loc("#inChecks").fill("Для одного адреса клиент и сервис показывают одинаковую цену")
        click(page, "inReview")
        expect(loc("#dialogError")).to_contain_text("обязательный")
        click(page, "inAdd")
        fill(page, "Тарифы", "Таблица цен для расчёта")
        click(page, "inAdd")
        fill(page, "Витрина", "Цена на странице заказа")
        loc("[data-dep]").check()
        page.screenshot(path=artifacts() / "initiative-editor.png")
        delayed = []

        def hold_save(route):
            delayed.append((route, route.fetch()))

        page.route("**/api/initiative-save", hold_save, times=1)
        click(page, "inSave")
        loc("#inRequired").uncheck()
        assert delayed
        with page.expect_response("**/api/initiative-save"):
            delayed[0][0].fulfill(response=delayed[0][1])
        expect(loc("#inRequired")).not_to_be_checked()
        loc("#inRequired").check()
        click(page, "inSave")
        expect(loc("#iniSaved")).to_contain_text("сохранён")
        assert not app.store.all()
        second = page.context.new_page()
        second.goto(srv.url)
        second.locator("#initiatives").click()
        click(second, "inOpen")
        second.locator("#inDecisions").fill("Ручная правка из второго окна")
        click(page, "inReview")
        expect(loc("#modalName")).to_have_text("План и права задач")
        assert not app.store.all()
        click(page, "inConfirm")
        expect(loc(".iniMain")).to_contain_text(goal)
        assert len(app.store.all()) == 2
        click(second, "inSave")
        expect(second.locator("#iniConflict")).to_be_visible()
        expect(second.locator("#inDecisions")).to_have_value("Ручная правка из второго окна")
        second.keyboard.press("Escape")
        click(second, "inLeave")
        second.locator("#initiatives").click()
        click(second, "inOpen")
        expect(second.locator(".iniMain")).to_contain_text(goal)
        first, other = sorted(app.store.all(), key=lambda t: 0 if "Тарифы" in t["goal"] else 1)
        assert first["state"] == other["state"] == "paused"
        cli = launch(app.home, "task", "show", other["id"], "--json")
        assert cli.returncode == 0, cli.stderr
        assert json.loads(cli.stdout)["data"]["id"] == other["id"]
        page.screenshot(path=artifacts() / "initiative-overview.png")
        click(page, "inRun")
        expect(loc("#iniSerial")).to_be_checked()
        click(page, "inConfirm")
        until(lambda: app.store.get(first["id"])["state"] == "done")
        expect(loc("[data-act=inAccept]")).to_be_visible(timeout=12000)
        assert app.store.get(other["id"])["state"] == "paused"
        accept(page, "Базовая цена согласована", True)
        expect(second.locator(".iniMeter strong")).to_have_text("1 / 2", timeout=12000)
        item(page, "Витрина")
        click(page, "inGrant")
        expect(loc("#dialogText")).to_contain_text("Базовая цена согласована")
        expect(loc("#dialogText")).to_contain_text("def price")
        page.screenshot(path=artifacts() / "initiative-handoff.png")
        click(page, "inConfirm")
        click(page, "inStart")
        expect(loc("#iniSerial")).not_to_be_checked()
        click(page, "inConfirm")
        until(lambda: app.store.get(other["id"])["state"] == "done")
        expect(loc("[data-act=inAccept]")).to_be_visible(timeout=12000)
        accept(page, "Тарифы применены")
        expect(loc(".iniMeter strong")).to_have_text("2 / 2")
        click(page, "inFinal")
        loc("#iniNote0").fill("Мои замечания в первом окне")
        page.keyboard.press("Escape")
        click(page, "inStay")
        expect(loc("#iniNote0")).to_have_value("Мои замечания в первом окне")
        click(second, "inFinal")
        second.locator("#iniNote0").fill("Клиент округляет иначе")
        click(second, "inConfirm")
        expect(second.locator(".iniMain")).to_contain_text("Нужна доработка")
        second.close()
        click(page, "inConfirm")
        expect(loc("#iniConflict")).to_be_visible()
        click(page, "inReload")
        expect(loc("#iniLeave")).to_be_visible()
        click(page, "inStay")
        expect(loc("#iniNote0")).to_have_value("Мои замечания в первом окне")
        click(page, "inReload")
        click(page, "inLeave")
        expect(loc(".iniMain")).to_contain_text("Нужна доработка")
        click(page, "inFinal")
        loc("#iniOK0").check()
        loc("#iniNote0").fill("Дробные значения проверены в обоих клиентах")
        click(page, "inConfirm")
        expect(loc(".iniMain")).to_contain_text("Цель достигнута")
        page.screenshot(path=artifacts() / "initiative-final.png")
        item(page, "Тарифы")
        click(page, "inDiscuss")
        expect(loc(".iniReceipt")).to_contain_text(goal)
        loc(".iniReceipt").click()
        expect(loc(".iniMain")).to_contain_text("Тарифы")
        click(page, "inImpact")
        expect(loc("#dialogText")).to_contain_text("Витрина")
        click(page, "inBack")
        click(page, "inAll")
        expect(loc(".iniCard")).to_contain_text(goal)
        loc("#dismiss").click()
        loc("#prefs").click()
        loc("#language").select_option("en")
        click(page, "saveSettings")
        expect(loc("#modal")).not_to_be_visible()
        page.set_viewport_size({"width": 700, "height": 720})
        if not loc("#initiatives").is_visible():
            loc("#paneToggle").click()
        loc("#initiatives").click()
        click(page, "inOpen")
        expect(loc(".iniMain")).to_contain_text("Goal met")
        expect(loc(".iniMain")).not_to_contain_text("awaiting acceptance")
        page.screenshot(path=artifacts() / "initiative-small.png")
        click(page, "inHistory")
        expect(loc("#iniVersion")).to_have_value("1")
        click(page, "inBack")
        click(page, "inImpact")
        click(page, "inConfirm")
        expect(loc(".iniBlank")).to_be_visible()
        assert len(app.store.all()) == 2

        with endpoint() as service:
            profile = app.api_steps.handle("api-save", dict(
                name="Example", protocol="chat", model="writer", auth="none",
                base=service.base, roots=[str(root)]))
            saved = teams.handle(app, "team-save", dict(
                name="Team", approved=True, roots=[str(root)], revision=teams.get(app.store)["revision"],
                roles=dict(primary=dict(connection="gigacode"),
                           planner=dict(connection="api", profile=profile["id"], profileRevision=profile["revision"]))))
            service.response = completion(json.dumps(dict(items=[
                dict(title="Review", outcome="Notes", why="Own audience", ready="Agreed", verify="Read")
            ], checks=["Agreement"])))
            loc("#dismiss").click()
            if not loc("#initiatives").is_visible():
                loc("#paneToggle").click()
            loc("#initiatives").click()
            click(page, "inNew")
            loc("#inGoal").fill("Explain a new tariff")
            loc(".iniGoalForm summary").click()
            loc("#inPlanner").select_option("team/" + saved["saved"])
            click(page, "inRequest")
            expect(loc("#dialogText")).to_contain_text("Explain a new tariff")
            assert not service.calls
            click(page, "inConfirm")
            # The first response reports a different model. It must not be used or replayed.
            expect(loc("#dialogText")).to_contain_text("Outcome unknown")
            assert len(service.calls) == 1
            click(page, "inClear")
            service.response["model"] = "writer"
            loc(".iniGoalForm summary").click()
            loc("#inPlanner").select_option("team/" + saved["saved"])
            click(page, "inRequest")
            click(page, "inConfirm")
            expect(loc(".iniTrail")).to_contain_text("Review")
            assert len(service.calls) == 2
        click(page, "inOne")
        expect(loc("#entry")).to_have_value("Explain a new tariff\n\nAgreement")
        assert len(app.store.all()) == 2
        assert not app.fault
        print("INI01–05: two editors, terminal, isolated planner, handoff, joint review, unlink preview, EN and RU passed")


if __name__ == "__main__":
    run()
