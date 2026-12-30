"""Managed agent roles share the task scheduler, never a provider's native tools."""

import threading
from contextlib import contextmanager

from . import clients, conversation, models, providers, turns, window
from .agent_protocol import CHANGED, CHOICE, guarded
from .paths import Block, digest
from .profile import policy, validate


def isolated_context(task):
    return (task.get("feature") or {}).get("source", task["root"])


class ManagedAgent:
    def __init__(self, app, identity, client):
        self.app, self.identity, self.client = app, identity, client
        self.auth = providers.SignIn(app.store, identity)
        self.lock = threading.Lock()
        self.salt = app.store.setting("profileId")

    def command(self):
        providers.allowed(policy(self.app.home)[0], self.identity.id)
        return [clients.selected(self.app.store, self.identity.id, providers.executable)]

    @guarded
    def catalog(self):
        if not self.lock.acquire(blocking=False):
            raise Block("Каталог уже загружается")
        try:
            p, stamp = policy(self.app.home)
            providers.allowed(p, self.identity.id)

            def check():
                self.app.authorize()
                if self.app.shutdown.is_set() or policy(self.app.home)[1] != stamp:
                    raise Block("Проверка подключения остановлена")

            check()
            with models.review_workspace() as cwd, self.client(
                self.command(), cwd, check, min(90, p["turnSeconds"]), self.salt
            ) as client:
                client.initialize()
                rows = [] if "models" in p["disabled"] else client.catalog()
                check()
                data = dict(models=rows, profile=client.binding)
                providers.checked_profile(dict(
                    route="cli", connectionId=self.identity.id, agentProfile=client.binding,
                ), p, store=self.app.store)
                return data
        finally:
            self.lock.release()

    def conversation(self, task, sandbox, check, timeout):
        return Dialog(self, task, sandbox, check, timeout)

    def start(self, profile, selection, cwd, check, timeout, previous=None, *, auxiliary=False):
        if not profile or profile.get("connection") != self.identity.id:
            raise Block(CHANGED)
        check()
        argv = self.command()
        if providers.program(argv[0]) != profile["program"]:
            raise Block(CHANGED)
        client = self.client(argv, cwd, check, timeout, self.salt)
        try:
            client.initialize()
            client.require(profile)
            client.open(selection, previous, auxiliary=auxiliary)
            if previous is not None and client.sid != previous:
                raise Block("CLI открыл другой диалог")
            client.require(profile)
            return client
        except BaseException:
            client.close()
            raise

    @contextmanager
    def separate(self, profile, selection, cwd, check, timeout):
        with self.start(profile, selection, cwd, check, timeout, auxiliary=True) as client:
            yield client

    @guarded
    def evaluate(self, assignment, prompt, check, timeout, claim):
        if assignment["connection"] != self.identity.id:
            raise Block(CHANGED)
        with self.auth.turn(check), models.review_workspace() as cwd, self.separate(
            assignment["agentProfile"], assignment["model"], cwd, check, timeout
        ) as client:
            reply = client.reply(prompt, lambda: claim(client.sid))
            check()
            return reply, client.model

    @guarded
    def consult(self, task, check, spend):
        from . import questions

        app, store = self.app, self.app.store

        def respond(cwd, prompt, authorized, timeout):
            def claim():
                with store.mutex:
                    authorized()
                    conversation.boundary(app, task)
                    questions.validate_context(app.home, task)
                    stamp = digest(client.sid)
                    if stamp in task.get("used_sessions", []) or store.retired("retiredSession", stamp) or store.db.execute(
                        "SELECT 1 FROM session_owners WHERE stamp=?", (stamp,)
                    ).fetchone():
                        raise Block("Для ответа нужен отдельный сеанс консультанта")
                    turns.phase(task, "sending")
                    store.save(
                        task, "intent", "Подготовлен отдельный вопрос консультанту",
                        mutation=lambda db: db.execute(
                            "INSERT INTO session_owners(stamp,id,node) VALUES(?,?,?)",
                            (stamp, task["id"], "delegate:" + str(task["steps"])),
                        ),
                    )

            with self.separate(task["agentProfile"], models.chosen(task, "delegate"),
                               cwd, authorized, timeout) as client:
                reply = client.reply(prompt, claim)
                authorized()
                turns.phase(task, "received")
                task.setdefault("appliedModels", {})["delegate"] = client.model
                return reply

        with self.auth.turn(check):
            return questions.consult(app.home, task, None, check, spend, respond=respond)


class Dialog:
    compaction_channel = None
    client = None

    def __init__(self, agent, task, cwd, check, timeout):
        self.agent, self.app, self.task = agent, agent.app, task
        self.cwd, self.check, self.timeout = cwd, check, timeout

    def close(self):
        if self.client:
            self.client.close()
            self.client = None

    @guarded
    def ask(self, prompt, before_send):
        app, task = self.app, self.task
        profile, previous = task["agentProfile"], task.get("session")
        if previous is not None:
            app.store.check_owner(task, previous, required=True)
        fresh = self.client is None
        if fresh:
            self.client = self.agent.start(
                profile, models.chosen(task), self.cwd, self.check, self.timeout, previous
            )
            if previous and task.get("appliedModels", {}).get("primary") != self.client.model:
                raise Block(CHOICE)
        else:
            self.client.deadline()
            self.client.verify()
            if previous != self.client.sid:
                raise Block(CHANGED)
        client = self.client
        client.require(profile)

        def claim():
            with app.store.mutex:
                self.check()
                limits, _ = validate(app.home, task)
                providers.checked_profile(task, limits, isolated_context(task), app.store)
                if fresh:
                    app.bind(task, client.sid, "new" if not previous else "resume")
                else:
                    app.store.check_owner(task, previous, required=True)
                task["cliVersion"] = client.version
                task.setdefault("appliedModels", {})["primary"] = client.model
                task.setdefault("capabilities", {})["primary"] = dict(
                    version=client.version, channel=client.dialect, route="cli", role="primary",
                    selection=models.chosen(task), binding=window.binding(task),
                    models="models" not in limits["disabled"], effort="effort" in client.model,
                    usage=False, usageSource="unknown", compress=False, compressReason="unverified",
                )
                before_send()

        result = client.reply(prompt, claim)
        self.check()
        if client.sample and "context" not in task.get("disabledExtensions", []):
            used, size = client.sample
            model = client.model["id"]
            if window.measure(task, dict(
                subtype="get_context_usage", totalTokens=used, contextWindowSize=size,
                isEstimated=True, modelName=model,
            ), sid=client.sid, model=model):
                task["window"]["source"] = client.dialect
                task["capabilities"]["primary"].update(usage=True, usageSource="event")
        return result
