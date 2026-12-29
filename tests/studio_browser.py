"""PLN04–06. Exercise the real Studio, including keyboard, switching language and narrow windows."""

from playwright.sync_api import expect

from tests.api_endpoint import endpoint
from tests.test_runtime import agent
from tests.webcase import add, artifacts, click, session


def fits(page, selectors):
    for sel in selectors:
        assert not page.locator(sel).first.evaluate("n => n.scrollWidth > n.clientWidth + 2"), sel


def key(page, selector):
    button = page.locator(selector).first
    button.focus()
    page.keyboard.press("Enter")


def run():
    with endpoint() as service, session(agent("analysis")) as (page, app, folder, _):
        loc = page.locator
        png = lambda name: page.screenshot(path=artifacts() / ("studio-" + name + ".png"))
        profile = app.api_steps.handle("api-save", dict(
            name="Editor", protocol="chat", model="example-model", auth="none", standalone=True,
            base=service.base, roots=[str(folder)], efforts=["high"],
        ))
        loc("#studio").click()
        expect(loc(".stWelcome")).to_be_visible()
        png("intro")
        click(page,"stSample")
        loc("#stConnection").select_option("api/" + profile["id"])
        loc("#stEffort").select_option("high")
        loc(".stNode button").nth(1).click()
        loc("#stConnection").select_option("gigacode")
        png("sample")
        click(page,"stDown")
        expect(loc(".stNode .stBad").first).to_be_visible()
        click(page,"stUp")
        expect(loc(".stNode .stBad")).to_have_count(0)
        loc("#stEnabled").uncheck()
        expect(loc(".stNode .stBad").first).to_be_visible()
        loc("#stEnabled").check()
        click(page, "stDelete")
        expect(loc(".stNode .stBad")).to_have_count(1)
        click(page, "stUndo")
        expect(loc(".stNode .stBad")).to_have_count(0)
        page.keyboard.press("Control+s")
        expect(loc("#stSaved")).to_have_text("Сохранено")
        page.set_viewport_size(dict(width=390, height=800))
        fits(page, ["#modal", "#dialogText", ".stBoard", ".stProps"])
        png("mobile")
        page.set_viewport_size(dict(width=1440,height=920))
        loc("#dismiss").click()
        page.reload()
        loc("#studio").click()
        expect(loc(".stBook")).to_contain_text("Вторая редакция")
        click(page, "stNew")
        loc("#stTitle").fill("Сводка и публикация")
        loc("#stValue-0").fill("Первая часть")
        key(page, "[data-act=stAppend]")
        loc("#stStepTitle").fill("Выдержка")
        loc("#stInstruction").fill("Выберите главный вывод")
        key(page, "[data-act=stAppend]")
        loc("#stStepTitle").fill("Сводка")
        loc("#stMode").select_option("tool")
        loc("#stTool").select_option("outline")
        loc("#stLink0").check()
        loc("#stGate").select_option("ask")
        click(page, "stPreview")
        click(page, "stCheck")
        expect(loc("#modal [data-act=stStart]")).to_be_visible()
        assert not service.calls
        click(page, "stStart")
        loc("#stSupply").fill("Вторая часть")
        click(page, "stProvide")
        expect(loc(".stResult")).to_contain_text("Вторая часть")
        expect(loc(".stResult")).to_contain_text("Первая часть")
        expect(loc(".stResult .md h2")).to_have_count(2)
        loc(".stResult summary").click()
        expect(loc(".stResult pre").first).to_contain_text("## ")
        png("approval")
        click(page,"stApprove")
        expect(loc("[data-state=done]")).to_be_visible()
        assert not service.calls
        loc("#dismiss").click()
        add(page,folder)
        loc("#entry").fill("Работа для диалога")
        loc("#send").click()
        expect(loc("#report")).to_be_visible(timeout=16000)
        before = app.store.all()[0]
        click(page,"studioHistory")
        expect(loc(".stNodeText").first).to_contain_text("Работа автора")
        assert before["goal"] not in loc("#dialogText").inner_text()
        loc("#dismiss").click()
        click(page,"stDiscard")
        loc("#report").evaluate("""n => {
           const range=document.createRange(), s=getSelection();
           range.selectNodeContents(n);
           s.removeAllRanges();
           s.addRange(range);
        }""")
        click(page, "studioUse")
        loc("#stConnection").select_option("api/"+profile["id"])
        loc("#stInstruction").fill("Проверьте итог")
        click(page,"stReturn")
        click(page,"stPreview")
        loc("#stValue-0").fill("Выбранный фрагмент")
        click(page,"stCheck")
        expect(loc(".stReview")).to_contain_text("example-model")
        png("preview")
        click(page,"stStart")
        expect(loc("[data-act=stApprove]")).to_be_visible(timeout=15000)
        click(page,"stApprove")
        expect(loc("[data-state=done]")).to_be_visible()
        assert app.store.get(before["id"])["session"] == before["session"]
        assert len(service.calls) == 1
        assert "Выбранный фрагмент" in str(service.calls) and before["goal"] not in str(service.calls)
        loc("#dismiss").click()
        expect(loc(".stReceipt")).to_be_visible()
        expect(loc(".stReceipt")).to_contain_text("example-model · v1")
        expect(loc(".stReceipt")).to_contain_text("Проверьте итог")
        loc("#prefs").click()
        loc("#language").select_option("en")
        loc("#scale").select_option("150")
        click(page,"saveSettings")
        expect(loc("#studio")).to_contain_text("Pipelines")
        page.reload()
        loc("#themeButton").click()
        loc(".stReceipt").first.click()
        expect(loc("#modal [data-state=done]")).to_contain_text("Completed")
        click(page,"stAgain")
        expect(loc("#stInstruction")).to_have_value("Проверьте итог")
        fits(page, ["#modal", "#dialogText", ".stBoard", ".stProps"])
        png("large-night")
        click(page,"stPreview")
        expect(loc("#stValue-0")).to_have_value("")
        assert len(service.calls) == 1
        print("Studio OK: list, reordering, links, keyboard, manual, local tool, API and author, RU/EN, compact.")


if __name__ == "__main__":
    run()
