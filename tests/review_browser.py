"""Synthetic reviewer UI test on the real loopback service. No live CLI."""

import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect

from workbench import preferences, resources

from .webcase import add, artifacts, click, session


def run():
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(resources, "DIRECTORY", Path(tmp) / "claims"),
    ):
        command = [
            sys.executable,
            "-IB",
            str(Path(__file__).with_name("review_peer.py").resolve()),
            "normal",
            str(Path(tmp) / "requests.jsonl"),
        ]
        with session(command) as (page, app, folder, _):
            loc = page.locator
            add(page, folder)
            loc("#prefs").click()
            click(page, "toRoles")
            expect(loc("#reviewEnabled")).to_have_value("off")
            loc("#reviewEnabled").select_option("on")
            expect(loc("#reviewRounds")).to_have_value("3")
            click(page, "loadModels")
            loc("#reviewAgentModel").select_option(label="pro")
            loc("#reviewAgentEffort").select_option("high")
            expect(loc("#answerBy")).to_have_value("user")
            page.screenshot(path=artifacts() / "review-settings.png")
            click(page, "saveSettings")
            loc("[data-mode=code]").click()
            expect(loc("[data-act=reviewOptions]")).to_contain_text("pro · high")
            loc("#write").fill("fees.py")
            loc("#entry").fill("Исправить округление цен.")
            click(page, "reviewOptions")
            loc("#reviewRounds").select_option("1")
            click(page, "saveSettings")
            expect(loc("[data-act=reviewOptions]")).to_contain_text("· 1")
            loc("#send").click()
            review = loc("#flow [data-act=reviewManually]")
            expect(review).to_be_visible(timeout=25000)
            expect(loc(".reviewCard")).to_contain_text("Раунд 1")
            expect(loc(".reviewCard b")).to_have_count(0)
            expect(loc(".reviewExcerpt")).to_contain_text("<b>bad</b>")
            task = app.store.all()[0]
            assert preferences.get(app.store)["reviewer"]["rounds"] == 3
            assert task["reviewer"]["rounds"] == 1
            assert not task["proofs"]
            page.screenshot(path=artifacts() / "review-held.png")
            click(page, "reviewInfo")
            expect(loc("#dialogText")).to_contain_text("fees.py:2")
            expect(loc("#dialogText")).to_contain_text("Example 1")
            expect(loc("#dialogText")).to_contain_text("The value should be 2")
            click(page, "dismiss")
            loc("#prefs").click()
            loc("#language").select_option("en")
            click(page, "saveSettings")
            expect(review).to_contain_text("Confirm manual review")
            page.set_viewport_size({"width": 390, "height": 844})
            review.click()
            expect(loc("#dialogText")).to_contain_text("Expected")
            expect(loc("#dialogText")).to_contain_text("Python syntax")
            expect(loc("#dialogText")).not_to_contain_text("синтаксис Python")
            expect(loc("#dialogText b")).to_have_count(0)
            assert loc("body").evaluate("e => e.scrollWidth <= e.clientWidth")
            assert loc("#dialogText").evaluate(
                "e => e.scrollWidth <= e.clientWidth + 1"
            )
            loc("#reviewNote").fill(
                "I inspected this synthetic result for the review flow."
            )
            page.screenshot(path=artifacts() / "review-mobile.png")
            click(page, "confirm")
            expect(loc("#flow [data-act=accept]")).to_be_visible()
            expect(loc(".reviewCard")).to_contain_text("Reviewed by owner")
            record = app.store.get(task["id"])
            assert record["proofs"][0]["review"]["manual"]["by"] == "owner"
            assert record["proofs"][0]["criteria"] == {}
            page.set_viewport_size({"width": 1280, "height": 864})
            click(page, "accept")
            click(page, "confirm")
            expect(loc("#currentState")).to_contain_text("Done")
            key = app.submit(
                dict(
                    root=str(folder),
                    change="add-prices",
                    mode="code",
                    route="cli",
                    goal="Correct a second region",
                    write=["other.py"],
                    split="manual",
                    reviewer=dict(enabled=True, rounds=3),
                )
            )
            loc(".taskLink[data-id='" + key + "']").click()
            expect(loc(".reviewCard")).to_contain_text(
                "Approved by reviewer", timeout=25000
            )
            expect(loc(".reviewCard")).to_contain_text("Round 2")
            expect(loc("#flow [data-act=reviewManually]")).to_have_count(0)
            click(page, "reviewInfo")
            loc("#dialogText summary").click()
            expect(loc("#dialogText")).to_contain_text("Returned to author")
            expect(loc("#dialogText")).to_contain_text("other.py:2")
            page.screenshot(path=artifacts() / "review-history.png")
            print(
                "Reviewer settings, task override, escaped findings, RU/EN, manual receipt and live queue OK"
            )


if __name__ == "__main__":
    run()
