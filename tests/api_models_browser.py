"""AM07. Exercise both languages, actual selected text, manual input and a delayed reply."""

import uuid

from playwright.sync_api import expect

from .api_endpoint import completion, endpoint
from .test_runtime import agent
from .webcase import artifacts, click, session, until


def run():
    with endpoint() as api, session(agent("analysis")) as (page, app, root, _):
        loc = page.locator
        key = app.submit(dict(root=str(root), change="add-prices", mode="analysis", route="cli",
                              split="manual", goal="Проверить правила округления"))
        loc(".taskLink[data-id='" + key + "']").click()
        expect(loc("#report")).to_contain_text("int truncates the value")
        original = app.store.get(key)
        secret = uuid.uuid4().hex
        loc("#prefs").click()
        loc("[data-tab=apiModels]").click()
        expect(loc("#modal")).to_contain_text("Модели по API")
        click(page, "apiAdd")
        loc("#apiName").fill("Proofreader")
        loc("#apiBase").fill(api.base)
        loc("#apiKey").fill(secret)
        expect(loc(".apiRoots input")).not_to_be_checked()
        loc(".apiRoots input").check()
        click(page, "apiSave")
        expect(loc("#apiList")).to_contain_text("Proofreader")
        assert not api.calls
        click(page, "apiCatalog")
        expect(loc("#apiKey")).to_have_value("")
        assert api.calls == [("/v1/models", None, "Bearer " + secret)]
        loc("#apiPick").select_option("writer")
        loc("#apiEffort").select_option("high")
        click(page, "apiSave")
        expect(loc("#apiList")).to_contain_text("writer")
        click(page, "dismiss")

        # Select a substring as a user would. A selection outside the task must never be copied.
        selected = loc("#report").evaluate("""e => {
            const node = document.createTreeWalker(e, NodeFilter.SHOW_TEXT).nextNode();
            const r = document.createRange();
            r.setStart(node, 4); r.setEnd(node, 13);
            const s = getSelection(); s.removeAllRanges(); s.addRange(r);
            return s.toString();
        }""")
        assert selected == "truncates"
        click(page, "apiCompose")
        expect(loc("#apiInput")).to_have_value(selected)
        expect(loc("#apiStepEffort")).to_have_value("high")
        loc("#apiInstruction").fill("Explain")
        click(page, "apiPreview")
        click(page, "apiRevise")
        expect(loc("#apiInstruction")).to_have_value("Explain")
        expect(loc("#apiInput")).to_have_value(selected)
        expect(loc("#apiStepEffort")).to_have_value("high")
        loc("#apiInstruction").fill("Explain this word")
        click(page, "apiPreview")
        expect(loc("#dialogText")).to_contain_text(api.base + "/chat/completions")
        expect(loc("#dialogText")).not_to_contain_text("the value")
        assert len(api.calls) == 1
        page.screenshot(path=artifacts() / "api-preview.png")
        api.response = completion("<b>plain text</b> & advice")
        click(page, "apiSend")
        expect(loc("#dialogText")).to_contain_text("<b>plain text</b>")
        assert not loc("#dialogText b").count()
        assert api.calls[-1] == ("/v1/chat/completions", {
            "model": "writer", "reasoning_effort": "high", "messages": [
                {"role": "system", "content": "Explain this word"},
                {"role": "user", "content": selected},
            ]}, "Bearer " + secret)
        assert not page.evaluate("""k => [localStorage, sessionStorage].some(
            storage => JSON.stringify(storage).includes(k))""", secret)
        click(page, "apiReturn")
        expect(loc("#dialogText")).to_contain_text("GigaCode")
        expect(loc("#dialogText")).to_contain_text(original["session"][:8])
        click(page, "confirm")
        expect(loc("#dialogText")).to_contain_text("Передача автору")
        until(lambda: app.store.get(key)["state"] == "review")
        new = app.store.get(key)
        assert new["session"] == original["session"] and new["revision"] == original["revision"] + 1
        assert new["decisions"] == original["decisions"]
        click(page, "apiCheck")
        expect(loc("#dialogText")).to_contain_text("Доставлено")
        click(page, "apiBack")
        expect(loc("#apiTimeline")).to_contain_text("Доставлено")
        loc("#dismiss").click()
        expect(loc("[data-act=results]")).to_be_visible()

        loc("#prefs").click()
        loc("#language").select_option("en")
        click(page, "saveSettings")
        expect(loc("#prefs")).to_contain_text("Settings")
        loc("#prefs").click()
        loc("[data-tab=apiModels]").click()
        expect(loc("#apiList")).to_contain_text("Proofreader")
        click(page, "apiEdit")
        expect(loc("#apiKey")).to_have_value("")
        loc("#apiProtocol").select_option("responses")
        loc("#apiModel").fill("manual")
        expect(loc("#apiEffort")).to_be_disabled()
        click(page, "apiSave")
        expect(loc("#apiList")).to_contain_text("manual")
        click(page, "dismiss")
        page.set_viewport_size({"width": 390, "height": 780})
        click(page, "apiCompose")
        loc("#apiInstruction").fill("Test")
        loc("#apiInput").fill("Second fragment")
        with page.expect_response("**/api/api-preview") as checked:
            click(page, "apiPreview")
        reply = checked.value
        assert reply.ok, reply.json().get("code")
        expect(loc("#dialogText")).to_contain_text(api.base + "/responses")
        assert loc("#modal").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        api.response = None
        api.entered.clear()
        api.delay = True
        click(page, "apiSend")
        assert api.entered.wait(5)
        click(page, "apiCancel")
        expect(loc("#dialogText")).to_contain_text("Outcome unknown")
        api.release.set()
        assert len(api.calls) == 3
        assert api.calls[-1][1] == dict(model="manual", instructions="Test",
                                      input="Second fragment", store=False)
        click(page, "apiBack")
        expect(loc("#apiTimeline")).to_contain_text("Outcome unknown")
        expect(loc("#apiTimeline")).to_contain_text("Delivered")
        expect(loc("#apiTimeline")).to_contain_text("Cancelled before sending")
        page.screenshot(path=artifacts() / "api-history-en.png")
        print("AM07 · RU and EN · projected input, two formats, return, cancellation and history OK")


if __name__ == "__main__":
    run()
