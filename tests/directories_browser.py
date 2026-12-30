"""Small-screen and desktop-link coverage for project folder grants."""

from playwright.sync_api import expect

from tests.test_runtime import agent
from tests.webcase import artifacts, click, session


def run():
    with session(agent("analysis")) as (page, app, folder, service):
        source = folder / "Основной"
        source.mkdir()
        (folder / "Соседний").mkdir()
        page.locator("#addProject").click()
        page.locator("#root").fill(str(source))
        click(page, "saveProject")
        expect(page.locator("#bread")).to_contain_text(source.name)
        page.locator("#entry").fill("Сохранить этот черновик")
        page.locator("#bread").click()
        click(page, "editDirectories")
        page.route("**/api/select", lambda r: r.abort())
        click(page, "browseDirectory")
        expect(page.locator("#dialogError")).to_contain_text("вручную")
        page.locator("#dirPath").fill(str(folder))
        page.locator("#dirMode").select_option("write")
        click(page, "addDirectory")
        page.screenshot(path=artifacts() / "folders-edit.png")
        click(page, "saveDirectories")
        expect(page.locator(".dirOverview")).to_contain_text("Чтение и изменение")
        expect(page.locator(".dirOverview")).to_contain_text("@dir1")
        expect(page.locator("#entry")).to_have_value("Сохранить этот черновик")
        page.locator("#useDirectories").uncheck()
        expect(page.locator(".dirOverview")).not_to_contain_text("@dir1")
        page.locator("#useDirectories").check()
        page.locator('[data-mode="code"]').click()
        expect(page.locator(".dirOverview")).to_contain_text("@dir1/Service/README.md")
        page.locator("#prefs").click()
        page.locator("#language").select_option("en")
        click(page, "saveSettings")
        expect(page.locator(".dirOverview")).to_contain_text("Read and edit")
        other = page.context.new_page()
        other.set_viewport_size({"width": 375, "height": 812})
        uri = service.origin + "/_stolz/projects#" + service.windows.issue_studio()
        other.goto(uri)
        expect(other.locator("#modal")).to_contain_text("Project folders")
        assert other.url == service.origin + "/"
        assert other.evaluate('sessionStorage.getItem("aw-token")') not in (service.token, None)
        click(other, "editDirectories")
        expect(other.locator("#dirMode0")).to_have_value("write")
        assert other.locator("#dialogText").evaluate("e => e.scrollWidth <= e.clientWidth+1")
        other.screenshot(path=artifacts() / "folders-phone.png")
        other.locator("#dirMode0").select_option("read")
        click(other, "saveDirectories")
        expect(other.locator("#modal")).not_to_be_visible()
        other.goto(uri)
        expect(other.locator("body")).to_contain_text("Reopen")
        other.close()
        page.locator('[data-mode="analysis"]').click()
        page.locator("#send").click()
        expect(page.locator("#createError")).to_be_visible()
        assert not app.store.all()
        page.locator("#bread").click()
        click(page, "editDirectories")
        expect(page.locator("#dirMode0")).to_have_value("read")
        click(page, "removeDirectory")
        click(page, "saveDirectories")
        expect(page.locator(".dirOverview")).to_have_count(0)
        assert source.is_dir() and (folder / "Соседний").is_dir()
        print("Folders: manual entry, desktop tab, narrow layout, English, stale form and removal OK")


if __name__ == "__main__":
    run()
