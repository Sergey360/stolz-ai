"""Real Chromium windows in one disposable profile. No remote service or login."""

from playwright.sync_api import expect

from .test_runtime import agent
from .webcase import click, session


def task(app, root, goal):
    return app.submit(
        {
            "root": str(root),
            "mode": "analysis",
            "route": "manual",
            "change": "add-prices",
            "goal": goal,
        }
    )


def link(page, key):
    return page.locator('.taskLink[data-id="' + key + '"]').first


def independent():
    with session(agent("analysis")) as (page, app, folder, srv):
        first = task(app, folder, "Первое обсуждение")
        second = task(app, folder, "Второе обсуждение")
        other = page.context.new_page()
        other.goto(srv.url)
        link(page, first).click()
        entry = page.locator("#entry")
        expect(entry).to_be_enabled()
        with page.expect_response("**/api/draft") as saved:
            entry.fill("Черновик первого окна")
        assert saved.value.ok
        link(other, second).click()
        expect(other.locator("#pageTitle")).to_have_text("Второе обсуждение")
        marker = page.locator("#windowNumber").inner_text()
        assert marker != other.locator("#windowNumber").inner_text()
        assert page.title() == marker + " · Stolz AI"
        other.locator("#query").fill("Второе")
        expect(other.locator(".taskLink")).to_have_count(1)
        expect(page.locator("#query")).to_have_value("")
        expect(page.locator(".taskLink")).to_have_count(2)
        other.locator("#query").clear()
        click(other, "fold")
        expect(other.locator(".taskLink")).to_have_count(0)
        expect(page.locator(".taskLink")).to_have_count(2)
        expect(entry).to_have_value("Черновик первого окна")
        page.reload()
        expect(page.locator("#pageTitle")).to_have_text("Первое обсуждение")
        expect(page.locator("#windowNumber")).to_have_text(marker)
        expect(entry).to_have_value("Черновик первого окна")
        app.drive(second, {"op": "ask", "text": "Какой период проверить?"})
        expect(page.locator("#num")).to_have_text("1")
        assert not app.store.cards([second])[0]["seen"]
        expect(page.locator("#pageTitle")).to_have_text("Первое обсуждение")
        expect(entry).to_have_value("Черновик первого окна")
        other.close()
        print(
            "Independent selection, labels, drafts, filters, folds, reload and background receipt OK"
        )


def parallel_answers():
    import json

    from desktop.session import Session
    from workbench.desktop_link import Refused
    from workbench.runner import Block
    from workbench.server import api

    with session(agent("analysis")) as (page, app, folder, srv):
        first = task(app, folder, "Выбор даты")
        app.drive(first, {"op": "ask", "text": "Какой день?"})
        link(page, first).click()
        expect(page.locator("#asked")).to_contain_text("Какой день?")
        lost = []

        def accept_and_drop(route):
            response = route.fetch()
            assert response.ok
            lost.append(route.request.post_data_json["answerToken"])
            route.abort()

        page.route("**/api/control", accept_and_drop)
        page.locator("#entry").fill("Вчера")
        with page.expect_response("**/api/answer-status") as receipt:
            page.locator("#send").click()
        assert receipt.value.json()["accepted"] and len(lost) == 1
        expect(page.locator("#asked")).to_have_count(0)
        expect(page.locator("#entry")).to_have_value("")
        assert len(app.store.get(first)["decisions"]) == 1

        app.control(first, "cancel")
        key = task(app, folder, "Сравнение")
        app.drive(key, {"op": "ask", "text": "Как сравнить?"})
        link(page, key).click()
        expect(page.locator("#asked")).to_contain_text("Как сравнить?")
        with page.expect_response("**/api/draft") as saved:
            page.locator("#entry").fill("Мой вариант")
        assert saved.value.ok

        class Peer:
            def call(self, operation, **payload):
                try:
                    value = api(srv, operation, payload)
                except Block as exc:
                    raise Refused("stale") from exc
                if operation == "control":
                    lost.append(payload["answerToken"])
                    raise ConnectionError
                return value

        client = Session(Peer())
        client.act({"op": "sync"})
        active = client.task
        assert active["id"] == key
        dest = {"address": active["address"], "revision": active["revision"]}
        draft = client.act(dict(dest, op="draft"))
        assert "Мой вариант" in draft["body"]
        sent = client.act(
            dict(
                dest,
                op="send",
                draftRevision=draft["revision"],
                body=json.dumps([{"text": "Решение второго окна"}]),
            )
        )
        assert sent["accepted"] and len(lost) == 2
        expect(page.locator("#orphanedText")).to_have_value(
            "1. Мой вариант", timeout=9000
        )
        click(page, "closeDetached")
        expect(page.locator("#asked")).to_have_count(0)
        expect(page.locator("#entry")).to_have_value("")
        final = app.store.get(key)
        assert (
            len(final["decisions"]) == 1
            and "Решение второго окна" in final["decisions"][0]
        )
        print(
            "Lost replies in web/native, identical receipt, second input kept out of chat OK"
        )


