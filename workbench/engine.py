"""Bounded local execution, resource leases, durable intent and cancellation fences."""

import sqlite3
import threading
import time
from contextlib import contextmanager

from . import (
    api_steps,
    bootstrap,
    initiative_queue,
    initiatives,
    clients,
    conversation,
    directories,
    features,
    memo,
    native,
    packets,
    preferences,
    providers,
    questions,
    readiness,
    removal,
    research,
    resources,
    review,
    role_calls,
    routing,
    scenarios,
    service_shutdown,
    scope,
    stages,
    teams,
    turns,
    window,
)
from .giga import ClientCredentialsRequired, Gone, wire
from .operations import (
    IncompleteAction,
    Mutation,
    check_snapshot,
    context,
    inspect_action,
    parse,
    recover,
    snapshot,
    verify,
)
from .paths import clean, digest
from .profile import create, policy, validate
from .runner import Block, Login, LostReply, QuotaRejected, Retry, Stop, leases
from .store import Store

TERMINAL = ("done", "cancelled")
LABELS = dict(
    read="Чтение",
    search="Поиск",
    status="Статус Git",
    list="Список файлов",
    verify="Проверка",
    write="Запись",
    replace="Правка",
    finish="Результат",
    ask="Уточнение",
)


def safe_error(exc):
    if isinstance(exc, (Block, Retry)):
        return str(exc)
    if isinstance(exc, (OSError, sqlite3.Error)):
        return "Не удалось получить доступ к файлу или хранилищу. Проверьте права и свободное место."
    return (
        "Некорректный ответ или состояние. Проверьте входные данные. Код "
        + type(exc).__name__
    )


