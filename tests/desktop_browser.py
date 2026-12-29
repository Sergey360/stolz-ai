"""Drop exactly one synthetic acknowledgement and switch windows."""

import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from desktop import trial
from desktop.session import Session
from workbench import conversation
from workbench.desktop_link import Local, Refused


def native(home):
    session = Session(Local(home))
    item = session.act({"op": "sync"})["current"]
    dest = {"address": item["address"], "revision": item["revision"]}
    return session, dest


def exercise(pw, lost_in):
    with (
        tempfile.TemporaryDirectory(prefix="stolz-receipt-") as tmp,
        trial.laboratory(Path(tmp).resolve()) as (home, key, service),
        pw.chromium.launch(headless=True) as browser,
    ):

        def open_window():
            # A new context has none of the other window's sessionStorage.
            page = browser.new_page(locale="ru-RU")
            page.set_default_timeout(8500)
            page.goto(service.url)
            expect(page.locator("#entry")).to_have_value(trial.DRAFT)
            return page

        def queued():
            store = service.app.store
            return conversation.pending(store, store.get(key))

        if lost_in == "late":
            page = open_window()
            deferred = []
            def hold(route):
                deferred.append(route.request.post_data_json)
                route.abort()
            page.route("**/api/message", hold)
            page.locator("#send").click()
            expect(page.locator("#entry")).to_be_editable()
            assert len(deferred) == 1 and not queued()
            updated = "Оставить это как новую заметку"
            with page.expect_response("**/api/draft") as saved:
                page.locator("#entry").fill(updated)
            assert saved.value.ok
            client, dest = native(home)
            draft = client.act(dict(dest, op="draft"))
            assert draft["body"] == updated and draft["unknown"]
            fresh = browser.new_page(locale="ru-RU")
            fresh.goto(service.url)
            expect(fresh.locator("#entry")).to_have_value(updated)
            expect(fresh.locator("#send")).to_be_disabled()
            Local(home).call("message", **deferred[0])
            fresh.locator("[data-act=receipt]").click()
            expect(fresh.locator("#entry")).to_be_editable()
            expect(fresh.locator("#entry")).to_have_value(updated)
            safe = client.act(dict(dest, op="draft"))
            assert not safe.get("unknown") and safe["body"] == updated
            assert len(queued()) == 1 and queued()[0]["text"] == trial.DRAFT
            print("Late acceptance kept its key across edits, receipt check and new windows")
            return

        older = open_window()
        if lost_in == "native":
            client, dest = native(home)
            call = client.call

            def drop(method, **payload):
                result = call(method, **payload)
                if method == "message":
                    raise ConnectionError
                return result

            client.call = drop
            rev = client.act(dict(dest, op="draft"))["revision"]
            try:
                client.act(dict(dest, op="send", body=trial.DRAFT, draftRevision=rev))
            except ConnectionError:
                pass
            else:
                raise AssertionError("Lost message was unexpectedly acknowledged")
        else:

            def drop(route):
                assert route.fetch().ok
                route.abort()

            page = open_window()
            page.route("**/api/message", drop)
            page.route("**/api/message-status", lambda route: route.abort())
            page.locator("#send").click()
            expect(page.locator("[data-act=receipt]")).to_be_visible()

        assert len(queued()) == 1
        older.locator("#send").click()
        expect(older.locator("[data-act=theirs]")).to_be_visible()
        expect(older.locator("[data-act=mine]")).to_have_count(0)
        older.locator("[data-act=theirs]").click()
        expect(older.locator("[data-act=receipt]")).to_be_visible()

        window, dest = native(home)
        saved = window.act(dict(dest, op="draft"))
        assert saved["unknown"]
        try:
            window.act(
                dict(dest, op="send", body=trial.DRAFT, draftRevision=saved["revision"])
            )
        except Refused:
            pass
        else:
            raise AssertionError("Pending draft was sent again")

        fresh = open_window()
        expect(fresh.locator("#send")).to_be_disabled()
        expect(fresh.locator("#entry")).to_be_disabled()
        fresh.locator("[data-act=receipt]").click()
        expect(fresh.locator("#entry")).to_have_value("")
        expect(fresh.locator("#entry")).to_be_editable()
        assert window.act(dict(dest, op="draft"))["body"] == ""
        assert len(queued()) == 1
        print("Lost in", lost_in, "-> shared draft recovered once")


if __name__ == "__main__":
    with sync_playwright() as pw:
        for mode in ("native", "browser", "late"):
            exercise(pw, mode)
