"""An old question must be actionable across pages and tabs before and after reading."""

from playwright.sync_api import expect

from .test_runtime import agent
from .webcase import artifacts, click, session


def run():
    with session(agent("analysis")) as (page, app, root, srv):
        loc = page.locator
        with app.store.mutex:
            key = app.submit(
                dict(
                    root=str(root),
                    mode="analysis",
                    route="manual",
                    change="add-prices",
                    goal="Сверить правило округления",
                )
            )
            app.drive(key, dict(op="ask", text="До какого знака округлять?"))
            for n in range(125):
                app.submit(
                    dict(
                        root=str(root),
                        mode="analysis",
                        route="manual",
                        change="add-prices",
                        goal=f"Подготовить отчёт по региону {n + 1}",
                    )
                )
        page.reload()
        expect(loc("#num")).to_have_text("1")
        expect(loc(".taskLink")).to_have_count(120)
        old = ".taskLink[data-id='" + key + "']"
        expect(loc(old)).to_have_count(0)
        page.keyboard.press("Control+k")
        expect(loc("#query")).to_be_focused()
        loc("#query").fill("СВЕРИТЬ ПРАВИЛО")
        expect(loc(old)).to_be_visible()
        loc("#query").press("Escape")
        expect(loc(old)).to_have_count(0)
        loc("#filter").click()
        expect(loc(old)).to_be_visible()
        expect(loc(".taskLink")).to_have_count(1)
        loc("#filter").click()
        loc("#inbox").click()
        expect(loc("#dialogText")).to_contain_text("Сверить правило")
        click(page, "seen")
        expect(loc("#dialogText")).to_contain_text("Прочитано")
        expect(loc("#inbox .num")).to_have_text("0")
        expect(loc("#num")).to_have_text("1")
        other = page.context.new_page()
        other.goto(srv.url)
        other.locator("#inbox").click()
        expect(other.locator("#dialogText")).to_contain_text("Прочитано")
        click(other, "open")
        expect(other.locator("#asked")).to_contain_text("До какого знака")
        other.locator("#entry").fill("До ближайшего целого")
        other.locator("#send").click()
        expect(other.locator("#asked")).to_have_count(0)
        expect(loc("#dialogText")).to_contain_text("Нет новых событий", timeout=9000)
        expect(loc("#num")).to_have_text("0")
        assert app.store.get(key)["state"] == "manual"
        app.drive(key, dict(op="ask", text="Нужно ли объяснить выбор?"))
        expect(loc("#dialogText")).to_contain_text("Сверить правило", timeout=9000)
        expect(loc("#inbox .num")).to_have_text("1")
        page.screenshot(path=artifacts() / "inbox.png")
        click(page, "open")
        expect(loc("#asked")).to_contain_text("объяснить выбор")
        other.close()
        print(
            "Unresolved question across two tabs and 126 tasks, read state, renewed question and current target OK"
        )


if __name__ == "__main__":
    run()
