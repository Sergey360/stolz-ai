"""Width-aware, keyboard-first terminal layout. Only paint() emits control sequences."""

import unicodedata

from .terminal_output import plain


def width(char):
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("F", "W") else 1


def fit(value, cells):
    value = plain(value)
    if cells <= 0:
        return ""
    size = 0
    for i, char in enumerate(value):
        amount = width(char)
        if size + amount > cells:
            while size > cells - 1:
                i -= 1
                size -= width(value[i])
            return value[:i] + "…" + " " * (cells - 1 - size)
        size += amount
    return value + " " * (cells - size)


def wrap(value, cells, caret=None):
    """Wrap on display cells. Retain blank lines and the final insertion point."""
    value = plain(value, multiline=True)
    lines = []
    part = []
    position = (0, 0)
    offset = 0
    for i, char in enumerate(value):
        amount = width(char)
        if char != "\n" and offset + amount > cells:
            lines.append("".join(part))
            part = []
            offset = 0
        if caret == i:
            position = (len(lines), offset)
        if char == "\n":
            lines.append("".join(part))
            part = []
            offset = 0
        else:
            part.append(char)
            offset += amount
    if caret is not None and caret >= len(value):
        if offset == cells:
            lines.append("".join(part))
            part = []
            offset = 0
        position = (len(lines), offset)
    lines.append("".join(part))
    return lines, position