def launch(page, element, keyboard=False):
    with page.context.expect_page(timeout=8000) as pending:
        if keyboard:
            element.focus()
            element.press("Enter")
        else:
            element.click()
    other = pending.value
    expect(other.locator("#shell")).to_be_visible(timeout=9000)
    expect(page.locator('[data-act="openWindow"][aria-busy]')).to_have_count(0)
    return other


def web_windows():
    with session(agent("analysis")) as (page, app, folder, srv):
        opened = []
        page.context.on(
            "request",
            lambda r: (
                opened.append(r.method)
                if r.url == srv.origin + "/_stolz/open"
                else None
            ),
        )
        page.context.add_init_script("""
        if (location.pathname === '/_stolz/open') {
          sessionStorage.setItem('test:initial', String(!opener && !sessionStorage.getItem('aw-token')));
        }""")
        key = task(app, folder, "Выбор региона")
        second = task(app, folder, "Выбор квартала")
        link(page, key).click()
        with page.expect_response("**/api/draft") as saved:
            page.locator("#entry").fill("Оставить в первом окне")
        assert saved.value.ok
        picker = launch(page, page.locator("#newWindow"), keyboard=True)
        expect(picker.locator("#windowFind")).to_be_focused()
        assert picker.evaluate(
            "sessionStorage.getItem('test:initial') === 'true' && !opener"
        )
        assert picker.evaluate(
            "token => !!sessionStorage.getItem('aw-token') && sessionStorage.getItem('aw-token') !== token",
            srv.token,
        )
        assert picker.url == srv.origin + "/"
        picker.locator("#windowFind").fill("invisible")
        expect(picker.locator(".pickItem:visible")).to_have_count(0)
        picker.locator("#windowFind").clear()
        click(picker, "openGroup")
        expect(picker.locator("#modal .taskLink")).to_have_count(2)
        click(picker, "startInWindow")
        expect(picker.locator("#pageTitle")).to_have_text("Новая задача")
        picker.reload()
        expect(picker.locator("#pageTitle")).to_have_text("Новая задача")
        expect(picker.locator("#modal")).not_to_be_visible()
        expect(picker.locator("#entry")).to_be_editable()
        picker.close()

        group = launch(page, page.locator('.projHead [data-act="openWindow"]').first)
        expect(group.locator("#modal .taskLink")).to_have_count(2)
        group.locator('#modal .taskLink[data-id="' + second + '"]').click()
        expect(group.locator("#pageTitle")).to_have_text("Выбор квартала")
        group.reload()
        expect(group.locator("#pageTitle")).to_have_text("Выбор квартала")
        expect(page.locator("#pageTitle")).to_have_text("Выбор региона")
        expect(page.locator("#entry")).to_have_value("Оставить в первом окне")

        detail = launch(
            page,
            page.locator('.taskLine [data-act="openWindow"][data-id="' + second + '"]'),
            keyboard=True,
        )
        expect(detail.locator("#pageTitle")).to_have_text("Выбор квартала")
        label = detail.title()
        detail.reload()
        expect(detail.locator("#pageTitle")).to_have_text("Выбор квартала")
        assert detail.title() == label and label != group.title() and len(opened) == 3
        assert opened == ["POST"] * 3 and detail.url == srv.origin + "/"
        expect(page.locator("#entry")).to_have_value("Оставить в первом окне")
        assert len(app.store.all()) == 2
        for w in (group, detail):
            w.close()
        page.locator("#prefs").click()
        page.locator("#language").select_option("en")
        click(page, "saveSettings")
        expect(page.locator("#newWindow")).to_have_accessible_name("New window")
        expect(page.locator("#openWindow")).to_have_accessible_name(
            "Open in new window"
        )
        en = launch(page, page.locator("#openWindow"))
        expect(en.locator("#pageTitle")).to_have_text("Выбор региона")
        expect(en.locator("#newWindow")).to_have_accessible_name("New window")
        for width, height in ((1440, 900), (735, 720), (390, 844)):
            en.set_viewport_size({"width": width, "height": height})
            assert en.locator("#top").evaluate("e => e.scrollWidth <= e.clientWidth+1")
        en.close()
        print(
            "Web: independent picker, project, task, keyboard, POST to GET, English and narrow layouts OK"
        )


def popup_blocked():
    with session(agent("analysis")) as (page, app, folder, srv):
        key = task(app, folder, "Запуск при блокировке")
        link(page, key).click()
        expect(page.locator("#entry")).to_be_editable()
        page.locator("#entry").fill("Оставить в исходном окне")
        # A browser can silently drop a noopener request without a usable handle.
        page.locator("#newWindow").focus()
        frame = page.frame_locator('iframe[src="/_stolz/launcher"]')
        frame.locator("form").evaluate("form => { form.requestSubmit = () => {}; }")
        page.locator("#newWindow").press("Enter")
        expect(page.locator("#windowFallback")).to_be_visible(timeout=8500)
        assert not srv.windows.attempts and len(page.context.pages) == 1
        expect(page.locator("#entry")).to_have_value("Оставить в исходном окне")
        click(page, "openHere")
        expect(page.locator("#windowFind")).to_be_visible()
        expect(page.locator("#windowFallback")).to_have_count(0)
        assert len(app.store.all()) == 1
        print(
            "Browser blocked: ticket revoked, explicit in-place navigation, no second attempt OK"
        )


