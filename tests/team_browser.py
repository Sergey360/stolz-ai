"""Exercise team selection, delivery and a hand-picked document on loopback."""

from playwright.sync_api import expect

from .api_endpoint import completion, endpoint
from .managed_peer import Peer
from .webcase import add, artifacts, click, session


def run():
    peer = Peer()
    with peer.installed(), endpoint() as api, session(None) as (page, app, folder, _):
        loc = page.locator
        add(page, folder)
        row = app.api_steps.handle("api-save", dict(
            name="Proofreader", protocol="chat", model="example-model", auth="none",
            base=api.base, roots=[str(folder)], efforts=["high"],
        ))
        loc("#prefs").click()
        loc("[data-tab=teams]").click()
        click(page, "newTeam")
        loc("#teamName").fill("Проверка расчётов")
        loc("#member").select_option("codex")
        click(page, "checkMember")
        loc("#memberModel").select_option("writer")
        loc("#memberEffort").select_option("high")
        loc("[data-role=documentation]").click()
        loc("#member").select_option("api/" + row["id"])
        loc("#memberEffort").select_option("high")
        loc("#memberCap").fill("4")
        expect(loc("#teamRoot0")).to_be_checked()
        click(page, "saveTeam")
        expect(loc("#dialogError")).to_be_visible()
        loc("#teamApproved").check()
        page.screenshot(path=artifacts() / "team-editor.png")
        page.set_viewport_size(dict(width=390, height=800))
        for sel in ("#modal", "#dialogText", ".teamPanel"):
            assert not loc(sel).evaluate("el => el.scrollWidth > el.clientWidth + 2"), sel
        page.screenshot(path=artifacts() / "team-compact.png")
        page.set_viewport_size(dict(width=1440, height=920))
        click(page, "saveTeam")
        expect(loc(".teamLine")).to_contain_text("Проверка расчётов")
        click(page, "dismiss")
        assert not api.calls and not peer.sent
        click(page, "pickTeam")
        loc("#pickRoster").select_option(index=1)
        expect(loc("#dialogText")).to_contain_text("Proofreader")
        expect(loc("#dialogText")).to_contain_text("writer")
        click(page, "useTeam")
        expect(loc("#profile")).to_contain_text("Codex")
        loc("#entry").fill("Запрос, который не попадёт в документ")
        loc("#send").click()
        expect(loc("#report")).to_contain_text("Prices reviewed", timeout=15000)
        before = app.store.all()[0]
        assert before["team"]["roles"]["documentation"]["budget"] == 4
        click(page, "teamInfo")
        expect(loc("#modal")).to_contain_text("writer")
        click(page, "dismiss")
        click(page, "teamDocument")
        expect(loc("#noteText")).to_have_value("Prices reviewed")
        loc("#noteText").fill("Только итог")
        loc("#noteGoal").fill("Сформулируй кратко")
        api.response = completion("Draft for evidence")
        click(page, "sendDocument")
        expect(loc("#modal .teamText")).to_have_text("Draft for evidence", timeout=15000)
        assert len(api.calls) == 1
        assert "Только итог" in str(api.calls[0]) and "Prices reviewed" not in str(api.calls[0])
        assert before["goal"] not in str(api.calls[0])
        click(page, "dismiss")
        loc("#prefs").click()
        loc("#language").select_option("en")
        click(page, "saveSettings")
        expect(loc("#prefs")).to_contain_text("Settings")
        page.reload()
        expect(loc(".teamActivity")).to_contain_text("Draft a document")
        loc(".teamActivity summary").last.click()
        expect(loc(".teamActivity .teamText").last).to_have_text("Draft for evidence")
        assert len(api.calls) == 1
        assert app.store.get(before["id"])["session"] == before["session"]
        page.screenshot(path=artifacts() / "team-en.png")
        print("Team editor, RU/EN, compact, isolated document, reload OK")


if __name__ == "__main__":
    run()
