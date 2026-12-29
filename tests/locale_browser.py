"""Exercise remembered language, unknown acknowledgements and damaged local assets."""

from playwright.sync_api import expect

from workbench import preferences
from .test_runtime import agent
from .webcase import add, artifacts, click, session


def run():
    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        add(page, folder)
        original = "Название проекта · billing — пример с несколькими словами"
        with page.expect_response("**/api/draft") as saved:
            loc("#entry").fill(original)
        assert saved.value.ok
        loc("#entry").evaluate("e => e.setSelectionRange(3,14)")
        second = page.context.new_page()
        second.goto(srv.url)
        expect(second.locator("#shell")).to_be_visible()
        second.locator("#prefs").click()
        second.locator("#language").select_option("en")
        attempts = []

        def disconnect(route):
            attempts.append(route.request.url)
            assert route.fetch().ok
            route.abort()

        second.route("**/api/settings", disconnect)
        click(second, "saveSettings")
        expect(second.locator("#prefs")).to_contain_text("Settings")
        assert len(attempts) == 1
        expect(loc("#prefs")).to_contain_text("Settings", timeout=9000)
        expect(loc("#entry")).to_have_value(original)
        assert loc("#entry").evaluate("e=>[e.selectionStart,e.selectionEnd]") == [3, 14]
        assert page.evaluate("document.documentElement.lang") == "en"
        assert preferences.get(app.store)["language"] == "en"
        second.close()
        page.screenshot(path=artifacts() / "english.png")

        def plurals():
            return page.evaluate("""async () => {
                const {count} = await import('/locale.js');
                return [0,1,2,5,11,21,22].map(n=>count(n,"stages"));
            }""")

        assert plurals() == [
            "0 subtasks",
            "1 subtask",
            "2 subtasks",
            "5 subtasks",
            "11 subtasks",
            "21 subtasks",
            "22 subtasks",
        ]
        page.route(
            "**/locale-en.json",
            lambda r: r.fulfill(status=200, content_type="application/json", body="{"),
        )
        page.reload()
        expect(loc("#shell")).to_be_visible()
        expect(loc("#prefs")).to_contain_text("Настройки")
        assert preferences.get(app.store)["language"] == "en"
        assert plurals() == [
            "0 подзадач",
            "1 подзадача",
            "2 подзадачи",
            "5 подзадач",
            "11 подзадач",
            "21 подзадача",
            "22 подзадачи",
        ]
        page.unroute("**/locale-en.json")

        def omit_english(route):
            res = route.fetch()
            data = res.json()
            data.pop("shutdownHelp")
            data.pop("example")
            route.fulfill(json=data)

        def omit_russian(route):
            import re

            res = route.fetch()
            damaged, removed = re.subn(
                r'(?m)^ *"?shutdownHelp"?:\s*"(?:\\.|[^"\\])*",\s*', "", res.text()
            )
            assert removed == 1
            route.fulfill(response=res, body=damaged)

        page.route("**/locale-en.json", omit_english)
        page.route("**/locale.js", omit_russian)
        page.reload()
        expect(loc("#prefs")).to_contain_text("Settings")
        expect(loc("#demo")).to_contain_text("Учебный пример")
        loc("#prefs").click()
        loc("[data-tab=runtime]").click()
        click(page, "stop")
        expect(loc("#modalName")).to_contain_text("unavailable")
        assert loc("[data-act=confirm]").count() == 0
        assert not app.closing
        print(
            "Two windows, selection, ambiguous settings response, RU/EN plurals, damaged English and safety fallback OK"
        )


if __name__ == "__main__":
    run()
