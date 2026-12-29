"""Browser-level checks for local Markdown, large history, drafts, conflict and project scopes."""

from playwright.sync_api import expect
from unittest.mock import patch

from .test_runtime import agent
from .webcase import add, artifacts, click, session

REPORT = """## Расчёт суммы заказа

Округление происходит **до расчёта скидки**. Это даёт расхождение на границе диапазона.

- Проверена функция `price` в исходном проекте
- Для сравнения использован пример из OpenSpec

| Сумма | Сейчас | Ожидается |
| --- | ---: | ---: |
| 1,60 ₽ | 1 ₽ | 2 ₽ |
| 2,10 ₽ | 2 ₽ | 2 ₽ |

### Вариант исправления

```python
def price(x):
    return round(x)
```

> Перед изменением нужно согласовать округление ровно половины.

[Описание правила](https://example.invalid/rule)"""
EDGE = """
<img src="https://example.invalid/no.png">
<script>throw Error('must never render')</script>
![вариант](https://example.invalid/image)
[bad](javascript:bad) [disk](file:///a) [relative](../outside) [data](data:text/html,hi)
[a](https://{userinfo}@example.invalid) [bad](ftp://example.invalid/file)
""".format(userinfo="a:b")


def reading():
    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        key = app.submit(
            dict(
                root=str(folder),
                mode="analysis",
                route="manual",
                change="add-prices",
                goal="Почему дробные суммы округляются вниз? Проверь, как это связано со скидкой.",
            )
        )
        app.drive(key, {"op": "read", "path": "fees.py"})
        app.drive(key, {"op": "finish", "text": REPORT})
        card = loc(".taskLink[data-id='" + key + "']")
        card.click()
        expect(loc("#report h2")).to_contain_text("Расчёт")
        assert loc("#report ul li").count() == 2
        assert loc("#report tbody tr").count() == 2
        assert loc("#report blockquote").count() == 1
        expect(loc("#report code").last).to_contain_text("round")
        page.screenshot(path=artifacts() / "workspace.png")
        page.context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin=srv.origin
        )
        click(page, "copyCode")
        page.wait_for_function(
            "async ()=>(await navigator.clipboard.readText()).includes('return round(x)')"
        )
        click(page, "source")
        expect(loc("#raw")).to_contain_text("## Расчёт")
        click(page, "source")
        page.set_viewport_size({"width": 1366, "height": 768})
        loc("#themeButton").click()
        page.screenshot(path=artifacts() / "reading-night.png")
        for w, h in ((683, 384), (390, 844), (1440, 900)):
            page.set_viewport_size({"width": w, "height": h})
            assert loc("html").evaluate("e => e.scrollWidth<=e.clientWidth+1")
            assert loc("#reader").evaluate("e => e.scrollWidth <= e.clientWidth+1")
        loc("#themeButton").click()
        with app.store.mutex:
            t = app.store.get(key)
            t.update(result=REPORT + EDGE)
            # Generate history in a single transaction to avoid depending on filesystem speed.
            with app.store.db as db:
                db.executemany(
                    "INSERT INTO history(id,at,kind,message,rev,node) VALUES(?,?,?,?,?,?)",
                    (
                        (key, t["updated"], "operation", "Operation " + str(i), 1, "")
                        for i in range(1200)
                    ),
                )
            app.store.save(t, "blocked", "Прервано на проверке 1200")
        page.reload()
        expect(loc(".eventNotice")).to_contain_text("1200")
        assert loc("#report a").count() == 1
        assert loc("#report a").get_attribute("rel") == "noopener noreferrer"
        assert (
            loc("#report img, #report script, #report object, #report iframe").count()
            == 0
        )
        assert loc("#flow li[data-n]").count() == 59
        loc(".activity>summary").first.click()
        loc(".phase>summary").first.click()
        loc(".phase .break").first.evaluate("""node=>{
            const range=document.createRange()
            range.selectNodeContents(node)
            const s=window.getSelection()
            s.removeAllRanges()
            s.addRange(range)
        }""")
        mark = page.evaluate("getSelection().toString()")
        assert mark.startswith("Operation")
        app.store.save(t, "check", "Новая контрольная запись")
        expect(loc("#flow")).to_contain_text("Новая контрольная запись", timeout=12000)
        assert page.evaluate("getSelection().toString()") == mark
        assert loc("details.phase[open]").count()
        click(page, "earlier")
        expect(loc("#flow li[data-n]")).to_have_count(120)
        events = loc("#flow li[data-n]").evaluate_all(
            "els=>els.map(e=>Number(e.dataset.n))"
        )
        assert events == sorted(set(events))
        loc("#entry").fill("Длинное сообщение\n" + "Условие ввода\n" * 55)
        loc("#widen").click()
        assert loc("#entry").bounding_box()["height"] > 480
        loc("#entry").press("Escape")
        expect(loc("#entry")).to_be_focused()
        page.reload()
        expect(loc("#entry")).to_have_value(
            "Длинное сообщение\n" + "Условие ввода\n" * 55
        )
        print(
            "Markdown, sources, clipboard, blocked embeds, selection and pagination across 1,200 events OK"
        )


