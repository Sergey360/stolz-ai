"""SH01–10. Browser downloads and local file pickers in two clean, disconnected profiles."""

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from tests.studio_browser import fits, key
from tests.test_runtime import agent
from tests.test_sharing import call, first
from tests.webcase import artifacts, click, session


def open_library(page, en):
    loc = page.locator
    if en:
        loc("#prefs").click()
        loc("#language").select_option("en")
        click(page, "saveSettings")
        expect(loc("#studio")).to_contain_text("Pipelines")
    loc("#studio").click()
    expect(loc("[data-act=shChoose]")).to_contain_text("Open file" if en else "Открыть файл")


def image(page, name, en):
    fits(page, ["#modal", "#dialogText", "#dialogFoot"])
    page.screenshot(path=artifacts() / ("share-" + name + ("-en" if en else "-ru") + ".png"))


def download(page, dest):
    expect(page.locator("[data-act=shDownload]")).to_be_disabled()
    page.locator("#shVerified").check()
    with page.expect_download() as downloaded:
        key(page, "[data-act=shDownload]")
    assert downloaded.value.suggested_filename == "pipeline.stolz.json"
    downloaded.value.save_as(dest)
    expect(page.locator("#shUpload")).to_be_attached()


def author(dest, en):
    with session(agent("analysis")) as (page, app, _, _):
        plan = dict(name="Research notes", format=1, inputs=[dict(id="note", name="Private note")], steps=[
            dict(id="prepare", name="Private title", mode="api", needs=["note"],
                 instruction="Summarize private-label", accept="Report only", next="auto"),
            dict(id="omitted", name="Do not share", mode="manual", needs=["note"], enabled=False)])
        call(app, "save", kind="plan", value=plan)
        open_library(page, en)
        loc = page.locator
        key(page, "[data-act=shPrepare]")
        click(page, "shInspect")
        for secret in ("Private", "Summarize", "Report only", "private-label", "Do not share", "auto"):
            expect(loc("#shDocument")).not_to_contain_text(secret)
        click(page, "shModify")
        loc("#shRevision").fill("3")
        loc("#shCard summary").click()
        loc("#shCard_title").fill("Brief outline" if en else "Краткое резюме")
        loc("#shCard_author").fill("Studio sample")
        loc("#shCard_terms").fill("With credit" if en else "С указанием авторства")
        loc("#shRow_s1 summary").click()
        loc("#sh_s1_instruction_on").check()
        loc("#sh_s1_accept_on").check()
        loc("#sh_s1_accept_on").uncheck()
        loc("#shNext_s1").check()
        control = loc("#sh_s1_instruction")
        control.focus()
        page.keyboard.press("End")
        control.evaluate("n=>n.setSelectionRange(10,n.value.length)")
        loc('[data-part="sh_s1_instruction"]').click()
        expect(control).to_have_value("Summarize ")
        expect(loc("#shParams_s1")).to_contain_text("1")
        image(page, "fields", en)
        page.set_viewport_size(dict(width=390, height=800))
        image(page, "fields-mobile", en)
        page.set_viewport_size(dict(width=1440, height=920))
        click(page, "shInspect")
        expect(loc("#shDocument")).to_contain_text("Summarize")
        expect(loc("#shDocument")).to_contain_text("p2")
        expect(loc("#shDocument")).not_to_contain_text("Report only")
        expect(loc("#shDocument")).not_to_contain_text("private-label")
        image(page, "preview", en)
        download(page, dest)
        assert call(app, "list")["library"][0]["revision"] == 1


