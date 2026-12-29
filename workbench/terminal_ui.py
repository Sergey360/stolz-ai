"""Interactive terminal controller. Keyboard events never execute operating-system commands."""

import os
import time

from . import terminal_io as console
from .terminal_edit import Editor, new_binding, target_binding
from .terminal_output import ERRORS, line
from .terminal_protocol import Fault, require


class Workspace:
    def __init__(self, client, language=None):
        require(
            client.capabilities.get("interactive") == 1
            and client.capabilities.get("receipts") is True,
            "incompatible",
        )
        self.client = client
        self.status = client.call("ui-status")
        self.en = (language or self.status["language"]) == "en"
        self.focus = "projects"
        self.projects = client.listing("projects")["items"]
        self.tasks = []
        self.selected = {"projects": 0, "tasks": 0, "nodes": 0}
        self.project = None
        self.detail = self.editor = None
        self.waiting = self.searching = self.help = self.offline = False
        self.filters = {"projects": "", "tasks": ""}
        self.notice = ""
        self.scroll = None
        self.rows = 6
        self.discard_until = self.exit_until = self.paste_until = 0.0
        self.exit_code = None
        self.poll_due = time.monotonic() + 1.5
        self.last = self.status.get("last", "")
        self.receipt_position = 0
        self.transcript_cache = None
        self.bottom = self.history_cells = 0
        if self.last:
            self.notice = self.tr("F4 · Последний запрос ", "F4 · Last request ") + self.last

    def tr(self, ru, en):
        return en if self.en else ru

    @property
    def in_dialog(self):
        return self.focus not in ("projects", "tasks")

    def options(self):
        return (
            self.editor.question.get("options", []) if self.editor and self.editor.question else []
        )

    def panes(self):
        result = ["history"]
        if self.detail and self.detail["children"]:
            result.append("nodes")
        if self.editor:
            if self.options():
                result.append("options")
            result.extend(("editor", "submit"))
        return result

    def visible(self, pane):
        if pane == "nodes":
            return self.detail["children"] if self.detail else []
        rows = self.projects if pane == "projects" else self.tasks
        query = self.filters[pane].casefold()
        return [
            r
            for r in rows
            if query in (r["id"] + " " + r.get("title", r.get("name", ""))).casefold()
        ]

    def current(self, pane):
        rows = self.visible(pane)
        pos = self.selected[pane] = min(self.selected[pane], max(0, len(rows) - 1))
        return rows[pos] if rows else None

    def select(self, pane, key):
        self.selected[pane] = next(
            (i for i, row in enumerate(self.visible(pane)) if row["id"] == key), 0
        )

    def set_project(self, item):
        if item:
            tasks = self.client.listing("ui-tasks", project=item["id"], waiting=self.waiting)[
                "items"
            ]
            self.project, self.tasks = item, tasks
            self.selected["tasks"] = 0
            self.filters["tasks"] = ""
            self.focus = "tasks"

    def open(self, key, node=""):
        detail = self.client.call("ui-dialog", id=key, node=node)
        editor = (
            Editor(self.client, target_binding(detail), detail["question"])
            if detail["writable"]
            else None
        )
        self.detail, self.editor = detail, editor
        self.transcript_cache = None
        self.bottom = 0
        self.selected["nodes"] = 0
        self.scroll = None
        self.focus = "options" if self.options() else "history"

    def new(self):
        if self.focus == "projects":
            self.set_project(self.current("projects"))
        if self.focus != "tasks" or not self.project:
            return
        self.status = self.client.call("ui-status")
        require(self.status["route"] != "auto", "manual")
        self.editor = Editor(self.client, new_binding(self.project["id"], self.status))
        self.detail = None
        self.focus = "editor"

    def report(self, problem):
        self.notice = ERRORS[problem.code][int(self.en)]
        if problem.code == "stdin":
            self.notice = self.tr("Введите текст перед отправкой.", "Enter text before sending.")
        if problem.code == "answer":
            self.notice = self.tr(
                "Выберите вариант или введите ответ.", "Choose an option or enter a reply."
            )
        if problem.code == "question":
            self.notice = self.tr(
                "Появился вопрос. F5 · Обновить задачу", "A question arrived. F5 to refresh"
            )
        if problem.code == "unavailable":
            self.offline = True
        if problem.code == "unknown":
            ticket = self.editor.ticket if self.editor and self.editor.unknown else self.last
            if ticket:
                self.notice = self.tr("Нет квитанции · ", "No receipt · ") + ticket

    def changed(self, details):
        old = self.detail
        if self.editor:
            changed = not details["writable"] or self.editor.binding != target_binding(details)
            if changed and (self.editor.body or self.editor.unknown):
                self.editor.stale = True
            elif changed:
                self.open(details["id"], details["node"])
                return
        elif details["writable"]:
            self.open(details["id"], details["node"])
            return
        if self.scroll is not None:
            # Preserve the viewport until the reader returns to the live tail.
            for field in ("history", "previous", "result", "resultStatus"):
                details[field] = old[field]
        self.detail = details
        if self.focus not in self.panes():
            self.focus = "history"

    def refresh(self, *, force=False):
        if self.offline and force:
            replacement = self.client.reconnect()
            status = replacement.call("ui-status")
            require(status["profile"] == self.status["profile"], "profile")
            self.client = replacement
        else:
            status = self.client.call("ui-status")
        require(status["profile"] == self.status["profile"], "profile")
        self.offline = False
        if not self.last:
            self.last = status.get("last", "")
        if not force and status == self.status:
            return
        if self.focus == "projects":
            item = self.current("projects")
            self.projects = self.client.listing("projects")["items"]
            if item:
                self.select("projects", item["id"])
        elif self.focus == "tasks":
            item = self.current("tasks")
            rows = self.client.listing("ui-tasks", project=self.project["id"], waiting=self.waiting)
            self.tasks = rows["items"]
            if item:
                self.select("tasks", item["id"])
        elif self.detail:
            try:
                self.changed(
                    self.client.call("ui-dialog", id=self.detail["id"], node=self.detail["node"])
                )
            except Fault as problem:
                if problem.code in ("missing", "policy") and self.editor:
                    self.editor.stale = True
                raise
        elif self.editor and self.editor.binding != new_binding(self.project["id"], status):
            self.editor.stale = True
        self.status = status

    def tick(self, now):
        editor = self.editor
        if editor and editor.due and now >= editor.due:
            editor.flush(self.client)
            return True
        if not self.offline and now >= self.poll_due:
            self.poll_due = now + 1.5
            old = self.status
            self.refresh()
            return old != self.status
        return False

    def reconcile(self):
        if self.editor and self.editor.unknown:
            self.accepted(self.editor.check_receipt(self.client))
            return
        recent = self.client.call("ui-status")["recent"]
        if self.last or recent:
            # Prefer this window's ticket. F4 again steps through earlier ones,
            # including tickets issued before a restart in another terminal.
            tickets = list(dict.fromkeys(t for t in (self.last, *recent) if t))
            pos = self.receipt_position % len(tickets)
            self.receipt_position = pos + 1
            ticket = tickets[pos]
            try:
                reply = self.client.call("receipt", request=ticket)
            except Fault as problem:
                if problem.code not in ("unknown", "missing"):
                    raise
                self.notice = self.tr("Нет квитанции · ", "No receipt · ") + ticket
                return
            self.notice = self.tr("Принято · ", "Accepted · ") + ticket + "  " + reply["id"]
        else:
            self.notice = self.tr("Отправок из терминала пока нет.", "No terminal submissions yet.")

    def accepted(self, reply):
        node = reply["node"]
        self.last = self.editor.ticket
        self.editor = None
        self.detail = None
        self.focus = "tasks"
        self.notice = self.tr("Служба приняла запрос", "Request accepted") + "  " + self.last
        if reply["operation"] == "new":
            self.waiting = False
            self.filters["tasks"] = ""
        # Never leave an old editor available for a second send if repaint fails.
        self.refresh(force=True)
        self.select("tasks", reply["id"])
        self.open(reply["id"], node)

    def protect(self, closing=False):
        if self.editor and self.editor.dirty:
            try:
                self.editor.flush(self.client)
            except Fault as problem:
                self.report(problem)
        if self.editor and (self.editor.dirty or self.editor.unknown):
            self.notice = (
                self.tr(
                    "Текст не сохранён. Ctrl+C ещё раз для выхода.",
                    "Unsaved text. Press Ctrl+C again to exit.",
                )
                if closing
                else self.tr(
                    "Ввод остался в окне. F8 дважды для сброса.",
                    "Input stays here. Press F8 twice to reset.",
                )
            )
            if self.editor.unknown:
                self.notice = "stolz task receipt " + self.editor.ticket + "  ·  F4"
            return False
        return True

    def close(self, code=0):
        now = time.monotonic()
        if now > self.exit_until and not self.protect(closing=True):
            self.exit_until = now + 4
            return
        self.exit_code = code

    def back(self):
        if self.searching:
            self.searching = False
            self.filters[self.focus] = ""
        elif self.focus == "projects":
            self.close()
        elif self.focus == "tasks":
            self.focus = "projects"
            self.project = None
            self.tasks = []
            self.refresh(force=True)
        elif self.focus in ("editor", "submit", "options", "nodes") and self.detail:
            self.focus = "history"
        elif self.protect():
            if self.detail and self.detail["node"]:
                self.open(self.detail["id"])
            else:
                previous = self.detail["id"] if self.detail else None
                self.detail = self.editor = self.transcript_cache = None
                self.focus = "tasks"
                self.refresh(force=True)
                if previous:
                    self.select("tasks", previous)

    def reset(self):
        now = time.monotonic()
        if not self.editor:
            return
        require(not self.editor.unknown, "unknown")
        if now > self.discard_until:
            self.notice = self.tr(
                "F8 ещё раз · Сбросить местные правки", "F8 again · Discard local edits"
            )
            self.discard_until = now + 4
            return
        self.discard_until = 0
        if self.detail:
            self.open(self.detail["id"], self.detail["node"])
        else:
            status = self.client.call("ui-status")
            self.editor = Editor(self.client, new_binding(self.project["id"], status))
            self.status = status

    def page(self, sign):
        if not self.detail:
            return
        delta = max(1, self.rows - 2)
        question = self.editor and self.editor.question and not self.editor.stale
        if question and self.scroll is None:
            if sign < 0:
                self.focus = "history"
                self.scroll = self.bottom
            return
        if (
            self.scroll is not None
            and sign < 0
            and self.scroll == 0
            and self.detail
            and self.detail["previous"]
        ):
            page = self.client.call(
                "ui-dialog",
                id=self.detail["id"],
                node=self.detail["node"],
                before=self.detail["previous"],
            )
            from .terminal_layout import transcript

            cells = self.history_cells or 79
            before = len(transcript(self, cells))
            self.detail["history"] = page["history"] + self.detail["history"]
            self.detail["previous"] = page["previous"]
            self.transcript_cache = None
            self.scroll = max(0, len(transcript(self, cells)) - before)
        last = self.bottom
        start = last if self.scroll is None else self.scroll
        self.scroll = max(0, start + sign * delta)
        if sign > 0 and self.scroll >= last:
            if question and start < last:
                self.scroll = last
                return
            self.scroll = None
            self.refresh(force=True)

    def list_key(self, name, text):
        pane = self.focus
        if self.searching:
            current = self.filters[pane]
            if name in ("text", "paste"):
                self.filters[pane] = (current + text.replace("\n", " "))[:120]
            elif name == "backspace":
                self.filters[pane] = current[:-1]
            elif name == "enter":
                self.searching = False
            self.selected[pane] = 0
            return
        if name == "search" or (name == "text" and text in ("/", ".")):
            self.searching = True
        elif name == "new" or name == "text" and text.casefold() in ("n", "т"):
            self.new()
        elif name == "text" and text.casefold() in ("w", "ц"):
            self.waiting = not self.waiting
            self.refresh(force=True)
        elif name in ("up", "down", "home", "end", "page_up", "page_down"):
            count = len(self.visible(pane))
            delta = {
                "up": -1,
                "down": 1,
                "home": -count,
                "end": count,
                "page_up": -self.rows,
                "page_down": self.rows,
            }[name]
            self.selected[pane] = max(0, min(count - 1, self.selected[pane] + delta))
        elif name in ("left", "backtab") and pane == "tasks":
            self.back()
        elif name in ("enter", "right", "tab"):
            item = self.current(pane)
            if item and pane == "projects":
                self.set_project(item)
            elif item:
                self.open(
                    item["id"], item["activeNode"] if self.waiting and item["waiting"] else ""
                )

    def key(self, name, text=""):
        now = time.monotonic()
        if name == "paste":
            self.paste_until = now + 0.32
        if name in ("interrupt", "eof"):
            self.help = False
            self.close(130 if name == "interrupt" else 0)
            return
        self.exit_until = 0
        if name != "receipt":
            self.receipt_position = 0
        if name != "discard":
            self.discard_until = 0
        self.notice = ""
        if name == "help" or (
            name == "text" and text == "?" and self.focus != "editor" and not self.searching
        ):
            self.help = not self.help
        elif self.help:
            self.help = False
        elif name == "escape":
            self.back()
        elif name == "overflow":
            raise Fault("limit")
        elif name == "refresh":
            self.refresh(force=True)
        elif name == "receipt":
            self.reconcile()
        elif not self.in_dialog:
            self.list_key(name, text)
        elif name == "discard":
            self.reset()
        elif name == "tab" or name == "backtab":
            panes = self.panes()
            if self.editor and self.editor.question:
                self.scroll = None
            self.focus = panes[
                (panes.index(self.focus) + (1 if name == "tab" else -1)) % len(panes)
            ]
        elif name in ("page_up", "page_down"):
            self.page(-1 if name == "page_up" else 1)
        elif (
            name == "text"
            and self.focus == "history"
            and text.casefold() in ("s", "ы")
            and self.detail
            and self.detail["children"]
        ):
            self.focus = "nodes"
        elif name == "options" and self.options() and self.focus != "nodes":
            self.scroll = None
            self.focus = "options"
        elif name in ("next_part", "previous_part") and self.editor and self.editor.form:
            self.scroll = None
            self.editor.switch(1 if name == "next_part" else -1)
            self.focus = "options" if self.options() else "editor"
        elif name == "send" or name == "enter" and self.focus == "submit":
            if self.focus == "nodes":
                self.notice = self.tr(
                    "Откройте подзадачу клавишей Enter.", "Press Enter to open the subtask."
                )
            elif self.editor and self.editor.form and self.scroll is not None:
                self.scroll = None
                self.focus = "options" if self.options() else "editor"
                self.notice = self.tr(
                    "Проверьте ответ. F6 · Отправить", "Check your answer. F6 to send"
                )
            elif self.editor and now >= self.paste_until:
                try:
                    self.accepted(self.editor.submit(self.client))
                except Fault as problem:
                    if problem.code == "answer" and self.editor and self.editor.form:
                        self.focus = "options" if self.options() else "editor"
                    raise
            elif self.editor:
                self.notice = self.tr(
                    "Вставка завершена. Нажмите F6 для отправки.",
                    "Paste complete. Press F6 to send.",
                )
        elif self.focus == "history":
            if name == "enter" and self.editor:
                self.scroll = None
                self.focus = "options" if self.options() else "editor"
            elif name == "enter" and self.detail and self.detail["children"]:
                self.focus = "nodes"
            elif name in ("up", "down"):
                self.page(-1 if name == "up" else 1)
            elif name == "end":
                self.scroll = None
                self.refresh(force=True)
            elif name == "home":
                self.scroll = 0
            elif name == "paste" and self.editor:
                self.scroll = None
                self.focus = "editor"
                self.editor.edit(name, text)
        elif self.focus == "nodes":
            if name in ("up", "down"):
                self.selected["nodes"] = (
                    self.selected["nodes"] + (1 if name == "down" else -1)
                ) % len(self.visible("nodes"))
            elif name in ("right", "enter"):
                node = self.current("nodes")
                if node and self.protect():
                    self.open(self.detail["id"], node["id"])
        elif self.focus == "options":
            if name in ("up", "down"):
                self.editor.option = (self.editor.option + (1 if name == "down" else -1)) % len(
                    self.options()
                )
            elif name == "text" and text == " " or name == "enter":
                self.editor.toggle()
            elif name == "paste":
                self.focus = "editor"
                self.editor.edit(name, text)
        elif self.focus == "editor":
            self.editor.edit(name, text)


