"""Exercise the actual RU/EN connection picker on loopback with a synthetic CLI."""

from playwright.sync_api import expect

from .managed_peer import Peer
from .webcase import add, artifacts, click, session


def run(peer_type=Peer):
    peer = peer_type()
    with peer.installed(), session(None) as (page, app, folder, _):
        loc = page.locator
        add(page, folder)
        assert not peer.calls
        loc("#prefs").click()
        loc("#connectionId").select_option(peer.key)
        assert not loc("#route").count()
        click(page, "saveSettings")
        expect(loc("#modal")).to_contain_text("проверьте подключение")
        assert not peer.calls
        if peer.key == "qwen":
            peer.mode = "version"
            click(page, "loadModels")
            expect(loc("#modal")).to_contain_text("Установите Qwen Code CLI")
            assert not peer.sent
        peer.mode = "login"
        click(page, "loadModels")
        expect(loc("#modal")).to_contain_text("Войдите")
        peer.mode = ""
        click(page, "loadModels")
        expect(loc("#modal")).to_contain_text(peer.version)
        if peer.key == "qwen":
            expect(loc("#modal")).to_contain_text("В каталоге")
        assert not peer.sent
        click(page, "toRoles")
        loc("#primaryModel").select_option("@writer")
        loc("#primaryEffort").select_option("high")
        loc("#reviewEnabled").select_option("on")
        loc("#reviewAgentModel").select_option("@helper")
        page.screenshot(path=artifacts() / (peer.key + "-roles.png"))
        click(page, "saveSettings")
        expect(loc("#currentState")).to_contain_text(peer.label)
        expect(loc("#profile")).to_contain_text("writer")
        loc("#profile").click()
        loc("#connectionId").select_option("gigacode")
        click(page, "toRoles")
        expect(loc("#primaryModel")).to_have_value("")
        assert not loc("#primaryEffort").count()
        click(page, "saveSettings")
        expect(loc("#currentState")).to_contain_text("GigaCode")
        loc("#profile").click()
        click(page, "resetSettings")
        expect(loc("#currentState")).to_contain_text(peer.label)
        loc("#entry").fill("Округление цены")
        loc("#send").click()
        expect(loc("#report")).to_contain_text("Prices reviewed", timeout=15000)
        before = app.store.all()[0]
        assert before["connection"]["id"] == peer.key
        loc("#prefs").click()
        loc("#connectionId").select_option("gigacode")
        loc("#language").select_option("en")
        click(page, "saveSettings")
        expect(loc("#prefs")).to_contain_text("Settings")
        if peer.key == "qwen":
            loc("#prefs").click()
            loc("#connectionId").select_option(peer.key)
            peer.mode = "version"
            click(page, "loadModels")
            expect(loc("#modal")).to_contain_text("Install Qwen Code CLI")
            peer.mode = "network"
            click(page, "loadModels")
            expect(loc("#modal")).to_contain_text("Check the model endpoint in Qwen")
            peer.mode = ""
            click(page, "dismiss")
        page.reload()
        expect(loc("#profile")).to_contain_text(peer.label)
        loc("#profile").click()
        expect(loc("#modal")).to_contain_text(peer.version)
        expect(loc("#modal")).to_contain_text("writer")
        page.set_viewport_size(dict(width=390, height=800))
        assert not loc("#modal").evaluate("el => el.scrollWidth > el.clientWidth + 2")
        page.screenshot(path=artifacts() / (peer.key + "-details-en.png"))
        loc("#dismiss").click()
        peer.actions = [dict(op="finish", text="Second answer")]
        loc("#entry").fill("Continue with the original agent")
        loc("#send").click()
        expect(loc("#report")).to_contain_text("Second answer", timeout=15000)
        assert app.store.get(before["id"])["session"] == before["session"]
        assert all(sid == before["session"] for sid, _ in peer.sent)
        print(peer.label, "RU, EN, defaults, override, recovery, narrow screen OK")


if __name__ == "__main__":
    from .test_qwen import QwenPeer

    run()
    run(QwenPeer)
