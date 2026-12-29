"""PLN07–09. Real keyboard, list/map edits, attachment previews, downloads and version changes."""

import base64

from playwright.sync_api import expect

from tests.api_endpoint import completion, endpoint
from tests.material_fixture import swatch
from tests.studio_browser import fits, key
from tests.test_runtime import agent
from tests.webcase import artifacts, click, session, until


def desktop_entry():
    """PD02. Exchange a single-use native grant for a distinct, same-profile tab."""
    with session(agent("analysis")) as (prior, app, folder, service):
        prior.locator("#entry").fill("Локальная заметка")
        page = prior.context.new_page()
        grant = service.windows.issue_studio()
        uri = service.origin + "/_stolz/studio#" + grant
        page.goto(uri)
        expect(page.locator("[data-act=stFileSample]")).to_be_visible()
        assert page.url == service.origin + "/"
        assert page.evaluate('sessionStorage.getItem("aw-token")') not in (grant, service.token, None)
        assert not app.store.cards([])
        rejected = prior.context.new_page()
        rejected.goto(uri)
        expect(rejected.locator("body")).to_contain_text("Reopen pipelines")
        assert not rejected.evaluate('sessionStorage.getItem("aw-token")')
        rejected.close()
        key(page, "[data-act=stFileSample]")
        key(page, ".stCard")
        page.locator("#stValue-0").fill("Весна")
        page.locator("#stValue-1").set_input_files(
            dict(name="view.png", mimeType="image/png", buffer=swatch(bytes([10, 90, 75]), 60, 48))
        )
        expect(page.locator(".stUploadInfo img")).to_be_visible()
        for name in ("stPreview", "stCheck", "stStart", "stUsePicked"):
            key(page, f"[data-act={name}]")
        expect(page.locator(".stMaterialList img")).to_have_attribute("data-ready", "true")
        key(page, "[data-act=stUsePicked]")
        expect(page.locator("[data-act=stApprove]")).to_be_visible()
        with page.expect_download() as downloaded:
            key(page, ".stResult [data-act=stDownload]")
        assert downloaded.value.suggested_filename == "materials.zip"
        click(page,"stApprove")
        expect(page.locator("#modal [data-state=done]")).to_be_visible()
        expect(prior.locator("#entry")).to_have_value("Локальная заметка")
        page.close()
        prior.locator("#prefs").click()
        prior.locator("#language").select_option("en")
        click(prior, "saveSettings")
        expect(prior.locator("#studio")).to_contain_text("Pipelines")
        other = prior.context.new_page()
        other.goto(service.origin + "/_stolz/studio#" + service.windows.issue_studio())
        expect(other.locator("#modal")).to_contain_text("Pipelines")
        expect(other.locator("[data-act=stFileSample]")).to_be_visible()
        other.close()
        print("Desktop handoff OK: grant, replay, same workspace, RU/EN, ZIP, retained input")