def conflict():
    with session(agent("analysis")) as (page, app, folder, srv):
        loc = page.locator
        loc("#addProject").click()
        with patch("workbench.server.pick", side_effect=OSError("unsupported")):
            click(page, "browse")
            expect(loc("#browseHint")).to_contain_text("вручную")
        loc("#root").fill(str(folder))
        click(page, "saveProject")
        expect(loc("[data-act=chooseScope]")).to_contain_text("Без OpenSpec")
        other = page.context.new_page()
        other.goto(srv.url)
        expect(other.locator("#entry")).to_be_enabled()
        with page.expect_response("**/api/draft") as saved:
            loc("#entry").fill("Текст из первого окна")
        assert saved.value.ok
        other.locator("#entry").fill("Альтернативный вариант")
        expect(other.locator("#draftError")).to_contain_text("другом окне")
        click(other, "theirs")
        expect(other.locator("#entry")).to_have_value("Текст из первого окна")
        other.close()
        with patch(
            "workbench.workspace.preferences.draft", side_effect=OSError("read-only")
        ):
            loc("#entry").fill("Сохранить после отказа")
            expect(loc("#draftError")).to_contain_text("не сохранён")
            expect(loc("#entry")).to_have_value("Сохранить после отказа")
        click(page, "retryDraft")
        expect(loc("#draftError")).to_be_hidden()
        project = folder.parent / "Другой отдел" / folder.name
        project.mkdir(parents=True)
        from .project import fixture

        fixture(project)
        loc("#addProject").click()
        loc("#root").fill(str(project))
        click(page, "saveProject")
        expect(loc("#bread")).to_have_attribute("title", str(project))
        expect(loc("#entry")).to_be_enabled()
        expect(loc("#entry")).to_have_value("")
        assert loc(".project").count() == 2
        expect(loc(".projName", has_text="Другой отдел")).to_have_count(1)
        loc("#projects [data-act=createIn]").first.click()
        expect(loc("#entry")).to_have_value("Сохранить после отказа")
        page.keyboard.press("Control+k")
        expect(loc("#query")).to_be_focused()
        loc("#query").fill("Другой отдел")
        expect(loc(".project")).to_have_count(1)
        loc("#query").press("Escape")
        expect(loc(".project")).to_have_count(2)
        click(page, "projects")
        loc("#modal [data-act=pin]").last.click()
        expect(loc("#modal [aria-pressed=true]")).to_have_count(1)
        loc("#modal [data-act=hide]").first.click()
        expect(loc("#projects .project")).to_have_count(1)
        loc("#modal [data-act=hide]").last.click()
        expect(loc("#projects .project")).to_have_count(2)
        print(
            "Manual path fallback, tab conflict, failed draft write, homonyms, pin, hide and search OK"
        )


def stages():
    with session(agent("analysis"), count=2) as (page, app, folder, srv):
        loc = page.locator
        add(page, folder)
        click(page, "chooseScope")
        loc("#work-0").wait_for()
        assert loc("#work-1").is_checked()
        click(page, "assignScope")
        loc("#entry").fill(
            "Сравни цены по двум регионам. Проверь каждое условие отдельно."
        )
        loc("#send").click()
        loc("#flow .runControls [data-act=plan]").wait_for(timeout=15000)
        click(page, "plan")
        expect(loc("#modal .planRow")).to_have_count(2)
        loc("#modal .planRow .stageName").first.click()
        expect(loc("#modal")).to_contain_text("DoR")
        click(page, "preview")
        expect(loc("#dialogText")).to_contain_text("region 1")
        expect(loc("#dialogText")).not_to_contain_text("region 2")
        click(page, "pinInputs")
        expect(loc("#modal")).to_be_hidden()
        click(page, "plan")
        page.screenshot(path=artifacts() / "plan.png")
        click(page, "approve")
        for i in range(2):
            loc("#flow .runControls [data-act=stage]").wait_for(timeout=16000)
            loc("#flow .runControls [data-act=stage]").click()
            click(page, "attest")
            expect(loc("#dialogText")).to_contain_text(f"region {i + 1}")
            loc("#proofNote").fill(
                f"Проверена выдача по региону {i + 1} на заданном примере"
            )
            click(page, "record")
            expect(loc("#modal")).to_be_hidden()
            if i == 0:
                expect(loc("#flow .stageLink")).to_contain_text("1 / 2", timeout=12000)
        loc("#flow [data-act=accept]").wait_for(timeout=18000)
        click(page, "accept")
        click(page, "confirm")
        expect(loc("#currentState")).to_contain_text("Готово")
        task = app.store.all()[0]
        assert (
            len(task["used_sessions"]) == 2 and task["plan"]["status"] == "integrated"
        )
        print(
            "Two confirmed subtasks, separate sessions, filtered inputs and integrated acceptance OK"
        )


if __name__ == "__main__":
    reading()
    conflict()
    stages()