def unsupported(en):
    line(
        "Use an interactive terminal or run stolz task list --plain."
        if en
        else "Откройте интерактивный терминал или выполните stolz task list --plain.",
        error=True,
    )
    return 3


def run(args, location, en):
    from .terminal import Client
    from .terminal_layout import paint

    if args.plain or not console.capable():
        return unsupported(en)
    color = not args.no_color and not os.getenv("NO_COLOR")
    client = Client(args.home, location)
    app = Workspace(client, args.lang or os.getenv("STOLZ_LANG"))
    try:
        with console.screen() as read:
            parser = console.Keys()
            dirty = True
            size = None
            try:
                while app.exit_code is None:
                    current = console.size()
                    if dirty or current != size:
                        size = current
                        frame = paint(app, size.columns, size.lines, color)
                        console.write(frame)
                        dirty = False
                    chunk = read(0.08)
                    now = time.monotonic()
                    try:
                        for name, text in parser.feed(chunk, now):
                            dirty = True
                            if (
                                size.columns >= 54
                                and size.lines >= 17
                                or name in ("interrupt", "eof", "escape")
                            ):
                                app.key(name, text)
                            if app.exit_code is not None:
                                break
                        if app.exit_code is None and app.tick(now):
                            dirty = True
                    except Fault as problem:
                        app.report(problem)
                        dirty = True
            finally:
                if app.exit_code is None:
                    app.protect(closing=True)
    except console.Unsupported:
        return unsupported(en)
    except EOFError:
        return 0
    return app.exit_code or 0
