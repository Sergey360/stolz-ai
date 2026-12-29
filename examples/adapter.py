"""Exercise the provider boundary in a test. No executable, account or model."""

from types import SimpleNamespace

from workbench.providers import Connection, connection
from workbench.runner import Block

EXAMPLE = Connection("lesson", "Offline lesson", "agent", "fixture", "none", "local")
MODELS = ("fixture-small",)


class Lesson:
    identity = EXAMPLE

    def __init__(self):
        self.auth = SimpleNamespace(pending=False)

    def catalog(self):
        return {"models": [{"id": name} for name in MODELS]}

    def command(self):
        raise Block("The lesson cannot launch a process")

    def evaluate(self, assignment, prompt, check, timeout, claim):
        raise Block("The lesson has no review channel")

    def conversation(self, task, sandbox, check, timeout):
        if connection(task) != self.identity or task.get("session") is not None:
            raise Block("Expected a fresh lesson")
        return LessonDialog(task, check)


class LessonDialog:
    compaction_channel = None

    def __init__(self, task, check):
        self.task = task
        self.check = check
        self.closed = False

    def ask(self, prompt, before_send):
        self.check()
        if self.closed or connection(self.task) != EXAMPLE:
            raise Block("Lesson unavailable")
        before_send()
        return "Local example completed"

    def close(self):
        self.closed = True
