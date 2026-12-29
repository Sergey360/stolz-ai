"""Browser acceptance for project navigation, session continuity, review and worktrees."""

from playwright.sync_api import expect

from workbench.features import git
from workbench.parallel import example_repo
from .project import fixture
from .test_runtime import agent
from .webcase import add, artifacts, click, session, until


def run_test():
    with session(agent("analysis")) as (page, app, folder, _):
        loc = page.locator
        add(page, folder)
        loc("#entry").fill("Проверь округление тарифов")
        page.screenshot(path=artifacts() / "new.png")
        loc("#entry").press("Control+Enter")
        expect(loc("#report")).to_contain_text("truncates", timeout=17000)
        first = app.store.all()[0]
        assert first["route"] == "cli"
        page.reload()
        expect(loc("#report")).to_contain_text("truncates")
        assert len(app.store.get(first["id"])["used_sessions"]) == 1
        loc("#entry").fill("Уточни, в чём риск. Не меняй файлы.")
        loc("#send").click()
        expect(loc("#flow .user").last).to_contain_text("в чём риск", timeout=15000)
        expect(loc("#report")).to_contain_text("truncates")
        assert app.store.get(first["id"])["session"] == first["session"]
        click(page, "results")
        loc("#previous details").first.locator("summary").first.click()
        expect(loc("#previous .md").first).to_contain_text("truncates")
        loc("#dismiss").click()
        loc("#demo").click()
        expect(loc("#flow .demoTip")).to_be_visible(timeout=12000)
        loc("#inspect").click()
        loc("[data-tab=diff]").click()
        expect(loc("#modal .diff").first).to_be_visible()
        loc("#dismiss").click()
        loc("#grip").focus()
        with page.expect_response("**/api/settings") as persisted:
            loc("#grip").press("Shift+ArrowLeft")
        assert persisted.value.ok
        expect(loc("#grip")).to_have_attribute("aria-valuenow", "256")
        until(lambda: app.store.setting("workspace", default={}).get("width") == 256)
        page.reload()
        expect(loc("#flow .demoTip")).to_be_visible()
        assert loc("#rail").bounding_box()["width"] <= 258
        loc("#themeButton").click()
        page.set_viewport_size({"width": 390, "height": 844})
        page.screenshot(path=artifacts() / "mobile.png")
        assert loc("#reader").evaluate("e => e.scrollWidth<=e.clientWidth+1")
        loc("#paneToggle").click()
        loc("#fresh").click()
        loc("[data-mode=code]").click()
        loc("#write").wait_for()
        page.set_viewport_size({"width": 1330, "height": 850})
        loc("#themeButton").click()
        key = app.submit(
            dict(
                root=str(folder),
                mode="code",
                route="manual",
                note="",
                change="add-prices",
                goal="Check approval race",
                write=["fees.py"],
            )
        )

        def propose(version):
            app.drive(
                key,
                {
                    "op": "write",
                    "path": "fees.py",
                    "text": f"def price(x): return round(x) # {version}",
                },
            )
            app.drive(key, {"op": "finish", "text": f"candidate {version}"})

        propose(1)
        loc(".taskLink[data-id='" + key + "']").click()
        loc("#flow [data-act=accept]").click()
        app.control(key, "pause")
        app.control(key, "resume")
        propose(2)
        expect(loc("#report")).to_contain_text("candidate 2", timeout=11000)
        click(page, "confirm")
        loc("#dialogError").wait_for()
        assert app.store.get(key)["state"] == "review"
        loc("#dismiss").click()
        loc("#flow [data-act=accept]").click()
        click(page, "confirm")
        expect(loc("#currentState")).to_contain_text("Готово")
        assert app.store.get(key)["state"] == "done"

        app.argv = agent("slow")
        project = folder.parent / "Две фичи"
        example_repo(project)
        fixture(project)
        git(project, "add", "--", "openspec", "fees.py")
        git(
            project,
            "-c",
            "user.name=Stolz AI",
            "-c",
            "user.email=check@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-m",
            "fixture with scope",
        )

        def capacity(n):
            loc("#prefs").click()
            loc("[data-tab=runtime]").click()
            loc("#workers").fill(str(n))
            with page.expect_response("**/api/workers"):
                click(page, "saveWorkers")
            until(lambda: app.limits()[0] == n)
            loc("#dismiss").click()

        capacity(2)
        add(page, project)
        for name in ("alpha", "beta"):
            if name == "beta":
                loc("#fresh").click()
            loc("[data-mode=code]").click()
            loc("#write").fill("price.py")
            click(page, "conditions")
            loc("#useFeature").check()
            expect(loc("#baseInfo")).to_contain_text("dev ·")
            loc("#feature").fill(name)
            click(page, "applyConditions")
            loc("#entry").fill("Изменить цену в " + name)
            loc("#send").click()
            loc(".taskLink.active", has_text="aw/" + name).wait_for(timeout=30000)
        until(lambda: len(app.active) == 2)
        expect(
            loc(".project", has_text="Две фичи").locator(".taskBranch")
        ).to_have_count(2)
        page.screenshot(path=artifacts() / "parallel.png")
        with page.expect_response("**/api/control"):
            loc("#flow [data-act=pause]").click()
        until(lambda: len(app.active) == 1)
        capacity(1)
        assert len(app.active) == 1
        for active in list(app.active):
            app.control(active, "cancel")
        print(
            "Navigation, continuation, archive, tutorial, diff, theme, mobile, stale approval, feature worktrees and capacity OK"
        )


if __name__ == "__main__":
    run_test()