def stage_window():
    from .webcase import add

    with session(agent("analysis"), count=2) as (page, app, folder, _):
        add(page, folder)
        page.locator("#entry").fill(
            "Сравни цены по двум регионам. Проверь каждое условие отдельно."
        )
        page.locator("#send").click()
        page.locator("#flow .runControls [data-act=plan]").wait_for(timeout=15000)
        click(page, "plan")
        expect(page.locator("#modal .planRow")).to_have_count(2)
        row = page.locator("#modal .planRow").nth(1)
        title = row.locator("strong").inner_text()
        child = launch(page, row.locator('[data-act="openWindow"]'), keyboard=True)
        expect(child.locator("#modalName")).to_have_text(title)
        child.reload()
        expect(child.locator("#modalName")).to_have_text(title)
        expect(page.locator("#modal .planRow")).to_have_count(2)
        assert len(app.store.all()) == 1
        child.close()
        print("Explicit stage retained across reload; parent still in plan OK")


def abandon_exchange():
    with session(agent("analysis")) as (page, app, folder, srv):
        task(app, folder, "Сверка")
        blocked = []
        page.context.route("**/api/view-confirm", lambda route: blocked.append(route))
        with page.context.expect_page(timeout=8000) as pending:
            page.locator("#newWindow").click()
        child = pending.value
        for _ in range(80):
            if blocked:
                break
            child.wait_for_timeout(30)
        assert len(blocked) == 1
        assert [r["status"] for r in srv.windows.attempts.values()] == ["pending"]
        page.close(run_before_unload=True)
        for _ in range(80):
            if not srv.windows.attempts:
                break
            child.wait_for_timeout(30)
        assert not srv.windows.attempts
        blocked[0].continue_()
        expect(child.locator("body")).to_contain_text("Окно не подключено")
        assert not child.evaluate("sessionStorage.getItem('aw-token')")
        assert not srv.windows.sessions
        print(
            "Closing the parent revokes the outstanding exchange before confirmation OK"
        )


def lost_status():
    with session(agent("analysis")) as (page, _, _, srv):
        page.locator("#newWindow").focus()
        frame = page.frame_locator('iframe[src="/_stolz/launcher"]')
        frame.locator("form").evaluate("form => { form.requestSubmit = () => {}; }")
        page.route("**/api/view-status", lambda route: route.abort())
        page.route("**/api/view-cancel", lambda route: route.abort())
        page.locator("#newWindow").press("Enter")
        expect(page.locator("#windowFallback")).to_be_visible(timeout=5000)
        again = page.locator('[data-act="retryWindow"]')
        expect(again).to_be_disabled()
        expect(again).to_be_enabled(timeout=19000)
        assert len(page.context.pages) == 1 and not srv.windows.sessions
        page.unroute("**/api/view-status")
        page.unroute("**/api/view-cancel")
        frame.locator("form").evaluate("form => { delete form.requestSubmit; }")
        child = launch(page, again)
        expect(child.locator("#windowFind")).to_be_visible()
        child.close()
        print(
            "Lost status: no implicit replay, explicit retry only after ticket lifetime OK"
        )


def tab_identity():
    with session(agent("analysis")) as (page, _, _, _):
        pages = [page]
        for _ in range(6):
            pages.append(launch(page, page.locator("#newWindow")))
        ids = set()
        colors = []
        for child in pages:
            n = int(child.locator("#windowNumber").inner_text())
            ids.add(n)
            expect(child.get_by_role("img", name=f"Окно {n}", exact=True)).to_be_visible()
            color = child.locator("#windowNumber").evaluate(
                "e => getComputedStyle(e).backgroundColor"
            )
            colors.append(color)
            href = child.locator('link[rel="icon"]').get_attribute("href")
            assert (
                href == f"/window-{(n - 1) % 6}.svg"
                and child.title() == f"{n} · Stolz AI"
            )
            assert child.evaluate("""async () => {
                const mark = new Image();
                mark.src = document.querySelector('link[rel="icon"]').href;
                await mark.decode();
                const cv = document.createElement('canvas');
                cv.width = cv.height = 64;
                const c = cv.getContext('2d');
                c.drawImage(mark, 0, 0, 64, 64);
                const [r,g,b] = c.getImageData(32, 4, 1, 1).data;
                return getComputedStyle(document.getElementById('windowNumber')).backgroundColor
                    === 'rgb(' + [r,g,b].join(', ') + ')';
            }""")
        assert len(ids) == 7 and len(set(colors)) == 6 and colors[0] == colors[-1]
        for child in pages[1:]:
            child.close()
        print(
            "Seven distinct titles, six matching badge and tab icon colors, repeat without ambiguity OK"
        )


if __name__ == "__main__":
    independent()
    parallel_answers()
    web_windows()
    popup_blocked()
    stage_window()
    abandon_exchange()
    lost_status()
    tab_identity()
