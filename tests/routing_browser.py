"""Recipient consent, conflict resolution and handoff from Desktop. All traffic stays local."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from tests.api_endpoint import completion, endpoint
from tests.webcase import add, artifacts, click, session, until
from workbench import resources


def run():
    with tempfile.TemporaryDirectory() as tmp, patch.object(resources, "DIRECTORY", Path(tmp) / "claims"):
        trace = Path(tmp) / "requests.jsonl"
        command = [sys.executable, "-IB", str(Path(__file__).with_name("review_peer.py").resolve()),
                   "normal", str(trace)]
        with session(command) as (page, app, folder, server), endpoint() as service:
            service.response = completion(json.dumps(dict(decision="accept", findings=[])))
            profile = app.api_steps.handle("api-save", dict(
                name="Model service", protocol="chat", model="example-model", auth="none",
                base=service.base, roots=[str(folder)], efforts=["high"]))
            loc = page.locator
            add(page, folder)
            loc("[data-mode=code]").click()
            loc("#write").fill("fees.py")
            loc("#entry").fill("Исправить округление цен.")
            loc("#members").click()
            expect(loc("#modalName")).to_contain_text("Исполнители")
            click(page, "routeAdd")
            loc("#op0Source").select_option("gigacode")
            click(page, "routeAdd")
            loc("#op1Source").select_option("api/" + profile["id"])
            loc("#op1Effort").select_option("high")
            page.screenshot(path=artifacts() / "review-panel.png")
            click(page, "routePreview")
            expect(loc("#dialogText")).to_contain_text("Model service")
            click(page, "routeApply")
            expect(loc("#dialogError")).to_be_visible()
            assert not app.store.all()
            loc("#allowRouting").check()
            click(page, "routeApply")
            expect(loc("#entry")).to_have_value("Исправить округление цен.")
            expect(loc("#members b")).to_have_text("2")
            loc("#send").click()
            expect(loc(".reviewCard")).to_contain_text("Оценки расходятся", timeout=25000)
            key = app.store.all()[0]["id"]
            assert len(service.calls) == 1
            click(page, "reviewInfo")
            expect(loc(".opinionRow")).to_have_count(2)
            expect(loc(".opinionRow .reviewFinding b")).to_have_count(0)
            expect(loc("#dialogText")).to_contain_text("<b>bad</b>")
            page.screenshot(path=artifacts() / "review-choice.png")
            loc("#opinionItem0").check()
            loc("#opinionNote").fill("Проверил ожидаемое округление.")
            click(page, "reviewReturn")
            expect(loc(".reviewCard")).to_contain_text("Рецензент одобрил изменения", timeout=25000)
            assert len(service.calls) == 2
            loc("#entry").fill("Уточнить правила округления")
            loc("#members").click()
            loc("#switchAuthor").check()
            loc('[data-act=routeLoad][data-slot=writer]').click()
            loc("#writerModel").select_option("pro")
            loc("#writerEffort").select_option("high")
            page.screenshot(path=artifacts() / "switch-author.png")
            click(page, "routePreview")
            expect(loc(".routePreview")).to_contain_text("GigaCode")
            expect(loc(".routePreview")).to_contain_text("pro · high")
            expect(loc(".routePreview")).not_to_contain_text("PRIVATE")
            loc("#allowRouting").check()
            click(page, "routeApply")
            expect(loc("#modal")).not_to_be_visible()
            until(lambda: app.store.get(key).get("handoffWait"))
            expect(loc("#entry")).to_have_value("Уточнить правила округления")
            assert not app.store.get(key)["session"]
            loc("#send").click()
            expect(loc("#modal")).to_contain_text("Получатель черновика")
            expect(loc("#modal")).to_contain_text("pro · high")
            click(page, "dismiss")
            expect(loc("#entry")).to_have_value("Уточнить правила округления")
            loc("#prefs").click()
            loc("#language").select_option("en")
            click(page, "saveSettings")
            other = page.context.new_page()
            other.set_viewport_size({"width": 375, "height": 812})
            link = server.origin + "/_stolz/studio#" + server.windows.issue_studio(key)
            assert key not in link
            other.goto(link)
            expect(other.locator("#modal")).to_contain_text("Approved")
            assert other.url == server.origin + "/"
            assert other.locator("#dialogText").evaluate("e => e.scrollWidth <= e.clientWidth+1")
            other.screenshot(path=artifacts() / "opinion-small.png")
            click(other, "dismiss")
            other.locator("#members").click()
            expect(other.locator("#modal")).to_contain_text("Participants")
            other.locator("#switchAuthor").check()
            assert other.locator("#dialogText").evaluate("e => e.scrollWidth <= e.clientWidth+1")
            other.screenshot(path=artifacts() / "handoff-small.png")
            other.keyboard.press("Escape")
            expect(other.locator("#modal")).not_to_be_visible()
            # A draft typed for the new recipient gets replaced by the remote draft of
            # the previous window. Its local confirmation must not follow the text.
            with other.expect_response("**/api/draft") as saved:
                other.locator("#entry").fill("")
                other.locator("#entry").fill("Addressed to the current agent")
            assert saved.value.ok
            loc("#entry").fill("Earlier draft in another window")
            expect(loc('[data-act=mine]')).to_be_visible()
            with page.expect_response("**/api/draft") as overwritten:
                click(page, "mine")
            assert overwritten.value.ok
            other.locator("#entry").fill("Keep current draft")
            expect(other.locator('[data-act=theirs]')).to_be_visible()
            click(other, "theirs")
            expect(other.locator("#entry")).to_have_value("Earlier draft in another window")
            other.locator("#send").click()
            expect(other.locator("#modal")).to_contain_text("Draft recipient")
            expect(other.locator("#modal")).to_contain_text("pro · high")
            click(other, "dismiss")
            other.close()
            assert not app.store.get(key)["session"]
            print("Routing: one-shot Desktop target, RU/EN, opinions, manual return, CLI catalog and draft OK")


if __name__ == "__main__":
    run()