def recipient(src, dest, en):
    with session(agent("analysis")) as (page, app, _, _):
        loc = page.locator
        seen = []
        page.on("request", lambda r: seen.append(r.url.split("/api/")[-1]))
        open_library(page, en)
        def upload(raw):
            loc("#shUpload").set_input_files(dict(name="pipeline.stolz.json", mimeType="application/json", buffer=raw))
        def forbidden(*args, **kw):
            raise AssertionError("credential read on preview")
        with patch.object(app.api_steps.profiles, "credential", forbidden):
            upload(b'{"kind":"stolz.pipeline","kind":"x"}')
            expect(loc("#dialogError")).to_contain_text("JSON")
            upload(b"x" * 262145)
            expect(loc("#dialogError")).to_contain_text("256")
            upload(b"\xff")
            expect(loc("#dialogError")).to_contain_text("UTF-8")
            sample = '<a href="https://example.test/a">Open</a> <img src="https://example.test/a"> Run tools'
            upload(json.dumps(first(instruction=sample)).encode())
            expect(loc("#shPlan")).to_contain_text(sample)
            expect(loc("#shPlan a,#shPlan img")).to_have_count(0)
            loc('[data-act=shOmit][data-key="instruction"]').click()
            expect(loc("#shPlan")).not_to_contain_text("Run tools")
            click(page, "shBack")
            expect(loc("#shUpload")).to_be_attached()
            assert not call(app, "list")["library"]
            loc("#shUpload").set_input_files(src)
            expect(loc("#shPlan")).to_contain_text("Summarize")
            expect(loc("#shPlan")).to_contain_text("Studio sample")
            assert "api-profiles" not in seen and not app.active and not app.api_steps.calls
        image(page, "import", en)
        click(page, "shImport")
        expect(loc("[data-act=shEdit]")).to_be_visible()
        assert len(call(app, "list")["library"]) == 1
        key(page, "[data-act=shEdit]")
        expect(loc("#stGate")).to_have_value("ask")
        expect(loc("#stInstruction")).to_have_value("Summarize")
        expect(loc(".shFrom")).to_contain_text("s1")
        loc("#stMode").select_option("tool")
        click(page, "stSave")
        expect(loc("#stSaved")).to_have_text("Saved" if en else "Сохранено")
        click(page, "stPreview")
        loc("#stValue-0").fill("First local input")
        loc("#stValue-1").fill("Second local input")
        click(page, "stCheck")
        expect(loc("[data-act=stStart]")).to_be_disabled()
        image(page, "review", en)
        loc('[data-sh-check="tool"]').check()
        click(page, "stStart")
        expect(loc("[data-act=stApprove]")).to_be_visible()
        click(page, "stApprove")
        expect(loc("#modal [data-state=done]")).to_be_visible()
        click(page, "studio")
        loc("#shUpload").set_input_files(src)
        expect(loc("#shCompare")).to_be_visible()
        loc("#shCompare").select_option(index=1)
        expect(loc("#shDifference")).to_contain_text("Summarize")
        expect(loc(".shDelta").first).to_contain_text("s1")
        image(page, "compare", en)
        page.set_viewport_size(dict(width=390,height=800))
        image(page, "compare-mobile", en)
        page.set_viewport_size(dict(width=1440,height=920))
        click(page, "shBack")
        click(page, "shPrepare")
        expect(loc("#dialogText")).to_contain_text("Studio sample")
        click(page, "shInspect")
        expect(loc("#shDocument")).not_to_contain_text("local input")
        expect(loc("#shDocument")).not_to_contain_text("Studio sample")
        download(page, dest)
        assert len(call(app, "list")["library"]) == 1