def run():
    with endpoint() as service, session(agent("analysis")) as (page, app, folder, _):
        loc = page.locator
        png = lambda name: page.screenshot(path=artifacts() / ("materials-" + name + ".png"))
        act = lambda name: click(page, name)
        press = lambda name: key(page, '[data-act="'+name+'"]')
        picture = lambda color: dict(name="card.png", mimeType="image/png", buffer=swatch(color, 240, 156))
        key(page, "#studio")
        press("stFileSample")
        expect(loc(".stCard")).to_have_count(5)
        expect(loc(".stMapEdges path")).to_have_count(4)
        fits(page, ["#modal", "#dialogText", ".stBoard", ".stProps"])
        png("map")
        page.set_viewport_size(dict(width=390, height=800))
        key(page, ".stCard")
        loc("#stValue-0").fill("Короткий текст")
        loc("#stValue-1").set_input_files(picture(b"\x17\x81\x78"))
        expect(loc(".stUploadInfo img")).to_be_visible()
        for i in range(7):
            loc("#stValue-1").set_input_files(picture(b"\x17\x81\x78") | {"name":f"art-{i}.png"})
            expect(loc(".stUploadInfo b")).to_have_text(f"art-{i}.png")
        until(lambda: len(app.staging) == 1)
        loc("#stValue-1").set_input_files(dict(name="bad.png", mimeType="image/png", buffer=b"invalid"))
        expect(loc("#dialogError")).to_be_visible()
        expect(loc(".stUploadInfo b")).to_have_text("art-6.png")
        expect(loc(".stUploadInfo img")).to_be_visible()
        press("stInput")
        loc("#stName-2").fill("Таблица")
        loc("#stFormat-2").select_option("file")
        loc("#stValue-2").set_input_files(dict(name="table.csv",mimeType="text/csv",buffer=b"a\n3"))
        expect(loc(".stUploadInfo b").last).to_have_text("table.csv")
        last = loc(".stCard").last
        last.focus()
        page.keyboard.press("Enter")
        expect(loc("#stTool")).to_have_value("bundle")
        press("stMapLink")
        table = loc(".stCard").nth(2)
        table.focus()
        page.keyboard.press("Enter")
        expect(table).to_have_attribute("aria-pressed","true")
        press("stMapLink")
        expect(loc(".stMapEdges path")).to_have_count(5)
        key(page,"#stView0")
        expect(loc("#stLink2")).to_be_checked()
        selected = loc("#stStepTitle").input_value()
        page.keyboard.press("Alt+Shift+ArrowUp")
        expect(loc(".stNodeText .stBad").first).to_be_visible()
        key(page,"#stView1")
        expect(loc(".stEdgeBad").first).to_be_visible()
        page.keyboard.press("Alt+Shift+ArrowDown")
        expect(loc(".stEdgeBad")).to_have_count(0)
        expect(loc("#stStepTitle")).to_have_value(selected)
        key(page,'[data-z="0"]')
        fits(page, ["#modal", "#dialogText", ".stBoard", ".stProps"])
        fits(page,[".stMapScroller"])
        png("narrow")
        page.keyboard.press("Control+s")
        expect(loc("#stSaved")).to_have_text("Сохранено")
        page.set_viewport_size(dict(width=1440,height=920))
        key(page,'[data-z="0"]')
        png("packed")
        press("stPreview")
        press("stCheck")
        expect(loc(".stReview .stPreviewImage")).to_be_visible()
        expect(loc(".stReview")).to_contain_text("table.csv")
        png("confirm")
        press("stStart")
        press("stUsePicked")
        expect(loc(".stMaterialList img")).to_have_attribute("data-ready","true")
        png("choice")
        press("stUsePicked")
        expect(loc("[data-act=stApprove]")).to_be_visible()
        with page.expect_download() as downloaded:
            key(page, ".stResult [data-act=stDownload]")
        assert downloaded.value.suggested_filename == "materials.zip"
        act("stApprove")
        expect(loc("#modal [data-state=done]")).to_be_visible()
        assert not service.calls
        loc(".stCard").nth(1).click()
        act("stReplace")
        loc("#stReplacement").set_input_files(picture(b"\xf1\xa7\x52"))
        expect(loc(".stUploadInfo img")).to_be_visible()
        press("stPutVersion")
        expect(loc("#modal [data-state=paused]")).to_be_visible()
        expect(loc(".stResult .stLabel").first).to_contain_text("v2")
        act("stCompare")
        expect(loc(".stCompare img").last).to_have_attribute("data-ready","true")
        expect(loc(".stResult img").first).to_have_attribute("data-ready","true")
        loc("#stBlend").focus()
        page.keyboard.press("ArrowRight")
        expect(loc("#stBlend")).to_have_value("51")
        png("versions")
        press("stSelectVersion")
        press("stPutSelection")
        expect(loc(".stResult .stLabel").first).to_contain_text("v1")
        key(page, ".stResult [data-act=stAccess]")
        act("stPutAccess")
        expect(loc(".stResult")).to_contain_text("Передача закрыта")
        key(page,".stResult [data-act=stAccess]")
        act("stPutAccess")
        act("stCurrent")
        act("stResume")
        press("stUsePicked")
        act("stApprove")
        expect(loc("#modal [data-state=done]")).to_be_visible()
        loc("#dismiss").click()
        loc("#prefs").click()
        loc("#language").select_option("en")
        loc("#scale").select_option("150")
        act("saveSettings")
        expect(loc("#studio")).to_contain_text("Pipelines")
        page.reload()
        loc("#themeButton").click()
        loc("#studio").click()
        act("stInspect")
        expect(loc(".stCard")).to_have_count(6)
        key(page,"[data-z='0']")
        expect(loc(".stResult")).to_contain_text("materials.zip")
        fits(page, ["#modal", "#dialogText", ".stBoard", ".stProps"])
        png("large-night")
        act("stAgain")
        act("stPreview")
        expect(loc(".stFileLabel")).to_have_count(0)
        expect(loc("#stValue-0")).to_have_value("")
        assert not service.calls
        print("PLN07–09 UI OK: links, list, keyboard, PNG, CSV, ZIP, versions, access, narrow, RU/EN, zoom.")


