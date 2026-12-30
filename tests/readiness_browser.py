"""PRD01–05. A disposable browser, service, CLI and loopback provider."""

from unittest.mock import patch

from playwright.sync_api import expect

from tests.api_endpoint import endpoint
from tests.test_models import executable
from tests.webcase import artifacts, click, session
from workbench.clients import names


def run():
    with patch("workbench.clients.directories", return_value=[]), endpoint() as provider, session(
        executable("readiness")
    ) as (page, app, folder, srv):
        loc = page.locator
        second = None
        exe = folder.parent / names("qwen")[0]
        exe.write_text("test only")
        exe.chmod(0o700)
        profile = app.api_steps.profiles.save(dict(name="Atlas", base=provider.base, auth="none",
            model="writer", efforts=["high"], effort="high", protocol="chat", standalone=True))
        key = profile["id"]
        for en in (False, True):
            if en:
                loc("#prefs").click()
                loc("#language").select_option("en")
                click(page, "saveSettings")
                expect(loc("#modal")).not_to_be_visible()
            offer = loc("#providerOffer")
            expect(offer).to_contain_text("Choose an agent" if en else "Выбрать исполнителя")
            page.screenshot(path=artifacts() / ("connections-en.png" if en else "connections-ru.png"))
            click(page, "connections")
            expect(loc("#rdList")).to_contain_text("Atlas")
            expect(loc("#rdAuto")).to_be_checked()
            assert not provider.calls
            if en:
                second = page.context.new_page()
                second.goto(srv.url)
                click(second, "connections")
                expect(second.locator("#rdCard-qwen")).to_contain_text("not found")
            qwen = loc("#rdCard-qwen")
            qwen.locator("summary").first.click()
            qwen.locator("input").fill(str(exe))
            qwen.locator("[data-act=rdPin]").click()
            expect(qwen.locator("[data-act=rdReset]")).to_be_visible()
            if second:
                expect(second.locator("#rdCard-qwen")).to_contain_text("selected", timeout=8000)
                second.close()
            loc("#rdAuto").uncheck()
            expect(loc("#rdCard-codex")).to_contain_text("Automatic search" if en else "Автопоиск")
            expect(qwen).to_contain_text("selected" if en else "выбрали")
            click(page, "rdScan")
            expect(loc("#rdCard-codex")).to_contain_text("not found" if en else "не найден")
            qwen.locator("[data-act=rdReset]").click()
            expect(qwen).to_contain_text("not found" if en else "не найден")
            loc("#rdAuto").check()
            expect(loc("#rdCard-codex")).to_contain_text("not found" if en else "не найден")
            click(page, "dismiss")
            expect(loc("#providerOffer")).to_be_visible()
        click(page, "connections")
        giga = loc("#rdCard-gigacode")
        giga.locator("[data-act=rdCheck]").click()
        expect(giga.locator(".rdEvidence")).to_contain_text("Model list received")
        assert not provider.calls
        loc("#dialogText").evaluate("el => el.scrollTop=0")
        page.screenshot(path=artifacts() / "connections-list.png")
        giga.locator(".rdModel summary").click()
        loc("#rdModel-gigacode").select_option("fast")
        loc("#rdEffort-gigacode").select_option("low")
        giga.locator("[data-act=rdPreview]").click()
        expect(loc("#dialogText")).to_contain_text("STOLZ_OK")
        click(page, "rdSend")
        expect(giga).to_contain_text("answered the test request")
        api = loc("#rdCard-" + key)
        api.locator("[data-act=rdCheck]").click()
        expect(api).to_contain_text("Model list received")
        assert len(provider.calls) == 1
        api.locator(".rdModel summary").click()
        loc("#rdRole-" + key).select_option("reviewer")
        api.locator("[data-act=rdPreview]").click()
        expect(loc("#dialogText")).to_contain_text("STOLZ_OK")
        expect(loc("#dialogText")).to_contain_text("Atlas")
        expect(loc("#dialogText")).to_contain_text("quota")
        assert len(provider.calls) == 1
        click(page, "rdSend")
        expect(api).to_contain_text("did not confirm the selected model")
        assert len(provider.calls) == 2
        giga.locator("[data-act=rdUse]").click()
        expect(loc("#connectionId")).to_have_value("gigacode")
        click(page, "dismiss")
        click(page, "hideProviderOffer")
        expect(loc("#providerOffer")).not_to_be_visible()
        page.reload()
        expect(loc("#entry")).to_be_visible()
        expect(loc("#providerOffer")).not_to_be_visible()
        assert len(provider.calls) == 2
        print("PRD01–05 · RU/EN · local launchers, manual path, refresh, CLI/API preview and proof OK")


if __name__ == "__main__":
    run()
