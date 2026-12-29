"""Explicit roles, no-effort fallback and bounded delegated decision materials."""

from playwright.sync_api import expect
from .test_models import executable
from .webcase import add, artifacts, click, session


def run():
    with session(executable("browser")) as (page, app, folder, _):
        notes = folder.parent / "work"
        notes.mkdir()
        (folder / "DECISION_POLICY.md").write_text(
            "Use approved colors.", encoding="utf-8"
        )
        (notes / "palette.md").write_text("Blue", encoding="utf-8")
        loc = page.locator
        add(page, folder)
        loc("#entry").fill("Выбрать цвет интерфейса по согласованной палитре.")
        loc("#profile").click()
        loc("#route").select_option("auto")
        click(page, "toRoles")
        loc("#answerBy").select_option("agent")
        click(page, "loadModels")
        loc("#primaryModel").select_option(label="fast")
        loc("#primaryEffort").select_option("low")
        loc("#delegateModel").select_option(label="pro")
        loc("#delegateEffort").select_option("high")
        page.screenshot(path=artifacts() / "roles.png")
        click(page, "saveSettings")
        click(page, "conditions")
        loc("#libraries").fill(str(notes))
        expect(loc("#dialogText")).to_contain_text("проектный")
        page.screenshot(path=artifacts() / "decisions-new.png")
        click(page, "applyConditions")
        loc("#trust").check()
        loc("#send").click()
        loc("#flow [data-act=accept]").wait_for(timeout=20000)
        page.reload()
        loc("#inspect").click()
        loc("[data-tab=memory]").click()
        expect(loc("#dialogText")).to_contain_text("Наблюдений")
        loc("[data-tab=decisions]").click()
        for value in ("palette.md", "согласован синий", "В ответе"):
            expect(loc("#dialogText")).to_contain_text(value)
        page.screenshot(path=artifacts() / "decisions-audit.png")
        loc("[data-tab=sessionInfo]").click()
        for value in ("fast · low", "pro · high", "work", "проектный"):
            expect(loc("#dialogText")).to_contain_text(value)
        loc("#dismiss").click()
        loc("#themeButton").click()
        page.set_viewport_size({"width": 390, "height": 844})
        loc("#inspect").click()
        loc("[data-tab=decisions]").click()
        assert loc("#dialogText").evaluate("e => e.scrollWidth<=e.clientWidth+1")
        page.screenshot(path=artifacts() / "decisions-narrow.png")
        loc("#dismiss").click()
        page.set_viewport_size({"width": 1440, "height": 900})
        loc("#fresh").click()
        loc("#profile").click()
        expect(loc("#route")).to_have_value("cli")
        click(page, "toRoles")
        expect(loc("#answerBy")).to_have_value("user")
        click(page, "loadModels")
        loc("#primaryModel").select_option(label="fast")
        loc("#primaryEffort").select_option("low")
        app.argv = executable("no-effort")
        click(page, "loadModels")
        expect(loc("#dialogText")).to_contain_text("Список изменился")
        assert loc("#primaryEffort").input_value() == "low"
        click(page, "saveSettings")
        expect(loc("#dialogError")).to_contain_text("Прежняя настройка недоступна")
        assert len(app.store.all()) == 1
        loc("#primaryEffort").select_option("")
        loc("#primaryModel").select_option(label="pro")
        expect(loc("#primaryEffort")).to_have_count(0)
        click(page, "saveSettings")
        click(page, "conditions")
        expect(loc("#libraries")).to_have_count(0)
        print(
            "Model selection, unavailable effort, provenance, research folders and mobile audit OK"
        )


if __name__ == "__main__":
    run()
