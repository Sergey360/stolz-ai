"""SP01, SP04–SP10. The full UI talks to local simulated services. No user data."""

import os

from playwright.sync_api import expect

from tests.api_endpoint import endpoint
from tests.media_fixture import clip, sound
from tests.studio_browser import fits, key
from tests.test_runtime import agent
from tests.webcase import artifacts, click, session
from workbench import provider_budget, studio_actions as ops


def run(en):
    with endpoint() as service, session(agent("analysis")) as (page, app, folder, _):
        loc = page.locator
        code = "en" if en else "ru"
        if en:
            loc("#prefs").click()
            loc("#language").select_option("en")
            click(page, "saveSettings")
            expect(loc("#studio")).to_contain_text("Pipelines")
        with app.store.mutex, app.store.db as db:
            provider_budget.reserve(db, dict(group="shared", daily=2, maxUsd=""), "probe:lost")
            provider_budget.interrupted(db, "probe:lost")
        loc("#prefs").click()
        loc("[data-tab=apiModels]").click()
        expect(loc("#apiList")).to_contain_text("shared")
        key(page, "[data-act=spCharge]")
        expect(loc("#modal")).to_contain_text("UTC")
        key(page, "[data-act=confirm]")
        expect(loc("#apiList")).not_to_contain_text("shared")
        click(page, "apiAdd")
        loc("#apiProtocol").select_option("messages")
        expect(loc("#apiFeatures")).to_be_hidden()
        expect(loc("#spActions input")).to_have_count(0)
        loc("#apiProtocol").select_option("chat")
        loc("#apiName").fill("Studio sample")
        loc("#apiBase").fill(service.base)
        loc("#apiAuth").select_option("none")
        loc("#apiModel").fill("example-model")
        loc("#apiDetached").check()
        loc("#spActions summary").click()
        loc('input[data-sp="speech.synthesize@1"]').check()
        loc('input[data-sp="video.create@1"]').check()
        loc("#spCancel").check()
        click(page, "apiSave")
        expect(loc("#apiList")).to_contain_text("Studio sample")
        assert not service.calls
        loc('button[data-operation="speech.synthesize@1"]').click()
        expect(loc("#modal")).to_contain_text("Testing speech. One, two.")
        expect(loc("#modal")).to_contain_text("/audio/speech")
        expect(loc("#modal")).to_contain_text("alloy")
        assert not service.calls
        service.response, service.mime = sound(1), "audio/wav"
        key(page, "[data-act=confirm]")
        expect(loc(".stResult audio")).to_have_attribute("data-ready", "true")
        expect(loc(".stResult audio")).to_have_attribute("controls", "")
        assert loc(".stResult audio").evaluate("a=>a.paused && a.src.startsWith('blob:') && !a.autoplay")
        expect(loc("[data-act=stApprove]")).to_contain_text("Approve sample" if en else "Подтвердить результат")
        assert len(service.calls) == 1
        key(page, "[data-act=stApprove]")
        expect(loc("#modal [data-state=done]")).to_be_visible()
        loc("#dismiss").click()
        loc("#studio").click()
        click(page, "stNew")
        loc("#stValue-0").fill("Reading sample")
        key(page, "[data-act=stAppend]")
        loc("#stMode").select_option("api")
        loc("#stOperation").select_option(ops.IMAGE)
        expect(loc("#stOutputType")).to_have_value("image")
        loc("#stOperation").select_option(ops.VISION)
        expect(loc("#stOutputType")).to_have_value("text")
        loc("#stOperation").select_option(ops.WATCH)
        expect(loc("#stConnection")).to_have_count(0)
        loc("#stOperation").select_option(ops.MOVIE)
        expect(loc("#stConnection")).to_have_count(0)
        expect(loc(".stProps")).to_contain_text("Studio sample")
        loc("#stOperation").select_option(ops.TTS)
        loc("#stConnection").select_option(index=1)
        loc("#stInstruction").fill("Read aloud")
        loc("#spVoice").fill("ash")
        expect(loc("#stOutputType")).to_have_value("audio")
        page.set_viewport_size(dict(width=390, height=800))
        fits(page, ["#modal", "#dialogText", ".stBoard", ".stProps"])
        page.screenshot(path=artifacts()/("actions-mobile-" + code + ".png"))
        page.set_viewport_size(dict(width=1440, height=920))
        for action in ("stPreview", "stCheck", "stStart"):
            key(page, f"[data-act={action}]")
        expect(loc(".stResult audio")).to_have_attribute("data-ready", "true")
        assert service.calls[-1][1]["voice"] == "ash"
        assert len(service.calls) == 2
        click(page, "stReplace")
        loc("#stReplacement").set_input_files(dict(name="owner.wav", mimeType="audio/wav", buffer=sound(7)))
        expect(loc(".stUploadInfo b")).to_have_text("owner.wav")
        key(page, "[data-act=stPutVersion]")
        key(page, "[data-act=stCompare]")
        expect(loc(".stCompare audio").last).to_have_attribute("data-ready", "true")
        fits(page, ["#modal", "#dialogText", ".stProps"])
        page.screenshot(path=artifacts()/("audio-compare-" + code + ".png"))
        key(page, "[data-act=stSelectVersion]")
        key(page, "[data-act=stPutSelection]")
        expect(loc(".stResult b").first).to_contain_text("speech.wav")
        with page.expect_download() as downloaded:
            key(page, ".stResult [data-act=stDownload]")
        assert downloaded.value.suggested_filename == "speech.wav"
        page.evaluate("HTMLMediaElement.prototype.canPlayType = () => ''")
        click(page, "stCompare")
        expect(loc(".stCompare [role=status]").first).to_be_visible()
        loc("#dismiss").click()
        if os.environ.get("STOLZ_FFMPEG"):
            movie = clip()

            def peer(method, path, body, headers):
                service.mime = "application/json"
                if path == "/v1/videos":
                    return dict(id="job1", model="example-model", status="queued")
                if path == "/v1/videos/job1":
                    return dict(id="job1", model="example-model", status="completed")
                if path == "/v1/videos/job1/content":
                    service.mime = "video/mp4"
                    return movie
                return {}

            service.response = peer
            loc("#prefs").click()
            loc("[data-tab=apiModels]").click()
            loc('button[data-operation="video.create@1"]').click()
            key(page, "[data-act=confirm]")
            expect(loc("#stActions .spRemote")).to_contain_text("job1")
            key(page, "[data-act=stPause]")
            expect(loc("#modal [data-state=remotePaused]")).to_be_visible()
            key(page, "[data-act=spContinue]")
            expect(loc(".stResult video + [role=status]")).to_be_visible(timeout=15000)
            key(page, "[data-act=stApprove]")
            expect(loc("#modal [data-state=done]")).to_be_visible()
            assert [v[0] for v in service.calls[2:]] == [
                "/v1/videos", "/v1/videos/job1", "/v1/videos/job1/content"]
        print("SP01–02, SP04–06, SP10", code, "video", bool(os.environ.get("STOLZ_FFMPEG")), flush=True)


if __name__ == "__main__":
    run(False)
    run(True)