class Engine:
    def __init__(self, home, agent=None, *, authorize=lambda: None, api_variables=None,
                 service_lease=None):
        self.authorize = authorize
        self.store = Store(home, service_lease=service_lease)
        self.home = self.store.home
        self.argv = agent
        self.shutdown = threading.Event()
        self.wake = threading.Event()
        self.thread = None
        self.active = {}
        self.diagnostic = False
        self.waiting = {}
        self.capacity = self.store.setting("capacity", default=1)
        self.providers = providers.Registry(self)
        self.admissions = 0
        self.changing = set()
        self.admission_id = 0
        self.submitting = set()
        self.closing = False
        self.catalog_lock = threading.Lock()
        self.shortcut_lock = threading.Lock()
        self.fault = ""
        self.api_steps = api_steps.Steps(self, api_variables)
        self.readiness = readiness.Readiness(self)
        self.bootstrap = bootstrap.Bootstrap(self)
        features.reconcile(self.store)
        hold = self.store.setting(service_shutdown.BARRIER, default=False)
        for t in self.store.all("running"):
            if t["state"] == "running":
                # Determine ownership against the generation that was interrupted.
                interrupted = (t.get("turn") or {}).get("phase") == "sending"
                follow = interrupted and not hold and turns.eligible(t)
                api_steps.next_worker(t)
                role_calls.interrupt(t)
                if review.state(t) == "sending":
                    review.hold(t, review.UNKNOWN)
                    self.store.save(t, "blocked", t["reason"])
                    continue
                if (t.get("formatCorrection") or {}).get("sent") and not t.get(
                    "packageIntent"
                ):
                    t.update(
                        state="blocked",
                        reason="Ответ на запрос исправления формата потерян. Уточните задачу в чате.",
                    )
                    self.store.save(t, "blocked", t["reason"])
                    continue
                if t.get("checkRunning"):
                    t.update(state="blocked", reason="Прервана внешняя проверка. Сверьте её результат.")
                    self.store.save(t, "blocked", t["reason"])
                    continue
                if (
                    window.uncertain(t)
                    or t.get("question")
                    or t.get("nativePending")
                    or conversation.uncertain(t)
                    or t.get("packageIntent")
                ):
                    t["state"] = "blocked"
                    if window.uncertain(t):
                        t["compaction"]["state"] = "unknown"
                        t["reason"] = (
                            "Прервано управление окном. Сверьте последствия перед новым ходом."
                        )
                    elif t.get("question"):
                        t["question"]["auto"] = False
                        t["reason"] = (
                            "Вопрос сохранён. Требуется ответ после перезапуска."
                        )
                    elif conversation.uncertain(t) or t.get("packageIntent"):
                        packets.interrupt(t, "uncertain")
                        t["reason"] = (
                            "Передача сообщения прервана. Сверьте последствия перед новым ходом."
                        )
                    else:
                        t["reason"] = (
                            "Прерван прямой вызов. Сверьте последствия перед новым поручением."
                        )
                    conversation.stop_unknown(self.store, t, "blocked", t["reason"])
                    continue
                if interrupted:
                    if follow:
                        turns.continue_from(t)
                    else:
                        t.update(state="blocked", reason=turns.unknown(t))
                        self.store.save(t, "blocked", t["reason"])
                        continue
                t["state"] = "manual" if t["route"] == "manual" else "queued"
                t["recovered"] = True
                self.store.save(
                    t, "restore", "Приложение перезапущено. Сначала сверим последствия."
                )

        resources.recover(self.store)
        scenarios.recover(self)
        self.initiatives = initiatives.Initiatives(self)
        if hold:
            service_shutdown.recover(self)

    @property
    def busy(self):
        return "diagnostics" if self.diagnostic else next(iter(self.active), None)

    def limits(self):
        maximum = policy(self.home)[0]["maxWorkers"]
        return min(maximum, self.capacity), maximum

    def configure(self, workers):
        with self.store.mutex:
            if type(workers) is not int or not 1 <= workers <= self.limits()[1]:
                raise Block("Число исполнителей превышает предел профиля")
            self.capacity = self.store.setting("capacity", workers)
            self.wake.set()

    @property
    def login(self):
        return self.providers.adapters[providers.GIGACODE.id].auth.pending

    def signed_in(self, connection_id="gigacode"):
        with self.store.mutex:
            self.providers.resolve(
                dict(route="cli", connectionId=connection_id)
            ).auth.set_pending(False)
            self.wake.set()

    def authenticated_turn(self, check):
        return self.providers.adapters[providers.GIGACODE.id].auth.turn(check)

    def agent(self):
        return self.providers.adapters[providers.GIGACODE.id].command()

    @contextmanager
    def admission(self, *, reading=False):
        with self.store.mutex:
            if self.closing or self.shutdown.is_set():
                raise Block("Служба останавливается")
            self.admissions += 1
            self.admission_id += 1
            ticket = self.admission_id
            if not reading:
                self.changing.add(ticket)
        try:
            yield
        finally:
            with self.store.mutex:
                self.admissions -= 1
                self.changing.discard(ticket)

    def idle(self):
        with self.store.mutex:
            if (self.busy or self.admissions or self.catalog_lock.locked()
                    or self.api_steps.calls or self.readiness.jobs or getattr(self, "decoding", False)):
                raise Block("Служба занята. Дождитесь окончания операции.")
            initiative_queue.check_shutdown(self)
            scenarios.check_shutdown(self)
            for t in self.store.all():
                if service_shutdown.pending_task(self, t):
                    raise Block(
                        "Завершите или отмените задания и сверьте последствия перед остановкой."
                    )
            if any(phase != "ready" for phase, _ in self.store.features()):
                raise Block("Сначала проверьте состояние рабочих деревьев")

    def shutdown_idle(self):
        with self.store.mutex:
            self.idle()
            self.closing = True
            self.shutdown.set()
            self.wake.set()

    def submitted(self, request):
        clean(request, 96)
        with self.store.mutex:
            if self.store.retired("removedSubmit", digest(request)):
                raise Block("Поручение уже было принято. Задача удалена.")
            row = self.store.db.execute(
                "SELECT id FROM tasks_v2 WHERE json_extract(body, '$.submitted')=? LIMIT 1",
                (request,),
            ).fetchone()
            return row[0] if row else None

    def submit(self, data, *, acknowledge=None):
        with self.admission():
            if "request" not in data:
                return self._submit(data, acknowledge=acknowledge)
            if acknowledge is not None:
                raise Block("Укажите один способ подтверждения запроса")
            request = clean(data["request"], 96)
            with self.store.mutex:
                prior = self.submitted(request)
                if prior:
                    if self.store.get(prior)["requestHash"] != digest(wire(data)):
                        raise Block("Ключ поручения уже занят")
                    return prior
                if request in self.submitting:
                    raise Block("Поручение уже создаётся")
                self.submitting.add(request)
            try:
                return self._submit(data)
            finally:
                with self.store.mutex:
                    self.submitting.remove(request)

    def _submit(self, data, *, exercise=None, acknowledge=None, prepare_only=False):
        self.authorize()
        with self.store.mutex:
            selected, team = teams.prepare(self, data)
            effective = preferences.prepare(self.store, selected)
            grants = directories.scope(self.store, effective)
            if prepare_only and effective.get("feature") is not None:
                raise Block("Для инициативы выберите общую папку проекта.")
        t = (
            features.prepare(self.store, effective)
            if effective.get("feature") is not None
            else create(self.home, effective, directories=grants)
        )
        with self.store.mutex:
            try:
                preferences.apply(t, data, effective)
                directories.confirm(self.store, t, effective)
                if tool := self.store.setting("projectOpenSpec"):
                    t["specProgram"] = tool
                if t['connection']['id'] == 'gigacode':
                    t['clientPin'] = clients.current_pin(self.store, 'gigacode')
                if team:
                    t["team"] = team
                    teams.grant(self, t, "primary")
                if "routing" in data:
                    if ("settingsRevision" not in data or data.get("confirmRouting") is not True
                            or exercise or prepare_only):
                        raise Block("Подтвердите получателей и состав работы.")
                    routing.configure(self, t, data["routing"])
                if "settingsRevision" in data:
                    preferences.compare(
                        preferences.get(self.store), data["settingsRevision"]
                    )
                if "request" in data:
                    t.update(submitted=data["request"], requestHash=digest(wire(data)))
                if exercise:
                    t["exerciseKind"] = exercise
                    t["exercise"] = exercise == "tutorial"
                if scope.unbound(t):
                    scope.planning(t)
                if prepare_only:
                    return t
                self.store.save(t, "user", t["goal"], acknowledge=acknowledge)
            except BaseException:
                if t.get("feature"):
                    self.store.feature(t["feature"], "inspect")
                raise
            self.wake.set()
            return t["id"]

    def control(
        self,
        key,
        op,
        text="",
        revision=None,
        expected=None,
        *,
        generation=None,
        node=None,
        answer_token=None,
        acknowledge=None,
    ):
        with self.store.mutex:
            t = self.store.get(key)
            if t.get("studioReservation"):
                raise Block("Сначала завершите видеозаказ или сверьте его исход в сценарии.")
            record = None
            if op == "answer" and answer_token is not None:
                if node is None or generation is None or revision is None:
                    raise Block("Укажите текущую версию и этап для ответа")
                intent = questions.answer_intent(text, revision, generation)
                if questions.receipt(self.store, answer_token, key, node, expected, intent=intent):
                    return

                def record(db):
                    db.execute(
                        "INSERT INTO answer_receipts VALUES (?,?,?,?,?)",
                        (answer_token, key, node, expected, intent),
                    )
            if (
                generation is not None
                and generation != t["generation"]
                or node is not None
                and node != t.get("focus", "")
            ):
                raise Block("Исполнение или адресат изменились. Проверьте текущий ход.")
            if revision is not None and revision != t["revision"]:
                raise Block("Задача изменилась в другом окне. Обновите страницу.")
            if t.get("syncIntent"):
                raise Block("Сначала сверьте прерванную отметку OpenSpec")
            if op in ("accept", "releaseTree", "delete", "reviewManually", "reviewReturn") and (
                conversation.pending(self.store, t)
                or turns.uncertain(t)
                or t.get("nativePending")
                or window.uncertain(t)
                or t.get("inflight")
                or t.get("syncIntent")
                or t.get("packageIntent")
            ):
                raise Block(
                    "Сначала завершите передачу сообщений и сверьте последствия"
                )
            if (
                t.get("focus")
                and op in ("accept", "releaseTree")
                and t["state"] != "cancelled"
            ):
                raise Block("Подтвердите каждое условие DoD активной подзадачи")
            if op in ("reviewManually", "reviewReturn"):
                if revision != t["revision"] or generation is None or node is None:
                    raise Block("Укажите текущую версию и этап для ручной проверки")
                return review.manual(self, t, expected, text, send_back=op == "reviewReturn")
            if op == "releaseTree":
                if (
                    key in self.active
                    or t["state"] not in TERMINAL
                    or t["inflight"]
                    or not t.get("feature")
                    or t.get("released")
                    or revision != t["revision"]
                ):
                    raise Block(
                        "Сначала завершите фичу и дождитесь остановки исполнителя"
                    )
                locks = resources.acquire(t, self.home)
                if not locks:
                    raise Block("Ресурс занят")
                try:
                    t["archive"] = features.release(self.store, t["feature"])
                    t["released"] = True
                    self.store.save(
                        t,
                        "control",
                        "Чистое рабочее дерево освобождено. Ветка сохранена.",
                    )
                finally:
                    resources.release(locks)
                return
            if t.get("exerciseKind") and op in ("resume", "amend", "refresh"):
                raise Block("Учебный пример доступен только для чтения")
            if t.get("released") and op != "delete":
                raise Block("Рабочее дерево уже освобождено")
            if op == "delete":
                return removal.confirm(self, {"id": key, "token": expected, "history": "delete"})
            if op == "reconcile":
                if (
                    key in self.active
                    or t["state"] not in ("blocked", "paused", "cancelled")
                    or revision != t["revision"]
                    or expected != t["generation"]
                    or not (
                        turns.uncertain(t)
                        or t.get("inflight")
                        or t.get("nativePending")
                        or conversation.uncertain(t)
                        or window.uncertain(t)
                        or t.get("packageIntent")
                    )
                ):
                    raise Block(
                        "Сначала остановите исполнителя и проверьте текущее состояние"
                    )
                validate(self.home, t)
                explanation = clean(text, 2000)
                if t.get("inflight"):
                    # A human may inspect a cancelled write, never restart that task.
                    # Only the two journalled outcomes are recognized automatically.
                    self.authorize()
                    validate(self.home, t, "write")
                    locks = resources.acquire(t, self.home, hold=True)
                    if not locks:
                        raise Block("Рабочее дерево занято во время сверки")
                    try:
                        explanation = recover(t) + "\n" + explanation
                    finally:
                        resources.release(locks)
                update = (
                    conversation.update_state(t, "unconfirmed")
                    if t.get("delivery")
                    else None
                )
                if t.get("nativePending"):
                    native.refresh_targets(t)
                t.pop("delivery", None)
                turns.clear(t)
                t.pop("turnUnknown", None)
                t.pop("checkRunning", None)
                turns.phase(t, "reconciled")
                packets.interrupt(t, "unconfirmed")
                if window.uncertain(t):
                    t["compaction"]["state"] = "reconciled"
                    window.missing(t, "stale")
                t.update(
                    nativePending=None,
                    nativeVersion=None,
                    answerVersion=None,
                    proofs=[],
                    generation=t["generation"] + 1,
                    reason="",
                )
                if t["state"] != "cancelled":
                    t.update(
                        state="paused",
                        reason="Последствия сверены. Уточните следующий шаг.",
                    )
                    t["needsDirection"] = True
                self.store.save(t, "reconcile", explanation, mutation=update)
                resources.release_owner(self.home, t)
                return
            refresh_scope = False
            if op == "refresh":
                if (
                    key in self.active
                    or t.get("delivery")
                    or conversation.pending(self.store, t)
                ):
                    raise Block("Сначала завершите текущую передачу")
                if t.get("scopeChoice"):
                    validate(self.home, t)
                    refresh_scope = (
                        scope.index(t)["version"] != t["scopeChoice"]["version"]
                    )
                    if t["state"] in ("review", "done") and (
                        not refresh_scope
                        or revision != t["revision"]
                        or expected != t["generation"]
                    ):
                        raise Block(
                            "Подтвердите текущую редакцию перед пересмотром требований"
                        )
            if t["state"] == "cancelled" or (
                t["state"] == "done" and op != "amend" and not refresh_scope
            ):
                raise Block("Задача уже завершена")
            if (t.get("plan") or {}).get("needsReview") and op in (
                "answer",
                "resume",
                "amend",
                "accept",
            ):
                raise Block("Сначала проверьте план после сообщения корню")
            if op == "useCli":
                if (
                    not t.get("acpUnavailable")
                    or t["state"] != "blocked"
                    or t["route"] != "acp"
                    or t.get("session")
                    or t.get("used_sessions")
                    or t["id"] in self.active
                    or t.get("inflight")
                    or t.get("question")
                    or t.get("packageIntent")
                    or t.get("nativePending")
                    or t.get("syncIntent")
                    or turns.uncertain(t)
                    or t["modified"]
                    or window.uncertain(t)
                    or conversation.uncertain(t)
                    or t["generation"] != expected
                    or revision != t["revision"]
                ):
                    raise Block("Менять способ запуска можно только до первого диалога")
                self.authorize()
                validate(self.home, t)
                check_snapshot(t)
                t.update(
                    route="cli",
                    generation=t["generation"] + 1,
                    state="queued",
                    reason="",
                )
                validate(self.home, t)
                self.providers.resolve(t)
                t.pop("acpUnavailable")
                t.pop("capabilities", None)
                for entry in (t.get("plan") or {}).get("items", []):
                    if entry.get("previewVersion"):
                        raise Block(
                            "Сначала пересмотрите закреплённый состав подзадачи"
                        )
                    entry["dor"]["mode"] = "cli"
                self.store.save(
                    t, "control", "Пользователь выбрал диалог CLI до передачи задания"
                )
                self.wake.set()
                return
            if op == "answer":
                form = t.get("question")
                if (
                    turns.uncertain(t)
                    or not form
                    or expected != form["id"]
                    or revision != t["revision"]
                    or t["state"] != "blocked"
                    or form["auto"]
                ):
                    raise Block("Вопрос устарел или ответ уже принят")
                questions.validate_context(self.home, t)
                message = questions.resolve(t, text)
                t["generation"] += 1
                t["state"] = "manual" if t["route"] == "manual" else "queued"
                if scope.unbound(t):
                    scope.planning(t)
                self.store.save(t, "user", message, mutation=record, acknowledge=acknowledge)
                self.wake.set()
                return
            if t.get("question") and op == "resume":
                raise Block("Сначала дайте ответ на вопрос")
            if (
                conversation.uncertain(t)
                or turns.uncertain(t)
                or window.uncertain(t)
                or t.get("packageIntent")
            ) and op not in ("cancel", "pause"):
                raise Block("Исход отправки не установлен. Сверьте последствия.")
            if t.get("needsDirection") and op not in ("cancel", "pause", "amend"):
                if not conversation.pending(self.store, t):
                    raise Block("Уточните следующий шаг в чате")
                t.pop("needsDirection", None)
            if t.get("nativePending") and op not in ("cancel", "pause"):
                raise Block(
                    "Исход прямого вызова неизвестен. Сверьте последствия и уточните задачу."
                )
            t["generation"] += 1
            if op in ("pause", "cancel"):
                role_calls.interrupt(t)
                for item in t.get("roleAttempts", []):
                    if item["state"] == "unknown" and item["id"] in self.api_steps.calls:
                        self.api_steps.calls[item["id"]][1].stop()
                if review.state(t) == "sending":
                    review.hold(t, review.UNKNOWN)
                packets.interrupt(t, "uncertain")
            if op == "accept":
                if (
                    t["state"] != "review"
                    or not t["proofs"]
                    or t["proofs"][-1]["snapshot"] != snapshot(t)
                    or expected != t["proofs"][-1]["snapshot"]
                    or revision != t["revision"]
                ):
                    raise Block("Проверка устарела. Сверьте результат заново.")
                scope.required(t)
                if t.get("change") and not t.get("scopeChoice"):
                    raise Block(
                        "Результат старой версии. Свяжите условия OpenSpec и получите новую проверку."
                    )
                validate(self.home, t, "accept")
                check_snapshot(t)
                stages.verify_owner(t)
                t["proofs"][-1]["checks"].append(
                    "Ручная приёмка пользователем без автоматического функционального теста"
                )
                t.update(state="done", reason="")
                message = "Пользователь подтвердил текущую версию вручную"
            elif op == "cancel":
                turns.clear(t)
                t["question"] = None
                if (t.get("delivery") or {}).get("phase") == "prepared":
                    t.pop("delivery")
                t["state"] = "cancelled"

                def stop(db):
                    db.execute(
                        "UPDATE inbox SET state='withdrawn' WHERE id=? AND state IN ('queued','prepared')",
                        (key,),
                    )
                    db.execute(
                        "UPDATE inbox SET state='uncertain' WHERE id=? AND state='sending'",
                        (key,),
                    )

                self.store.save(
                    t,
                    "control",
                    "Задача отменена. Уже сделанные правки сохранены.",
                    mutation=stop,
                )
                if key not in self.active:
                    resources.release_owner(self.home, t)
                self.wake.set()
                return
            elif op == "pause":
                t["state"], t["reason"] = "paused", ""
                if ((t.get("resumeTurn") or t.get("agentProfile"))
                        and (t.get("turn") or {}).get("phase") == "sending"
                        and t["turn"]["role"] in ("author", "repair")):
                    t["reason"] = turns.unknown(t)
                if review.state(t) == "held":
                    t["reason"] = t["reviewStep"]["reason"]
                if t.get("question"):
                    t["question"]["auto"] = False
                    t.update(
                        state="blocked", reason="Субагент остановлен. Ответьте сами."
                    )
                elif t.get("nativePending"):
                    t["reason"] = (
                        "Прямой ход остановлен. Проверьте последствия и уточните задачу."
                    )
                message = "Пауза до явного продолжения"
            elif op in ("resume", "amend", "refresh"):
                if (
                    op != "amend"
                    and t["state"] not in ("blocked", "paused", "manual")
                    and not (refresh_scope and t["state"] in ("review", "done"))
                ):
                    raise Block("Продолжение доступно только после остановки")
                if op == "resume" and not conversation.pending(self.store, t):
                    if t.get("handoffWait"):
                        raise Block("Отправьте следующее сообщение исполнителю.")
                    if (t.get("formatCorrection") or {}).get("sent"):
                        raise Block(
                            "Запрос исправления уже отправлен. Уточните задачу в чате."
                        )
                    if review.state(t) in ("held", "sending"):
                        raise Block(
                            "Проверьте результат вручную или уточните задачу в чате."
                        )
                message = "Продолжение по запросу пользователя"
                if op in ("amend", "refresh"):
                    if op == "amend" and (
                        key in self.active or conversation.pending(self.store, t)
                    ):
                        raise Block(
                            "Во время исполнения отправляйте сообщения через очередь"
                        )
                    self.store.archive(t)
                    turns.clear(t)
                    research.abandon(t)
                    memo.advance(t)
                if op == "amend":
                    clean(text)
                    if t.get("nativePending") and key in self.active:
                        raise Block(
                            "Остановите прямой ход и проверьте результат перед уточнением"
                        )
                    conversation.revise_candidate(t)
                    t.update(
                        question=None,
                        nativePending=None,
                        nativeVersion=None,
                        answerVersion=None,
                    )
                    t.pop("needsDirection", None)
                    if len(t["decisions"]) >= 100:
                        raise Block(
                            "Достигнут предел уточнений. Создайте связанную задачу."
                        )
                    t.setdefault("sessionRevision", t["revision"])
                    t["revision"] += 1
                    t["decisions"].append(text)
                    message = text
                    t.update(
                        result="",
                        proofs=[],
                        memory=[],
                        prior="",
                        repeat=0,
                    )
                if op == "refresh":
                    validate(self.home, t)
                    from .planning import clear_inputs

                    clear_inputs(t)
                    if t["inflight"]:
                        raise Block("Сначала требуется сверка незавершённой записи")
                    from .operations import fetch

                    conversation.revise_candidate(t)
                    # Direct execution observes a single tree. Retire the parent's
                    # baseline too, or suspend() will restore a stale fingerprint.
                    version = (
                        questions.project_version(t) if t["route"] == "auto" else None
                    )
                    for dialog in [t, t["parent"]] if t.get("focus") else [t]:
                        dialog.update(nativeVersion=version, proofs=[])
                        if dialog.get("answerVersion") and dialog["decisions"]:
                            dialog.setdefault("withdrawnDecisions", {})[
                                str(len(dialog["decisions"]) - 1)
                            ] = "Снимок обновлён"
                        dialog["answerVersion"] = None
                        # An external edit must not be attributed to this agent.
                        for name in list(dialog["reads"]):
                            current = scope.observation(
                                t, name, fetch({**t, **dialog}, name)
                            )
                            if current != dialog["reads"][name]:
                                dialog["modified"].pop(name, None)
                                dialog["reads"][name] = current
                    if version:
                        for row in (t.get("plan") or {}).get("items", []):
                            saved = row.get("dialog")
                            if saved and saved.get("nativeVersion") != version:
                                saved.update(
                                    nativeVersion=version, proofs=[], answerVersion=None
                                )
                        stages.invalidate(t)
                    t.update(
                        memory=[],
                        proofs=[],
                        spec_version=None,
                        result="",
                    )
                    message = "Пользователь подтвердил новый снимок файлов"
                t["state"] = "manual" if t["route"] == "manual" else "queued"
                t["reason"] = ""
                if refresh_scope:
                    t.update(
                        state="paused",
                        reason="Подтвердите новую редакцию OpenSpec перед продолжением",
                    )
                elif t.get("question"):
                    questions.pending(t, t["question"]["items"])
                    t["question"]["auto"] = False
                    t.update(
                        state="blocked", reason="Снимок обновлён. Пересмотрите вопрос."
                    )
            else:
                raise Block("Неизвестная команда")
            if t["state"] in ("queued", "manual") and scope.unbound(t):
                scope.planning(t)
            conversation.stop_unknown(
                self.store, t, "user" if op == "amend" else "control", message
            )
            if key not in self.active and t["state"] == "done":
                resources.release_owner(self.home, t)
            self.wake.set()

    def guard(self, t):
        if self.shutdown.is_set():
            raise Stop()
        self.authorize()
        current = self.store.get(t["id"])
        if current["generation"] != t["generation"] or current["state"] != "running":
            raise Stop()
        teams.active(self.store, t)

    def save(self, t, kind, message):
        with self.store.mutex:
            self.guard(t)
            if kind == "question":
                conversation.boundary(self, t)
            self.store.save(t, kind, message)

    def usage(self, t, p):
        if t["steps"] >= p["maxSteps"] - (1 if t.get("focus") else 0):
            raise Block("Исчерпан лимит шагов. Сохранены результаты и журнал.")
        t["steps"] += 1
        self.save(t, "step", "Шаг " + str(t["steps"]))

    def action(self, t, a):
        def check():
            self.guard(t)

        check()
        op = a["op"]
        if op != "ask":
            conversation.yield_to_queue(self, t)
        response = inspect_action(self.home, t, a, check)
        from . import handoff

        if isinstance(response, Mutation) and handoff.repeated_write(t, a):
            response = {"error": "Повторная полная запись отклонена. Используй finish, если задача решена. "
                                 "Для другой правки используй точную замену replace.",
                        "alreadySaved": a["path"]}
        name = LABELS[op] + (" · " + a["path"] if "path" in a else "")
        if isinstance(response, Mutation):
            with self.store.mutex:
                check()
                conversation.yield_to_queue(self, t)
                check_snapshot(t)
                validate(self.home, t, "write")
                turns.phase(t, "writing")
                t["inflight"] = response.receipt
                self.store.save(t, "intent", name + " · намерение сохранено")
                response.apply()
                message = recover(t)
                turns.phase(t, "written", "write")
                self.store.save(t, "write", message)
            response = {"saved": a["path"]}
        elif op == "ask":
            with self.store.mutex:
                conversation.yield_to_queue(self, t)
                questions.pending(t, response, a)
                self.save(t, "question", t["reason"])
            return
        elif op in ("verify", "finish"):
            if op == "finish" and (t.get("scopeChoice") or t.get("withoutSpec")):
                t["result"] = a["text"]
            if not t.get("pendingCheck"):
                turns.prepare_check(self, t, op, a.get("text", ""))
            turns.start_check(self, t)
            response = verify(self.home, t, check, before_external=lambda: turns.external(self, t))
            turns.finish_check(t, response)
            memo.verification(t, response)
            if response.get("ok") and op == "finish" and t["mode"] == "analysis":
                failure = ""
                if not t["reads"] and not t.get("withoutSpec"):
                    failure = "Сначала изучите файлы проекта"
                elif any(item not in a["text"] for item in t["required"]):
                    failure = "Не все обязательные фрагменты есть в отчёте"
                if failure:
                    t["result"] = ""
                    response = dict(failed=failure, missingEvidence=True)
            if response.get("ok"):
                t["proofs"] = [response]
                if op == "finish":
                    with self.store.mutex:
                        check()
                        conversation.yield_to_queue(self, t)
                        check_snapshot(t)
                        if response["snapshot"] != snapshot(t):
                            raise Block("Доказательства устарели")
                        validate(self.home, t, "finish")
                        t["result"] = a["text"]
                        stages.submit_candidate(self, t, response)
                    return
            else:
                t["proofs"] = []
                name += " · " + response["failed"]
        memo.controlled(t, op, name, response)
        # A rephrased report cannot change the absence of an edit.
        empty_finish = op == "finish" and response.get("missingChange") is True
        missing_evidence = op == "finish" and response.get("missingEvidence") is True
        signature = digest(wire([op if empty_finish or missing_evidence else a, response]))
        t["repeat"] = t["repeat"] + 1 if t["prior"] == signature else 1
        t["prior"] = signature
        t["memory"].append(
            name
            + (
                " · " + response["error"]
                if isinstance(response, dict) and "error" in response
                else ""
            )
        )
        t["memory"] = t["memory"][-20:]
        if t["repeat"] == 1:
            t["compressRepeats"] = 0
        if (
            t["repeat"] == 1
            and op in ("read", "replace", "write", "verify")
            and not (
                isinstance(response, dict)
                and (response.get("failed") or response.get("error"))
            )
        ):
            t["usefulSteps"] = t.get("usefulSteps", 0) + 1
        if missing_evidence and t["repeat"] >= 3:
            raise Block(response["failed"] + ". Три попытки без прогресса. Уточните задачу в чате.")
        if empty_finish and t["repeat"] >= 3:
            raise Block(
                "Три отчёта подряд без правки исходников. "
                "Уточните в чате, какой файл и результат ожидаете."
            )
        if op in ("list", "read", "search", "status"):
            turns.phase(t, "observed", "read")
        handoff.observe(t, a, response)
        self.save(t, "operation", t["memory"][-1])
        if t["repeat"] >= 3:
            raise Retry("Три одинаковых действия без прогресса")
        return response

    def begin(self, t):
        p, _ = validate(self.home, t)
        clients.verify_task(self, t)
        routing.grant_author(self, t)
        t.pop("handoffWait", None)
        if t.get("syncIntent") or window.uncertain(t) or turns.uncertain(t):
            raise Block("Сначала сверьте незавершённое действие")
        if t["inflight"]:
            self.save_after_recovery(t)
        check_snapshot(t)
        teams.active(self.store, t)
        scope.begin(t, lambda: self.guard(t))
        conversation.prepare(self, t)
        continuation = t.get("resumeTurn") or {}
        if t.pop("recovered", False) and not continuation.get("charged"):
            if t["restarts"] >= p["maxRestarts"]:
                raise Block("Достигнут предел автоматических восстановлений")
            t["restarts"] += 1
            if continuation:
                continuation["charged"] = True
        stages.start(self, t, p)
        binding = digest(
            wire(
                [
                    str(self.home),
                    t["root"],
                    t["root_id"],
                    t["id"],
                    t.get("sessionRevision", t["revision"]),
                    t["policy"],
                    t["route"],
                    *([t["authorEpoch"]] if t.get("authorEpoch") else []),
                    *([t["feature"]] if t.get("feature") else []),
                    *([t["focus"]] if t.get("focus") else []),
                ]
            )
        )
        if t["workspace"] != binding:
            if (t.get("resumeTurn") or t.get("pendingCheck")
                    or (t.get("delivery") or {}).get("material")):
                raise Block("Рабочая область изменилась. Продолжение остановлено.")
            t.update(session=None, session_turns=0, workspace=binding)
        turns.check_resume(self, t)
        if review.state(t) == "ready":
            return p
        review.check_author(t)
        window.checkpoint(t, p)
        t["disabledExtensions"] = p["disabled"]
        if providers.connection(t) == providers.GIGACODE and (
            t["route"] == "auto" or (t.get("models") or {}).get("primary")
        ):
            from pathlib import Path
            import tempfile

            argv = self.agent()
            t["cliVersion"] = None
            if (
                Path(argv[0]).stem.lower() == "gigacode"
                and "context" not in p["disabled"]
            ):
                with tempfile.TemporaryDirectory(prefix="stolz-version-") as cwd:
                    t["cliVersion"] = window.read_version(
                        argv, cwd, lambda: self.guard(t)
                    )
        self.save(t, "check", "Профиль, навыки и состояние файлов проверены")
        return p

    def save_after_recovery(self, t):
        change = t["inflight"]
        msg = recover(t)
        confirmed = t["modified"].get(change["path"]) == change["after"]
        if confirmed:
            check_snapshot(t)
        turns.phase(t, "written" if confirmed else "received", "write" if confirmed else None)
        self.save(t, "restore", msg)

    def check_owner(self, t, sid):
        self.store.check_owner(t, sid)

    def bind(self, t, sid, kind):
        with self.store.mutex:
            self._bind(t, sid, kind)

    def _bind(self, t, sid, kind):
        self.check_owner(t, sid)
        if kind == "resume" and t.get("session") != sid:
            raise Block("Диалог не соответствует ожидаемому сеансу")
        used = t.setdefault("used_sessions", [])
        if kind != "resume" and digest(sid) in used:
            raise Block("Вместо нового диалога агент вернул старый ID")
        if digest(sid) not in used:
            used.append(digest(sid))
        t["session"] = sid
        if t.get("pendingWindow"):
            sample = t.pop("pendingWindow")
            window.measure(t, sample["sample"], sid=sid, model=sample["model"])
        self.save(
            t,
            "session",
            {
                "resume": "Продолжен прежний диалог",
                "restore": "История недоступна. Контекст восстановлен из записи задачи",
                "new": "Открыт новый диалог",
            }[kind],
        )

    def attempt(self, t, p, a=None):
        def guard():
            self.guard(t)
            if policy(self.home)[1] != t["policy"]:
                raise Block("Во время исполнения изменились разрешения задачи")

        check = turns.monitor(self, t, guard)
        if review.state(t) == "ready":
            return review.execute(self, t, p, check)
        if review.state(t) in ("sending", "held"):
            raise Block(review.UNKNOWN)
        if t.get("pendingCheck"):
            saved = t["pendingCheck"]
            if saved["op"] == "retry":
                return stages.retry_check(self, t, check)
            if saved["op"] == "direct":
                return native.check_result(self, t, check)
            action = {"op": saved["op"]}
            if saved["op"] == "finish":
                action["text"] = saved["text"]
            response = self.action(t, action)
            if t["state"] != "running":
                return
        else:
            response = None
        if t.get("verifyOnly"):
            return stages.retry_check(self, t, check)
        if t.get("question"):
            form = t["question"]
            if not form["auto"]:
                raise Block("Не получен ответ на вопрос")
            form["auto"] = False
            t.setdefault("delegated", []).append(digest(wire(form["items"])))
            self.save(t, "control", "Отвечает отдельный субагент Stolz AI")
            questions.validate_context(self.home, t)
            try:
                turns.start(t, p, "delegate")
                self.usage(t, p)
                if teams.member(t, "delegate"):
                    answers, why = role_calls.consultation(self, t, check, p)
                else:
                    answers, why = self.providers.resolve(t).consult(
                        t, check, lambda: self.usage(t, p)
                    )
                check()
                questions.validate_context(self.home, t)
                research.validate_receipt(self.home, t, check)
                with self.store.mutex:
                    conversation.boundary(self, t)
                    decision = questions.resolve(t, answers, reason=why)
                    self.save(t, "decision", decision)
            except Stop:
                raise
            except Exception as exc:
                if not t.get("question"):
                    raise
                t.pop("pendingSources", None)
                form.pop("evidence", None)
                reason = (
                    safe_error(exc)
                    if isinstance(exc, Block)
                    else "Субагент не дал допустимого ответа."
                )
                t.update(
                    state="blocked",
                    reason=reason + " Ответьте вручную.",
                )
                self.save(t, "question", t["reason"])
                return
        if role_calls.needs_plan(t):
            return role_calls.plan(self, t, p, check)
        if t["route"] == "auto":
            return self.providers.resolve(t).direct(t, p)
        if t["route"] == "manual":
            self.usage(t, p)
            value = self.action(t, a)
            if t["state"] == "running":
                t["state"] = "manual"
                self.save(t, "control", "Готов к следующему действию")
            return value
        sandbox = self.home / "sessions" / t["id"]
        if t.get("authorEpoch"):
            sandbox = sandbox / t["authorEpoch"]
        if t.get("focus"):
            sandbox = sandbox / t["focus"]
        sandbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        if sandbox.resolve() != sandbox:
            raise Block("Рабочий каталог агента был заменён")
        provider = self.providers.resolve(t)
        dialog = provider.conversation(t, sandbox, check, p["turnSeconds"])
        try:
            while t["state"] == "running":
                if self.providers.waiting(t):
                    raise Login("Ожидается вход в " + provider.auth.label)
                conversation.prepare(self, t)
                if (
                    t.get("delivery")
                    and isinstance(response, dict)
                    and response.get("missingChange")
                ):
                    response = None
                correction = t.get("formatCorrection")
                if correction and (
                    correction.get("sent")
                    or not t.get("session")
                    or correction["session"] != digest(t["session"])
                    or correction["revision"] != t["revision"]
                ):
                    raise Block(
                        "Повтор исправления формата отключён. Уточните задачу в чате."
                    )
                if window.rotate(self.home, t, p):
                    dialog.close()
                    self.save(
                        t,
                        "restore",
                        "Смена сеанса по явному пределу профиля. Решения сохранены.",
                    )
                with provider.auth.turn(check):
                    turns.start(t, p)
                    self.usage(t, p)
                    window.checkpoint(t, p)
                    last = {"error": correction["error"]} if correction else response
                    prompt = window.prepare(
                        self,
                        t,
                        lambda last=last: context(self.home, t, last, material=self.api_steps.material(t)),
                        dialog.compaction_channel,
                    )

                    def before_send(prompt=prompt, correction=correction):
                        check()
                        research.validate_receipt(self.home, t, check)
                        with self.store.mutex:
                            if not t.get("delivery"):
                                conversation.yield_to_queue(self, t)
                            else:
                                conversation.boundary(self, t)
                            turns.check_resume(self, t)
                            self.api_steps.material(t, prompt)
                            role_calls.author_send(self, t)
                            turns.phase(t, "sending")
                            packets.preparing(self, t, prompt)
                            if correction:
                                correction["sent"] = True
                                self.save(
                                    t,
                                    "intent",
                                    "Запрошено однократное исправление формата",
                                )
                            conversation.begin_send(self, t)
                            if not t.get("delivery") and not t.get("packageIntent"):
                                self.store.save(t)

                    raw = dialog.ask(prompt, before_send)
                check()
                if t["session"]:
                    t["session_turns"] = t.get("session_turns", 0) + 1
                research.consume(t)
                action = parse(raw)
                with self.store.mutex:
                    t.pop("resumeTurn", None)
                    t.pop("formatCorrection", None)
                    turns.record_reply(self, t, action)
                if correction:
                    if action is None:
                        raise Block("Ожидалась исправленная операция. Повтор отключён.")
                if action is None:
                    if response == {
                        "error": "Ответьте ровно одним JSON-объектом согласно инструкции."
                    }:
                        if provider.identity.id in providers.EXTERNAL:
                            raise Block("Ожидался структурированный ответ агента")
                        raise Retry("Ожидался структурированный ответ GigaCode")
                    response = {
                        "error": "Ответьте ровно одним JSON-объектом согласно инструкции."
                    }
                    continue
                try:
                    response = self.action(t, action)
                except IncompleteAction as exc:
                    if (
                        correction
                        or t["route"] != "cli"
                        or not t.get("reviewer", {}).get("enabled")
                    ):
                        raise
                    with self.store.mutex:
                        self.guard(t)
                        conversation.yield_to_queue(self, t)
                        validate(self.home, t, action["op"])
                        t["formatCorrection"] = dict(
                            session=digest(t["session"]),
                            revision=t["revision"],
                            error=str(exc),
                        )
                        response = None
                        self.save(t, "format", str(exc))
        finally:
            dialog.close()

    def _reserve(self, t, manual=None):
        self.authorize()
        k = t["id"]
        if not initiative_queue.may_reserve(self, t):
            return None
        if (
            self.shutdown.is_set()
            or self.closing
            or self.diagnostic
            or k in self.active
            or len(self.active) >= self.limits()[0]
        ):
            self.waiting[k] = "Ожидает свободного исполнителя"
            return None
        if t.get("studioReservation"):
            self.waiting[k] = "Задача ожидает результат видеозаказа или сверку."
            return None
        if self.api_steps.activity(k)["active"]:
            self.waiting[k] = "Дождитесь завершения шага API в этой задаче."
            return None
        pending = self.providers.pending(t)
        if pending:
            self.waiting[k] = "Ожидает входа в " + pending.label
            return None
        locks = resources.acquire(t, self.home, hold=True)
        if not locks:
            self.waiting[k] = (
                "Занята папка, общая заметка или ресурс проверки. После освобождения сверю версии."
            )
            return None
        try:
            if not initiative_queue.reserve(self, t):
                resources.release(locks, keep=resources.retained(t))
                return None
            t.pop("acpUnavailable", None)
            api_steps.next_worker(t)
            t.update(
                state="running",
                reason="",
                lastRun=time.time(),
            )
            t["worker"] = next(i for i in range(1, 6) if i not in self.active.values())
            self.store.save(
                t, "control", "Исполнитель " + str(t["worker"]) + " начал работу"
            )
            self.active[k] = t["worker"]
            self.waiting.pop(k, None)
            return locks
        except BaseException:
            resources.release(locks, keep=resources.retained(t))
            raise

    def drive(self, key, manual=None):
        with self.store.mutex:
            t = self.store.get(key)
            if t["state"] != ("manual" if manual is not None else "queued"):
                raise Block("Задача не ожидает выполнения")
            locks = self._reserve(t, manual)
            if not locks:
                raise Block(self.waiting[key])
        return self._execute(t, locks, manual)

    def _continue_turn(self, t, limits, exc):
        # The previous transport has left its context manager and reaped its process.
        with self.store.mutex:
            self.guard(t)
            item = t["turn"]
            sent = item["phase"] == "sending"
            if turns.protected(t) or item["phase"] not in ("starting", "sending"):
                raise Block(str(exc) + ". Автоматический повтор остановлен.") from exc
            conversation.yield_to_queue(self, t)
            if (
                t["restarts"] >= limits["maxRestarts"]
                or t["steps"] + int(bool(t.get("focus"))) >= limits["maxSteps"]
                or sent and not turns.eligible(t)
                or item.get("followup")
                or t.get("resumeTurn")
            ):
                if sent:
                    raise Block(turns.unknown(t)) from exc
                raise Block("Исчерпан бюджет автоматического восстановления.") from exc
            validate(self.home, t)
            check_snapshot(t)
            review.check_author(t)
            if sent:
                turns.continue_from(t, charged=True)
                turns.check_resume(self, t)
                message = "Ответ не пришёл. Состояние сверено. Запрашиваю следующий шаг в том же диалоге."
            else:
                message = "Запуск прерван до передачи данных. Повторяю подготовку."
            t["restarts"] += 1
            self.save(t, "restore", message)

    def _execute(self, t, locks, manual=None):
        key = t["id"]
        try:
            leases(locks)
            p = self.begin(t)
            while True:
                try:
                    return self.attempt(t, p, manual)
                except Retry as e:
                    self.guard(t)
                    item = t.get("turn") or {}
                    if turns.uncertain(t) or t.get("pendingCheck"):
                        raise Block("Проверка прервана. Сверьте результат.") from e
                    if isinstance(e, LostReply) and item.get("role") in ("author", "repair"):
                        self._continue_turn(t, p, e)
                        p = self.begin(t)
                        continue
                    if (
                        t["route"] == "auto"
                        or t.get("resumeTurn")
                        or review.state(t) in ("sending", "returned", "ready")
                        or t.get("formatCorrection")
                        or conversation.uncertain(t)
                        or t.get("packageIntent")
                        or t.get("question")
                        or manual is not None
                        or t["restarts"] >= p["maxRestarts"]
                        or t["last_fault"] == str(e)
                        or t["inflight"]
                    ):
                        raise Block(
                            str(e) + ". Автоматический повтор остановлен."
                        ) from e
                    if isinstance(e, Gone):
                        t.update(session=None, session_turns=0)
                    t.update(
                        last_fault=str(e),
                        restarts=t["restarts"] + 1,
                        prior="",
                        repeat=0,
                    )
                    turns.phase(t, "resuming")
                    self.save(
                        t, "restore", str(e) + ". Возобновляю с сохранённого шага."
                    )
                    self.begin(t)
        except Stop:
            return
        except Login as e:
            with self.store.mutex:
                if self.store.get(key)["generation"] == t["generation"]:
                    turns.phase(t, "login")
                    packets.interrupt(t, "login")
                    if conversation.uncertain(t):
                        # A definite login refusal happened before acceptance.
                        t["delivery"]["phase"] = "prepared"
                        self.store.save(
                            t, mutation=conversation.update_state(t, "prepared")
                        )
                    t.update(state="queued", reason=str(e))
                    self.store.save(
                        t,
                        "control",
                        "Требуется штатный вход в " + (self.providers.pending(t) or self.providers.resolve(t).auth).label
                        + ". Очередь приостановлена.",
                    )
        except Exception as e:
            with self.store.mutex:
                if self.store.get(key)["generation"] == t["generation"]:
                    if isinstance(e, QuotaRejected):
                        from . import handoff

                        if handoff.on_quota(self, t):
                            return
                    outgoing = t.get("delivery") or {}
                    if outgoing.get("material") and outgoing.get("phase") == "prepared":
                        self.api_steps.retire(t)
                        return
                    if t.get("question"):
                        t["question"]["auto"] = False
                    role_calls.interrupt(t)
                    if review.state(t) in ("sending", "ready"):
                        review.hold(t, safe_error(e))
                    elif (t.get("agentProfile") and (t.get("turn") or {}).get("phase") == "sending"
                          and t["turn"]["role"] in ("author", "repair")):
                        t.update(state="blocked", reason=safe_error(e) + " " + turns.unknown(t), proofs=[])
                    else:
                        t.update(state="blocked", reason=safe_error(e), proofs=[])
                    if (
                        isinstance(e, ClientCredentialsRequired)
                        and t["route"] == "acp"
                        and not t.get("session")
                        and not t.get("used_sessions")
                        and not t["modified"]
                    ):
                        t["acpUnavailable"] = True
                    if t.get("nativePending"):
                        t["reason"] += (
                            " Повтор отключён. Сверьте последствия и уточните задачу."
                        )
                    packets.interrupt(t, "uncertain")
                    conversation.stop_unknown(self.store, t, "blocked", t["reason"])
            if manual is not None:
                raise Block(safe_error(e)) from e
        finally:
            leases([])
            with self.store.mutex:
                keep = True
                try:
                    keep = resources.retained(self.store.get(key))
                finally:
                    resources.release(locks, keep=keep)
                    self.active.pop(key, None)
                    self.wake.set()

    def start(self):
        def loop():
            threads = []
            while not self.shutdown.is_set():
                self.wake.clear()
                threads = [job for job in threads if job.is_alive()]
                try:
                    with self.store.mutex:
                        if self.closing or self.shutdown.is_set():
                            break
                        self.initiatives.advance()
                        jobs = sorted(
                            self.store.all("queued"),
                            key=lambda t: t.get("lastRun", t["created"]),
                        )
                        for t in jobs:
                            try:
                                locks = self._reserve(t)
                            except (OSError, Block) as e:
                                t.update(state="blocked", reason=safe_error(e))
                                self.store.save(t, "blocked", t["reason"])
                                continue
                            if not locks:
                                continue
                            thread = threading.Thread(
                                target=self._execute,
                                args=(t, locks),
                                name="feature-" + t["id"][:8],
                                daemon=True,
                            )
                            try:
                                thread.start()
                            except Exception:
                                self.active.pop(t["id"], None)
                                resources.release(locks, keep=resources.retained(t))
                                t.update(
                                    state="blocked",
                                    reason="Не удалось запустить исполнителя",
                                )
                                self.store.save(t, "blocked", t["reason"])
                                raise
                            threads.append(thread)
                        scenarios.dispatch(self, threads)
                except Exception as e:
                    self.fault = safe_error(e)
                    break
                self.wake.wait(1)
            for job in threads:
                job.join()

        if self.thread:
            raise Block("Диспетчер уже запущен")
        self.thread = threading.Thread(target=loop, name="dispatcher", daemon=True)
        self.thread.start()

    def close(self):
        self.shutdown.set()
        self.readiness.close()
        with self.store.mutex:
            for _, call in self.api_steps.calls.values():
                call.stop()
        self.wake.set()
        if self.thread:
            self.thread.join()
        # A writer may still be copying a staged file during its final save.
        with self.store.mutex:
            self.api_steps.profiles.keys.clear()
            scenarios.cleanup(self)
        self.store.close()