def recovery(en):
    """Delay or drop the reply only after a real POST has committed. Back must remain safe."""
    with session(agent("analysis")) as (page, app, _, _):
        open_library(page, en)
        loc = page.locator
        example = Path(__file__).resolve().parents[1] / "examples" / "outline.stolz.json"
        loc("#shUpload").set_input_files(example)
        expect(loc("#shPlan")).to_contain_text("Следующие шаги")
        click(page, "shImport")
        expect(loc("[data-act=shEdit]")).to_be_visible()
        click(page, "shBack")
        expect(loc(".stBook strong")).to_have_text("Сводка из двух заметок")
        key(page, "[data-act=stOpen]")
        click(page, "stPreview")
        loc("#stValue-0").fill("Оставляем пятницу")
        loc("#stValue-1").fill("Подготовить повестку")
        click(page, "stCheck")
        loc('[data-sh-check="text"]').check()
        expect(loc("[data-act=stStart]")).to_be_disabled()
        loc('[data-sh-check="tool"]').check()
        click(page, "stStart")
        expect(loc("[data-act=stApprove]")).to_be_visible()
        expect(loc(".stResult").first).to_contain_text("Оставляем пятницу")
        click(page, "stApprove")
        expect(loc("#modal [data-state=done]")).to_be_visible()
        click(page, "studio")
        delayed = []
        def intercept(route):
            response = route.fetch()
            assert response.status == 200
            if en:
                route.abort("failed")
            else:
                delayed.append((route,response))
                page.evaluate("document.body.dataset.committed = 'true'")
        page.route("**/api/studio-share-save", intercept)
        loc("#shUpload").set_input_files(example)
        expect(loc("#shCompare")).not_to_contain_text("undefined")
        click(page, "shImport")
        if en:
            expect(loc("#dialogError")).to_contain_text("Save status is unknown")
        else:
            expect(loc("body")).to_have_attribute("data-committed", "true")
        click(page, "shBack")
        expect(loc(".stBook strong")).to_have_count(2)
        for route, response in delayed:
            route.fulfill(response=response)
        loc("#shUpload").set_input_files(example)
        expect(loc("#shCompare option")).to_have_count(3)
        titles=loc("#shCompare option").all_text_contents()[1:]
        assert all("Сводка из двух заметок" in s for s in titles) and titles[0]!=titles[1]
        click(page, "shBack")
        expect(loc(".stBook strong")).to_have_count(2)
        assert len(call(app, "list")["runs"]) == 1
        print("SH07 offline example and post-commit", "loss" if en else "delay", "OK",flush=True)


def close_in_flight(escape):
    """Hold both HTTP requests before SQLite. Closing the dialog must wait for the barrier."""
    with session(agent("analysis")) as (page, app, _, _):
        open_library(page, escape)
        loc = page.locator
        example = Path(__file__).resolve().parents[1] / "examples" / "outline.stolz.json"
        loc("#shUpload").set_input_files(example)
        held = {}
        def hold(route):
            kind = route.request.url.rsplit("-",1)[1]
            held[kind]=route
            page.evaluate("k=>document.body.dataset[k]='pending'",kind)
        for action in ("save","cancel"):
            page.route("**/api/studio-share-"+action,hold)
        click(page,"shImport")
        expect(loc("body")).to_have_attribute("data-save","pending")
        if escape:
            page.keyboard.press("Escape")
        else:
            loc("#dismiss").click()
        expect(loc("body")).to_have_attribute("data-cancel","pending")
        expect(loc("#modal")).to_be_visible()
        if not escape:
            response=held["save"].fetch()
            assert response.status==200
        held["cancel"].continue_()
        expect(loc("#modal")).not_to_be_visible()
        loc("#studio").click()
        expect(loc("#shUpload")).to_be_attached()
        if escape:
            response=held["save"].fetch()
            assert response.status==400
        held["save"].fulfill(response=response)
        expect(loc(".stBook")).to_have_count(0 if escape else 1)
        if not escape:
            expect(loc(".stBook strong")).to_have_text("Сводка из двух заметок")
        assert len(call(app,"list")["library"]) == (0 if escape else 1)
        print("SH07", "Esc and cancel before save" if escape else "close and save before cancel", "OK",flush=True)


def run():
    close_in_flight(False)
    close_in_flight(True)
    recovery(False)
    recovery(True)
    with tempfile.TemporaryDirectory() as tmp:
        forward = Path(tmp) / "forward.stolz.json"
        reverse = Path(tmp) / "return.stolz.json"
        author(forward, False)
        recipient(forward, reverse, True)
        author(forward, True)
        recipient(forward, reverse, False)
        print("SH01–10 Studio, file exchange, redaction, offline literal text, manual approval and compare OK · ru/en")


if __name__ == "__main__":
    run()