def exchange():
    with endpoint() as service, session(agent("analysis")) as (page, app, folder, _):
        act = lambda name: click(page, name)
        loc = page.locator
        loc("#prefs").click()
        loc("[data-tab=apiModels]").click()
        act("apiAdd")
        loc("#apiName").fill("Studio media")
        loc("#apiBase").fill(service.base)
        loc("#apiAuth").select_option("none")
        loc("#apiModel").fill("old-model")
        loc("#apiFeatures summary").click()
        loc("#apiCap_vision").check()
        loc("#apiModel").fill("example-model")
        expect(loc("#apiCap_vision")).not_to_be_checked()
        loc("#apiCap_vision").check()
        loc("#apiProtocol").select_option("responses")
        expect(loc("#apiCap_vision")).not_to_be_checked()
        loc("#apiProtocol").select_option("chat")
        for feature in ["vision","generate","pdf"]:
            loc("#apiCap_"+feature).check()
        loc("#apiDetached").check()
        act("apiSave")
        expect(loc("#apiList")).to_contain_text("Studio media")
        loc("#dismiss").click()
        service.response = completion("Blue") | dict(usage={"total_tokens": 103})
        service.prices = ["0.000024"]
        for turn in ("vision","generate"):
            loc("#studio").click()
            act("stNew")
            if turn == "vision":
                loc("#stFormat-0").select_option("image")
                jpeg = page.evaluate("""() => {
                    const el=document.createElement("canvas"), ctx=el.getContext("2d");
                    ctx.fillStyle="#2244ed";
                    ctx.fillRect(0,0,el.width,el.height);
                    return el.toDataURL("image/jpeg").split(",")[1];
                }""")
                loc("#stValue-0").set_input_files(dict(name="photo.jpg", mimeType="image/jpeg",
                                                        buffer=base64.b64decode(jpeg)))
                expect(loc(".stUploadInfo img")).to_be_visible()
            else:
                loc("#stValue-0").fill("A tiny blue square")
                service.response = dict(data=[dict(b64_json=base64.b64encode(swatch()).decode())])
            act("stAppend")
            loc("#stMode").select_option("api")
            loc("#stConnection").select_option(index=1)
            loc("#stInstruction").fill("Name the colour" if turn == "vision" else "Prepare an illustration")
            if turn == "generate":
                loc("#stOutputType").select_option("image")
            act("stPreview")
            act("stCheck")
            expect(loc(".stReview")).to_contain_text("example-model")
            assert len(service.calls) == (0 if turn == "vision" else 1)
            act("stStart")
            expect(loc("#modal [data-state=done]")).to_be_visible()
            if turn == "vision":
                expect(loc(".stResult")).to_contain_text("Blue")
                assert service.calls[0][1]["messages"][1]["content"][1]["image_url"]["url"].endswith(jpeg)
                loc(".stLog summary").last.click()
                expect(loc(".stTry")).to_contain_text("0.000024 USD")
                expect(loc(".stTry")).to_contain_text("103")
            else:
                expect(loc(".stResult img")).to_have_attribute("data-ready","true")
                assert service.calls[1][0] == "/v1/images/generations"
            loc("#dismiss").click()
        assert len(service.calls) == 2
        print("Studio model formats OK: JPEG to Chat, Images API to PNG, cost and token receipt, capability reset.")


if __name__ == "__main__":
    desktop_entry()
    exchange()
    run()
