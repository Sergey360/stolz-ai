"""Editing without a shell or executable Markdown. Persist only through the service."""

import json
import time
import uuid

from .terminal_protocol import ID, Fault, answer_form, argument, require, valid


def new_binding(project, status):
    return {
        "action": "new",
        "project": project,
        "provider": status["provider"],
        "settings": status["settings"],
    }


def target_binding(detail):
    q = detail["question"]
    return {
        "action": "answer" if q else "send",
        "id": detail["id"],
        "node": detail["node"],
        "revision": detail["revision"],
        "question": q["id"] if q else "",
    }


class Editor:
    def __init__(self, client, binding, question=None):
        self.binding = binding
        self.form = question
        saved = client.call("ui-draft", binding=binding)
        self.enabled = saved["enabled"]
        self.revision = saved["revision"]
        self.saved = saved["body"]
        self.pending = saved.get("pending", False)
        self.stale = self.pending
        self.ticket = ""
        self.unknown = False
        self.due = None
        self.error = ""
        self.part = self.option = 0
        self.answers = self._restore()
        self.caret = len(self.text)
        self.dirty = False

    def _restore(self):
        if not self.form:
            return [{"text": self.saved, "choices": []}]
        questions = self.form["items"]
        if not self.saved:
            return [{"text": "", "choices": []} for _ in questions]
        try:
            rows = json.loads(self.saved)
        except (ValueError, RecursionError):
            raise Fault("conflict") from None
        require(isinstance(rows, list) and len(rows) == len(questions), "conflict")
        for reply, q in zip(rows, questions):
            require(
                isinstance(reply, dict)
                and set(reply) == {"text", "choices"}
                and isinstance(reply["text"], str)
                and isinstance(reply["choices"], list)
                and all(type(v) is int and 0 <= v < len(q["options"]) for v in reply["choices"]),
                "conflict",
            )
        return rows

    @property
    def text(self):
        return self.answers[self.part]["text"]

    @property
    def question(self):
        return self.form["items"][self.part] if self.form else None

    @property
    def choices(self):
        return self.answers[self.part]["choices"]

    @property
    def body(self):
        if not self.form:
            return self.text
        if not any(row["text"] or row["choices"] for row in self.answers):
            return ""
        return json.dumps(self.answers, ensure_ascii=False, separators=(",", ":"))

    def change(self, value=None, caret=None):
        require(not self.unknown and not self.pending, "conflict")
        if value is not None:
            require(len(value) <= 64000, "limit")
            self.answers[self.part]["text"] = value
            self.caret = caret
        self.ticket = ""
        self.error = ""
        self.dirty = self.body != self.saved
        self.due = (
            time.monotonic() + 0.45 if self.enabled and not self.stale and self.dirty else None
        )

    def edit(self, key, value):
        pos, text = self.caret, self.text
        if key in ("text", "paste", "enter"):
            value = "\n" if key == "enter" else value
            self.change(text[:pos] + value + text[pos:], pos + len(value))
        elif key == "backspace" and pos:
            self.change(text[: pos - 1] + text[pos:], pos - 1)
        elif key == "delete" and pos < len(text):
            self.change(text[:pos] + text[pos + 1 :], pos)
        elif key in ("left", "right"):
            self.caret = max(0, min(len(text), pos + (1 if key == "right" else -1)))
        elif key in ("up", "down", "home", "end"):
            start = text.rfind("\n", 0, pos) + 1
            end = (text + "\n").index("\n", pos)
            if key == "up" and start:
                previous = text.rfind("\n", 0, start - 1) + 1
                self.caret = min(start - 1, previous + pos - start)
            elif key == "down" and end < len(text):
                self.caret = min((text + "\n").index("\n", end + 1), end + 1 + pos - start)
            elif key == "home":
                self.caret = start
            elif key == "end":
                self.caret = end

    def switch(self, delta):
        if self.form:
            self.part = (self.part + delta) % len(self.answers)
            self.option = 0
            self.caret = len(self.text)

    def toggle(self):
        require(self.question and self.option < len(self.question["options"]), "answer")
        require(not self.unknown and not self.pending, "conflict")
        if self.option in self.choices:
            self.choices.remove(self.option)
        elif self.question.get("multiSelect"):
            self.choices.append(self.option)
        else:
            self.choices[:] = [self.option]
        self.change()

    def flush(self, client):
        self.due = None
        if not self.enabled or not self.dirty:
            return
        require(not self.stale, "conflict")
        try:
            body = self.body
            if body != self.saved:
                require(not body or body.strip(), "stdin")
                reply = client.call(
                    "ui-draft", binding=self.binding, body=body, revision=self.revision
                )
                self.revision, self.saved = reply["revision"], body
            self.dirty = False
            self.error = ""
        except Fault as problem:
            if problem.code in ("conflict", "question", "missing"):
                self.stale = True
            self.error = problem.code
            raise

    def check_receipt(self, client):
        require(self.ticket, "unknown")
        receipt = client.call("receipt", request=self.ticket)
        return self._accepted(receipt)

    def _accepted(self, receipt):
        require(
            receipt.get("accepted") is True
            and receipt.get("operation") == self.binding["action"]
            and valid(ID, receipt.get("id"))
            and receipt.get("node") == self.binding.get("node", "")
            and receipt["id"] == self.binding.get("id", receipt["id"]),
            "unknown",
        )
        self.unknown = False
        self.dirty = False
        return receipt

    def submit(self, client):
        if self.unknown:
            return self.check_receipt(client)
        require(not self.stale and not self.pending, "conflict")
        if self.form:
            for index, row in enumerate(self.answers):
                if not row["text"].strip() and not row["choices"]:
                    self.switch(index - self.part)
                    raise Fault("answer")
            answer_form(
                {
                    "id": self.form["id"],
                    "revision": self.binding["revision"],
                    "answers": self.answers,
                }
            )
        else:
            argument(self.text, 12000)
        self.flush(client)
        self.ticket = self.ticket or uuid.uuid4().hex
        data = {
            "binding": self.binding,
            "request": self.ticket,
            "body": self.saved if self.enabled else self.body,
            "revision": self.revision,
        }
        try:
            require(client.call("ui-reserve", **data).get("reserved") is True, "conflict")
        except Fault as problem:
            if problem.code in ("conflict", "question", "missing"):
                self.stale = True
            raise
        self.unknown = True
        try:
            return self._accepted(client.call("ui-submit", **data))
        except Fault as problem:
            self.unknown = problem.code in ("unknown", "unavailable", "internal")
            if problem.code in ("conflict", "question", "missing"):
                self.stale = True
            raise
