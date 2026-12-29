"""Responsive sidebar, keyboard focus and the limits of older task history."""

from playwright.sync_api import expect

from .test_runtime import agent
from .webcase import artifacts, session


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
                    goal="История прежнего выпуска",
                )
            )
            previous = app.store.get(key)
            previous.pop("connection", None)
            previous["result"] = (
                "## Результат до отмены\n\nТолько сохранённые наблюдения."
            )
            app.store.save(previous)
            app.control(key, "cancel")
        page.set_viewport_size({"width": 1366, "height": 768})
        loc(".taskLink[data-id='" + key + "']").click()
        expect(loc("#report h2")).to_contain_text("Результат до отмены")
        expect(loc("#flow")).to_contain_text("Полная переписка не сохранилась")
        expect(loc("#currentState")).to_contain_text("Отменена")
        expect(loc("#send")).not_to_be_visible()
        assert not loc("#flow [data-act=accept],#flow [data-act=resume]").count()
        area = loc("#grip").bounding_box()
        y = area["y"] + area["height"] / 2
        page.mouse.move(area["x"] + area["width"] / 2, y)
        with page.expect_response("**/api/settings") as result:
            page.mouse.down()
            page.mouse.move(401, y, steps=7)
            page.mouse.up()
        assert result.value.ok
        expect(loc("#grip")).to_have_attribute("aria-valuenow", "401")
        # A separate 2x rasterized viewport with 683x384 CSS pixels.
        compact = page.context.browser.new_context(
            viewport=dict(width=683, height=384), device_scale_factor=2
        )
        try:
            compact.route(
                "**/*",
                lambda route: (
                    route.continue_()
                    if route.request.url.startswith(srv.origin + "/")
                    else route.abort()
                ),
            )
            tab = compact.new_page()
            tab.goto(srv.url)
            toggle = tab.locator("#paneToggle")
            expect(tab.locator("#report h2")).to_be_visible(timeout=9000)
            toggle.focus()
            toggle.press("Enter")
            expect(tab.locator("#paneHide")).to_be_focused()
            # The compact view limits width to 46 percent without changing the saved preference.
            expect(tab.locator("#grip")).to_have_attribute("aria-valuenow", "314")
            tab.keyboard.press("Escape")
            expect(toggle).to_be_focused()
            assert tab.locator("html").evaluate("e => e.scrollWidth<=e.clientWidth+1")
            tab.screenshot(path=artifacts() / "archive-2x.png")
            tab.set_viewport_size({"width": 1366, "height": 768})
            expect(tab.locator("#grip")).to_have_attribute("aria-valuenow", "401")
        finally:
            compact.close()
        print(
            "Read-only legacy result, drag resize and 2x keyboard focus round trip OK"
        )


if __name__ == "__main__":
    run()