def segment(rows, index, height):
    first = max(0, min(index - height // 2, len(rows) - height))
    return list(enumerate(rows[first : first + height], first))


def translated(app, state):
    if app.en:
        return state
    return {
        "done": "завершено",
        "blocked": "ожидание",
        "running": "работает",
        "manual": "вручную",
        "cancelled": "отменено",
        "planning": "планирование",
        "review": "проверка",
        "question": "вопрос",
        "queued": "в очереди",
        "paused": "пауза",
        "ready": "готово",
        "verified": "проверено",
        "analysis": "анализ",
        "agent": "агент",
        "document": "документ",
        "code": "код",
        "result": "результат",
        "finish": "итог",
        "stale": "обновить",
        "decision": "решение",
        "steps": "шаги",
        "auto": "авто",
        "prepared": "подготовлено",
        "sending": "отправляется",
        "uncertain": "уточните статус",
    }.get(state, state)


def connection(app, info):
    who = {
        "codex": "Codex",
        "qwen": "Qwen",
        "gigacode": "GigaCode",
        "manual": app.tr("Вручную", "Manual"),
    }.get(info["provider"], info["provider"])
    via = info["route"]
    return who if via == "manual" else who + "/" + translated(app, via)


def listing(app, pane, height):
    tr = app.tr
    heading = tr("Проекты", "Projects") if pane == "projects" else tr("Задачи", "Tasks")
    rows = app.visible(pane)
    selected = app.selected[pane]
    prefix = "> " if app.focus == pane else "  "
    result = [prefix + heading + "  " + str(len(rows))]
    if app.filters[pane] or app.searching and app.focus == pane:
        result.append(
            "/ " + app.filters[pane] + ("_" if app.searching and app.focus == pane else "")
        )
    if app.waiting and pane == "tasks":
        result.append(tr("  Ждут ответа", "  Waiting for you"))
    if not rows:
        result.append(tr("  Здесь пока пусто", "  No matches yet"))
    if not rows and pane == "tasks":
        result.append(tr("  N · Новая задача", "  N · New task"))
    for i, item in segment(rows, selected, height - len(result)):
        mark = ("> " if app.focus == pane else "· ") if selected == i else "  "
        if pane == "projects":
            title = item["name"] + " · " + item["id"][:6]
        else:
            state = "?" if item["waiting"] else translated(app, item["state"])
            title = f"[{state}] {item['title'] or item['id'][:8]}"
        result.append(mark + title)
    return result[:height]


def transcript(app, cells):
    d = app.detail
    tr = app.tr
    if not d:
        return [
            tr("Новая задача · Анализ", "New task · Analysis"),
            tr("Перед отправкой проверьте исполнителя.", "Check the provider before sending."),
            tr("F6 · Отправить", "F6 · Send"),
        ]
    # Only the frame and editor change on most keystrokes. Keep a single
    # wrapped transcript per view, invalidated on resize, paging or new data.
    tag = (cells, len(d["history"]), bool(app.editor))
    cached = app.transcript_cache
    if cached and cached[0] is d and cached[1] == tag:
        return cached[2]
    lines = []

    def add(label, text):
        lines.append(label)
        lines.extend("  │ " + row for row in wrap(text, cells - 4)[0])

    if d["previous"]:
        lines.append(tr("PgUp · Ранее", "PgUp · Earlier"))
    add(tr("Задача", "Task"), d["goal"])
    for index, row in enumerate(d["history"]):
        if (
            not index
            and not d["previous"]
            and not d["node"]
            and row["type"] == "user"
            and row["text"] == d["goal"]
        ):
            continue
        if index + 1 == len(d["history"]) and (
            row["type"] in ("result", "finish", "done")
            and row["text"] == d["result"]
            or row["type"] == "question"
            and d["question"]
        ):
            continue
        name = tr("Вы", "You") if row["type"] == "user" else translated(app, row["type"])
        add(name, row["text"])
    if d["result"]:
        final = d["resultStatus"] == "final"
        add(
            tr("Результат", "Result")
            if final
            else tr("Предварительный ответ", "Preliminary answer"),
            d["result"],
        )
    for row in d["queue"]:
        add(translated(app, row["state"]), row["text"])
    if d["question"]:
        for item in d["question"]["items"]:
            add(item["header"] or tr("Вопрос", "Question"), item["question"])
            for index, option in enumerate(item["options"], 1):
                add(f"· {index}", option["label"] + "  " + option["description"])
    if d["children"]:
        lines.append(tr("S · Подзадачи", "S · Subtasks") + "  " + str(len(d["children"])))
    if not app.editor:
        lines.append(tr("Только чтение", "Read only"))
    app.transcript_cache = (d, tag, lines)
    return lines


def dialog(app, cells, height):
    e, tr = app.editor, app.tr
    cursor = None
    editing = app.focus == "editor"
    edit_lines, place = wrap(e.text, cells - 4, e.caret) if e else ([], (0, 0))
    editing_height = min(max(5, len(edit_lines)), max(3, height // 2)) if e else 0
    readable = max(1, height - editing_height - (3 if e else 0))
    app.rows = readable
    app.history_cells = cells
    active_options = app.options()
    if app.focus == "nodes":
        nodes = app.visible("nodes")
        app.selected["nodes"] = min(app.selected["nodes"], max(0, len(nodes) - 1))
        selected = app.selected["nodes"]
        top = [tr("> Подзадачи · Enter открыть", "> Subtasks · Enter to open")]
        for i, node in segment(nodes, selected, readable - 1):
            top.append(
                ("> " if i == selected else "  ")
                + translated(app, node["state"])
                + " · "
                + node["goal"]
            )
    elif e and e.question and app.scroll is None and (not e.stale or app.focus != "history"):
        q = e.question
        app.bottom = max(0, len(transcript(app, cells)) - readable)
        label = fit(q["header"], 15).rstrip() if q["header"] else tr("Вопрос", "Question")
        label += f" {e.part + 1}/{len(e.answers)}"
        label += tr(" · несколько", " · multi-select") if q.get("multiSelect") else ""
        if len(e.answers) > 1:
            label += "  F2→ F3←"
        question = wrap(q["question"], cells - 2)[0]
        if len(question) > max(1, readable // 2 - 1) or active_options:
            label += tr(" · PgUp весь текст", " · PgUp full text")
        top = [label] + ["│ " + v for v in question[: max(1, readable // 2 - 1)]]
        for i, option in segment(active_options, e.option, max(0, readable - len(top))):
            selected = app.focus == "options" and e.option == i
            flag = "[x] " if i in e.choices else "[ ] "
            body = option["label"] + (
                " · " + option["description"] if selected and option["description"] else ""
            )
            top.append(("> " if selected else "  ") + flag + body)
    else:
        body = transcript(app, cells)
        app.bottom = max(0, len(body) - readable)
        start = app.bottom if app.scroll is None else min(app.bottom, app.scroll)
        top = body[start : start + readable]
    rows = top[:readable] + [""] * max(0, readable - len(top))
    if e:
        label = tr("Свободный ответ", "Your answer") if e.form else tr("Сообщение", "Message")
        if not app.detail:
            label = tr("Поручение", "Task description")
        mark = "> " if editing else "  "
        state = (
            tr("только в окне", "memory only")
            if not e.enabled
            else tr("изменён", "modified")
            if e.dirty
            else tr("черновик сохранён", "draft saved")
            if e.body
            else ""
        )
        rows.append(f"{mark}{label}  {len(e.text)}/{4000 if e.form else 12000}  {state}")
        offset = max(0, min(place[0] - editing_height + 1, len(edit_lines) - editing_height))
        if editing:
            cursor = (len(rows) + place[0] - offset, 2 + place[1])
        for i in range(editing_height):
            content = edit_lines[offset + i] if offset + i < len(edit_lines) else ""
            rows.append("│ " + content)
        action = tr("Ответить", "Reply") if e.form else tr("Отправить", "Send")
        if e.unknown:
            action = tr("Проверить отправку", "Check receipt")
        command = "[ F6  " + action + " ]"
        if app.focus == "nodes":
            command = tr("Enter · Открыть подзадачу", "Enter · Open subtask")
        elif e.pending:
            command = tr("Ожидается ответ службы", "Waiting for the web submission")
        elif e.stale and not e.unknown:
            command = tr("F8 дважды · Загрузить заново", "F8 twice · Reload")
        rows += [
            ("> " if app.focus == "submit" else "  ") + command,
            tr("Enter · Новая строка    Tab · Перейти", "Enter · New line    Tab · Move focus")
            if editing
            else tr("Tab · Сменить область   F1 · Справка", "Tab · Change focus   F1 · Help"),
        ]
    return rows, cursor


def help_rows(tr):
    return [
        tr("Stolz AI · Клавиатура", "Stolz AI · Keyboard"),
        "",
        tr(
            "↑ ↓ · Выбрать     Enter · Открыть     Esc · Назад",
            "↑ ↓ · Select     Enter · Open     Esc · Back",
        ),
        tr("Tab / Shift+Tab · Перейти между областями", "Tab / Shift+Tab · Move between areas"),
        tr(
            "/ · Поиск    W · Ждут ответа    N · Новая задача",
            "/ · Search    W · Waiting    N · New task",
        ),
        tr(
            "S · Подзадачи    PgUp / PgDn · Листать историю",
            "S · Subtasks    PgUp / PgDn · Scroll history",
        ),
        tr("F2 / F3 · Следующий или предыдущий вопрос", "F2 / F3 · Next or previous question"),
        tr("F7 · Варианты    Пробел · Выбрать ответ", "F7 · Options    Space · Pick an answer"),
        tr("Enter в редакторе · Новая строка", "Enter in the editor · New line"),
        tr("F6 или кнопка «Отправить» · Передать текст", "F6 or the Send button · Submit"),
        tr("F4 · Квитанции по очереди    F5 · Обновить", "F4 · Cycle receipts    F5 · Refresh"),
        tr("F8 дважды · Загрузить сохранённый текст", "F8 twice · Reload saved text"),
        tr("Ctrl+C · Выйти и оставить задачи в службе", "Ctrl+C · Leave tasks running and exit"),
        tr("F1 или Esc · Закрыть справку", "F1 or Esc · Close help"),
    ]


def paint(app, width_columns, height, color):
    columns = min(320, max(1, width_columns - 1))
    height = min(120, height)
    tr = app.tr
    cursor = None
    if columns < 53 or height < 17:
        rows = [tr("Увеличьте окно до 54×17. Ctrl+C · Выход", "Resize to 54×17. Ctrl+C · Exit")]
        if app.notice and app.exit_until:
            rows = wrap(app.notice, columns)[0] + rows
    elif app.help:
        rows = help_rows(tr)
    else:
        d, e = app.detail, app.editor
        title = (
            fit(app.project["name"], max(9, min(32, columns // 4))).rstrip()
            if app.project
            else tr("Проекты", "Projects")
        )
        if d:
            address = d["node"] or d["id"]
            title += " / " + (tr("Подзадача", "Subtask") if d["node"] else tr("Задача", "Task"))
            title += " " + address[:8] + " · " + translated(app, d["state"])
            if columns < 119 or d["node"]:
                title += " · " + d["goal"].split("\n", 1)[0]
        elif e:
            title += tr(" / Новая задача", " / New task")
        rows = [" Stolz AI   /   " + title, "─" * columns]
        available = height - 5
        app.rows = max(2, available - 2)
        wide = columns >= 119
        if wide:
            p, t = 23, max(29, min(44, columns // 4))
            right = columns - p - t - 6
            projects = listing(app, "projects", available)
            tasks = listing(app, "tasks", available) if app.project else []
            if app.in_dialog:
                body, cursor = dialog(app, right, available)
            else:
                body = [
                    tr("Enter · Открыть", "Enter · Open"),
                    tr("N · Начать задачу", "N · Start a task"),
                ]
            for index in range(available):
                values = [
                    fit(items[index] if index < len(items) else "", count)
                    for items, count in ((projects, p), (tasks, t), (body, right))
                ]
                rows.append(" │ ".join(values))
            if cursor:
                cursor = cursor[0] + 2, cursor[1] + p + t + 6
        elif app.in_dialog:
            body, cursor = dialog(app, columns, available)
            rows.extend(body)
            if cursor:
                cursor = cursor[0] + 2, cursor[1]
        else:
            rows.extend(listing(app, app.focus, available))
        rows += [""] * max(0, height - 3 - len(rows))
        if d:
            ctx = d["context"]
            pct = ctx.get("percent")
            context = (
                ("~" if ctx["status"] == "estimated" else "") + str(round(pct)) + "%"
                if isinstance(pct, (float, int))
                else "?"
            )
            route = connection(app, d) + " · " + translated(app, d["mode"])
            if columns < 70:
                route += (
                    "  " + tr("к ", "ctx ") + context + tr("  оч. ", "  q ") + str(d["pending"])
                )
            else:
                route += (
                    "  "
                    + tr("контекст ", "context ")
                    + context
                    + tr("  очередь ", "  queue ")
                    + str(d["pending"])
                )
        else:
            route = connection(app, app.status)
            if app.waiting and not e:
                route += tr(" · Ждут ответа", " · Waiting for you")
        status = (
            (tr("Профиль ", "Profile ") if columns >= 70 else "#")
            + app.status["profile"][:6]
            + "  "
            + route
        )
        if e and e.stale and not e.pending:
            status = tr(
                "Вопрос или черновик изменился. F8 дважды · Обновить",
                "Question or draft changed. F8 twice · Reload",
            )
        if e and e.pending:
            status = tr(
                "Отправка из веба. Проверьте её в том окне.",
                "Web submission pending. Check the original window.",
            )
        message = app.notice
        if not message and app.scroll is not None and d and app.focus != "nodes":
            message = tr(
                "История · PgDn к последней реплике",
                "History · PgDn to return to the latest message",
            )
        if app.offline:
            status = tr("Нет связи. F5 · Подключиться", "Disconnected. F5 · Reconnect")
        if e and e.unknown:
            status = tr(
                "Исход неизвестен. F4 · Проверить запрос", "Outcome unknown. F4 · Check receipt"
            )
        rows += [status, message, shortcuts(app)]
    output = ["\x1b[?25l"]
    for index in range(height):
        row = rows[index] if index < len(rows) else ""
        ink = ""
        if color:
            if index == 0:
                ink = "\x1b[1;96m"
            elif index == height - 2 and row:
                ink = "\x1b[93m"
            elif row.startswith("> "):
                ink = "\x1b[1;36m"
            elif index in (1, height - 1):
                ink = "\x1b[36m"
        output.append(
            f"\x1b[{index + 1};1H"
            + ink
            + fit(row, columns).rstrip()
            + ("\x1b[0m" if ink else "")
            + "\x1b[K"
        )
    if cursor:
        output.append(f"\x1b[{cursor[0] + 1};{cursor[1] + 1}H\x1b[?25h")
    return "".join(output)


def shortcuts(app):
    tr = app.tr
    if app.searching:
        return tr("Enter · Применить    Esc · Сбросить", "Enter · Apply    Esc · Clear")
    if not app.in_dialog:
        return tr(
            "↑↓ Выбор  Enter Открыть  / Поиск  N Создать  W Вопросы  F1 Помощь  Ctrl+C Выход",
            "↑↓ Select  Enter Open  / Search  N New  W Waiting  F1 Help  Ctrl+C Exit",
        )
    if app.focus == "options":
        return tr(
            "↑↓ Варианты   Пробел Выбрать   Tab Текст   F2 Далее   F6 Ответить",
            "↑↓ Options   Space Select   Tab Text   F2 Next   F6 Reply",
        )
    return tr(
        "Esc Назад   Tab Перейти   PgUp/PgDn История   F1 Помощь   Ctrl+C Выход",
        "Esc Back   Tab Focus   PgUp/PgDn History   F1 Help   Ctrl+C Exit",
    )
