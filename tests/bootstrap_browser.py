"""NEW01, NEW05–08. Exercise both entry points without an external provider."""

import json
from unittest.mock import patch

from playwright.sync_api import expect

from tests.test_bootstrap_archive import compressed
from tests.test_bootstrap_git import Response
from tests.test_models import executable
from tests.webcase import artifacts, click, session


def run():
    with patch("workbench.clients.directories", return_value=[]), session(
        executable("readiness")
    ) as (page, app, folder, srv):
        loc = page.locator
        parent = folder.parent / "Мои проекты"
        loc("#entry").fill("Создай проект по ссылке https://gitlab.com/group/device")
        loc("#send").click()
        expect(loc("#bpName")).to_have_value("device")
        expect(loc("#bpSource")).to_have_value("https://gitlab.com/group/device")
        loc("#bpParent").fill(str(parent))
        click(page, "bpPlan")
        expect(loc("[data-act=bpRun]")).to_have_count(0)
        click(page, "bpDiscard")
        expect(loc("#root")).to_be_visible()
        click(page, "dismiss")
        assert not parent.exists()

        archive = "https://download.invalid/brief.zip?signature=temporary"
        loc("#entry").fill("Сделай новый проект из " + archive)
        loc("#send").click()
        expect(loc("#bpName")).to_have_value("brief")
        loc("#bpParent").fill(str(parent))
        click(page, "bpPlan")
        expect(loc("[data-act=bpRun]")).to_be_visible()
        expect(loc("#modal")).not_to_contain_text("temporary")
        page.screenshot(path=artifacts() / "bootstrap-review.png")
        payload = compressed([("src/notes.md", b"review")]).getvalue()
        with patch("workbench.bootstrap_net.exchange", return_value=Response(payload)) as get:
            click(page, "bpRun")
            expect(loc("#bpTrust")).not_to_be_checked()
            expect(loc("[data-act=bpPlace]")).to_be_disabled()
            other = page.context.new_page()
            other.goto(srv.url)
            other.locator("#addProject").click()
            click(other, "bpResume")
            expect(other.locator("#bpTrust")).not_to_be_checked()
            other.locator("#bpTrust").check()
            click(other, "bpPlace")
            expect(other.locator("#bread")).to_contain_text("brief")
            assert (parent / "brief/src/notes.md").read_text() == "review"
            assert get.call_count == 1
            other.close()
        assert "temporary" not in json.dumps(app.bootstrap.records())
        loc("#bpTrust").check()
        click(page, "bpPlace")
        expect(loc("#modal")).not_to_be_visible()
        expect(loc("#bread")).to_contain_text("brief")
        expect(loc("#entry")).to_have_value("")

        for en in (False, True):
            if en:
                loc("#prefs").click()
                loc("#language").select_option("en")
                click(page, "saveSettings")
                expect(loc("#modal")).not_to_be_visible()
                page.set_viewport_size({"width": 870, "height": 695})
                loc("#paneToggle").click()
            loc("#addProject").click()
            click(page, "bpStart")
            expect(loc("#modalName")).to_have_text("Create project" if en else "Создать проект")
            name = "New docs" if en else "Конспекты"
            loc("#bpName").fill(name)
            loc("#bpParent").fill(str(parent))
            page.screenshot(path=artifacts() / ("bootstrap-en.png" if en else "bootstrap-ru.png"))
            expect(loc("#bpSpec")).not_to_be_checked()
            expect(loc("#bpGit")).to_have_value("none")
            click(page, "bpPlan")
            assert not (parent / name).exists()
            click(page, "bpRun")
            expect(loc("#modal")).not_to_be_visible()
            expect(loc("#bread")).to_contain_text(name)
            assert not list((parent / name).iterdir())
        if not loc("#addProject").is_visible():
            loc("#paneToggle").click()
        loc("#addProject").click()
        click(page, "bpStart")
        loc("#bpName").fill("Site")
        loc("#bpParent").fill(str(parent))
        loc("#bpGitOptions summary").click()
        loc("#bpSpec").check()
        click(page, "bpPlan")
        click(page, "bpRun")
        click(page, "bpSpecCheck")
        expect(loc("[data-act=bpSpecInstall]")).to_be_visible()
        page.screenshot(path=artifacts() / "bootstrap-spec.png")
        click(page, "bpOpen")
        expect(loc("#bread")).to_contain_text("Site")
        assert not list((parent / "Site").iterdir())
        print("PASS wizard RU/EN, two windows, source, trust, OpenSpec, missing tools")


if __name__ == "__main__":
    run()
