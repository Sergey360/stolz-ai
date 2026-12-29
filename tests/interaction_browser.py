"""Responsive chat with multi-question and delegated answers, in both languages."""

from playwright.sync_api import expect
from .test_interaction import peer
from .webcase import add, artifacts, click, session


def run():
    with session(peer("ask")) as (page, app, project, _):
        loc = page.locator
        assert page.title() == "Stolz AI"
        assert loc(".brand").inner_text().strip() == "Stolz AI"
        page.screenshot(path=artifacts() / "start.png")
        add(page, project)
        for by in ("user", "agent"):
            if by == "agent":
                loc("#fresh").click()
            loc("#profile").click()
            loc("#route").select_option("auto")
            click(page, "toRoles")
            loc("#answerBy").select_option(by)
            click(page, "saveSettings")
            loc("#trust").check()
            loc("#entry").fill("Тест формы " + by)
            loc("#send").click()
            if by == "user":
                expect(loc("#asked")).to_contain_text("цвет", timeout=20000)
                assert loc("#formTop input:checked").count() == 0
                loc("#formTop").get_by_text("Синий", exact=True).click()
                loc("#send").click()
                loc("#formTop").get_by_text("Windows", exact=True).click()
                loc("#formTop").get_by_text("Mac", exact=True).click()
                loc("#send").click()
                loc("#entry").fill("Свой вариант")
                loc("#prefs").click()
                loc("#language").select_option("en")
                click(page, "saveSettings")
                expect(loc("#prefs")).to_contain_text("Settings")
                expect(loc("#entry")).to_have_value("Свой вариант")
                page.screenshot(path=artifacts() / "question.png")
                page.reload()
                expect(loc("#asked")).to_contain_text("цвет")
                expect(loc("#pick-1")).to_be_checked()
                loc("#send").click()
            loc("#flow [data-act=accept]").wait_for(timeout=20000)
            expect(loc("#report")).to_contain_text("Решение принято")
            loc("#inspect").click()
            loc("[data-tab=decisions]").click()
            expect(loc("#dialogText")).to_contain_text("Свой вариант")
            if by == "agent":
                expect(loc("#dialogText")).to_contain_text("Answered by the subagent")
            loc("#dismiss").click()
        print(
            "Manual choices, translated controls, reloaded question drafts and delegated answers OK"
        )


if __name__ == "__main__":
    run()
