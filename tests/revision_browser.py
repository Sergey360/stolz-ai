"""Change the OpenSpec scenario of the second stage while reviewing the first."""

from playwright.sync_api import expect

from .test_runtime import agent
from .webcase import artifacts, click, session


def run():
    with session(agent("analysis"), count=2) as (page, app, root, _):
        key = app.submit(
            dict(
                root=str(root),
                mode="analysis",
                route="cli",
                change="add-prices",
                goal="Проверить цену по каждому из двух регионов",
                split="auto",
            )
        )
        loc = page.locator
        loc(".taskLink[data-id='" + key + "']").click()
        loc("#flow .runControls [data-act=stage]").wait_for(timeout=16000)
        before = app.store.get(key)
        source = (
            root
            / "openspec"
            / "changes"
            / "add-prices"
            / "specs"
            / "prices"
            / "spec.md"
        )
        source.write_text(
            source.read_text("utf-8").replace(
                "region 2 displays 2", "region 2 displays two"
            ),
            "utf-8",
        )
        click(page, "plan")
        click(page, "coverage")
        click(page, "bind")
        expect(loc("#work-1")).to_be_checked()
        click(page, "assignScope")
        expect(loc("#dialogText")).to_contain_text("displays two")
        page.screenshot(path=artifacts() / "requirements.png")
        click(page, "confirm")
        expect(loc("#modal")).to_be_hidden()
        click(page, "plan")
        expect(loc("#modal .planRow")).to_have_count(1)
        expect(loc("#modal [data-act=retired]")).to_have_count(1)
        click(page, "approve")
        loc("#flow .runControls [data-act=stage]").wait_for(timeout=16000)
        after = app.store.get(key)
        assert before["session"] and before["session"] == after["session"]
        assert before["scopeChoice"]["version"] != after["scopeChoice"]["version"]
        assert after["state"] == "review" and after["steps"] > before["steps"]
        print(
            "Updated scope explicitly accepted. Unaffected session resumed. Changed stage retained in history."
        )


if __name__ == "__main__":
    run()
