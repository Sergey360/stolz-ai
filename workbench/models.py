"""Per-task model choices and the GigaCode transport. No global CLI edits."""

import re

import tempfile
import time
from contextlib import contextmanager

from gigacode2api.api_cli import EFFORTS, Failure, Session, ensure_model

from . import giga
from .paths import Block, clean
from .profile import policy, route_disabled
from .runner import Child, Login, LostReply, Retry


def _choice(value, data):
    if not isinstance(value, dict) or set(value) - {"id", "effort"}:
        raise Block("Некорректный выбор модели")
    if not value:
        return {}
    from . import providers

    connection = providers.connection(data)
    if connection.id in providers.EXTERNAL:
        from .agent_protocol import MODEL, QWEN_MODEL

        pattern = QWEN_MODEL if connection == providers.QWEN else MODEL
        if not pattern.fullmatch(clean(value.get("id"), 256)):
            raise Block("Выберите модель из каталога подключения")
        if "effort" in value and not re.fullmatch(r"[a-z0-9_-]{1,32}", clean(value["effort"], 32)):
            raise Block("Уровень рассуждения недоступен")
        return dict(value)
    try:
        model = clean(ensure_model(value), 512)
    except Failure:
        raise Block("Для выбора модели нужен ID из каталога GigaCode") from None
    if "effort" in value and value["effort"] not in EFFORTS:
        raise Block("Неизвестный уровень reasoning")
    return dict(value, id=model)


def selection(data, p):
    options = data.get("models", {})
    if not isinstance(options, dict) or set(options) - {"primary", "delegate"}:
        raise Block("Проверьте настройки моделей задачи")
    main = _choice(options.get("primary", {}), data)
    answer = options.get("delegate", "inherit")
    if answer != "inherit":
        answer = _choice(answer, data)
        if answer and data.get("answerBy") != "agent":
            raise Block("Для модели субагента включите делегирование")
    if main and data["route"] not in ("auto", "cli", "steps"):
        raise Block("Этот способ работы не поддерживает выбор основной модели")
    if (main or answer not in ("inherit", {})) and "models" in p["disabled"]:
        raise Block("Управление моделями отключено локальной политикой")
    return dict(primary=main, delegate=answer)


def reviewer(data, p):
    """Review is an independent role. Never turn consultation into permission."""
    cfg = data["reviewer"]
    if (
        not isinstance(cfg, dict)
        or set(cfg) - {"enabled", "model", "rounds"}
        or type(cfg.get("enabled")) is not bool
        or type(cfg.get("rounds", 3)) is not int
        or not 1 <= cfg.get("rounds", 3) <= 5
    ):
        raise Block("Для рецензента выберите от одного до пяти раундов")
    model = cfg.get("model", "inherit")
    if model != "inherit":
        assignments = data.get("routing")
        pinned = (assignments.get("pinnedReviewer")
                  if isinstance(assignments, dict) and data.get("authorEpoch") else None)
        if pinned:
            from .teams import adapter_data

            if model != pinned["model"]:
                raise Block("Изменилась модель назначенного рецензента.")
            model = _choice(model, adapter_data(pinned))
        else:
            model = _choice(model, data)
    if cfg["enabled"]:
        if data["route"] not in ("auto", "cli") or {
            "review",
            "subagent",
            "steps",
            "cli",
            "read",
            "verify",
            "finish",
        }.intersection(p["disabled"]):
            raise Block("Рецензент недоступен для этого режима или политики")
        if "models" in p["disabled"] and model not in ("inherit", {}):
            raise Block("Управление моделями отключено локальной политикой")
    return dict(enabled=cfg["enabled"], model=model, rounds=cfg.get("rounds", 3))


def chosen(t, role="primary"):
    config = t.get("models", {})
    if role == "reviewer":
        choice = t["reviewer"]["model"]
        if choice != "inherit":
            return choice
    if role == "delegate" and config.get("delegate", "inherit") != "inherit":
        return config["delegate"]
    return config.get("primary", {})


@contextmanager
def diagnostic(*, author=False):
    try:
        yield
    except Failure as exc:
        code = exc.error["code"]
        if code == "login_required":
            raise Login("Войдите в GigaCode и повторите запрос.") from None
        if code == "action_denied":
            raise Block(
                "Запрошено действие в текстовом сеансе. Запрос отклонён."
            ) from None
        if code == "model_not_found":
            raise Block(
                "Модель недоступна. Обновите список моделей GigaCode."
            ) from None
        if code == "cli_incompatible":
            raise Block(
                "CLI не поддерживает управление моделями. Используйте настройки GigaCode."
            ) from None
        raise Block(
            "GigaCode не подтвердил модель или нарушил протокол сеанса."
        ) from None
    except Retry:
        if author:
            raise LostReply("Истекло время сеанса с выбранной моделью GigaCode.") from None
        raise Block("Истекло время сеанса с выбранной моделью GigaCode.") from None


class ManagedReply:
    """Observe only a refusal immediately after the validated stream greeting."""

    def __init__(self, child, sid, model):
        self.child, self.sid, self.model, self.events = child, sid, model, 0

    def send(self, *args, **kw):
        return self.child.send(*args, **kw)

    def read(self, *args):
        import json

        from .agent_protocol import unique
        from .runner import QuotaRejected

        line = self.child.read(*args)
        self.events += 1
        if self.events <= 2 and line:
            try:
                event = json.loads(line, object_pairs_hook=unique)
            except (ValueError, RecursionError):
                return line  # The session parser rejects malformed frames.
            if self.events == 2 and giga.quota_refusal(event, self.sid, self.model):
                raise QuotaRejected()
        return line


class MonitoredSession(Session):
    """Observe the handshake without changing the independent text API."""

    def control(self, kind, **params):
        answer = super().control(kind, **params)
        if kind == "initialize":
            self.handshake = answer
        return answer


def connect(child, cwd, deadline, check, config, previous=None):
    """Select only in the process that will consume this prompt."""
    session = MonitoredSession(child, cwd, deadline, check)
    sid = giga._session_id(session.sid)
    if previous and sid != previous:
        raise Block("GigaCode открыл другой диалог при выборе модели")
    session.select(config["id"])
    if "effort" in config and not session.set_effort(config["effort"]):
        raise Block(
            "Выбранный reasoning недоступен. Выберите штатный уровень GigaCode."
        )
    return session


def _args(argv):
    args = [
        *argv,
        *giga.FLAGS,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--include-partial-messages",
    ]
    for tool in giga.EXCLUDED:
        args.extend(["--exclude-tools", tool])
    return args


def _env():
    from .providers import environment

    return environment()


def catalog(app):
    if not app.catalog_lock.acquire(blocking=False):
        raise Block("Каталог уже загружается")
    try:
        p, version = policy(app.home)
        if route_disabled(p, "cli") or {"models", "steps"}.intersection(p["disabled"]):
            raise Block("Политика отключила управление моделями")
        argv = app.agent()

        def guard():
            app.authorize()
            if app.shutdown.is_set() or policy(app.home)[1] != version:
                raise Block("Загрузка каталога остановлена. Проверьте права.")

        guard()
        with diagnostic(), tempfile.TemporaryDirectory(prefix="aw-models-") as cwd:
            with Child(_args(argv), cwd, _env()) as child:
                session = Session(
                    child, cwd, time.monotonic() + min(90, p["turnSeconds"]), guard
                )
                models = session.catalog()["data"]
                guard()
                return {
                    "models": [
                        dict(id=clean(m["id"], 512), efforts=m["reasoning_efforts"])
                        for m in models
                    ]
                }
    finally:
        app.catalog_lock.release()


@contextmanager
def review_workspace():
    directory = tempfile.TemporaryDirectory(prefix="stolz-review-")
    try:
        yield directory.name
    finally:
        # Windows can briefly retain the CLI's current directory after the process
        # and its job have exited. Only retry cleanup, never the model request.
        for delay in (0.025, 0.05, 0.1, 0.2, 0.4, None):
            try:
                directory.cleanup()
                break
            except OSError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (
                    5,
                    32,
                    33,
                    145,
                ):
                    raise
                time.sleep(delay)


def read_only(argv, config, prompt, check, timeout, claim):
    """One tool-free evaluation in its own directory, never continuing any session."""
    check()
    deadline = time.monotonic() + timeout
    with (
        diagnostic(),
        review_workspace() as cwd,
        Child(_args(argv), cwd, _env()) as child,
    ):
        session = (
            connect(child, cwd, deadline, check, config)
            if config
            else Session(child, cwd, deadline, check, client_default=True)
        )
        claim(giga._session_id(session.sid))
        reply, _ = session.respond(config.get("id"), prompt, lambda _: None)
        check()
        return reply, dict(config, id=clean(session.reported_model, 512))


def controlled(
    t, role, argv, cwd, prompt, check, timeout, previous=None, before_send=lambda: None
):
    """Explicit selections use a tool-free stream session. Legacy defaults stay on JSON."""
    config = chosen(t, role)
    if not config:
        raise Block("Не выбрана модель для управляемого сеанса")
    args = _args(argv)
    if previous:
        args.extend(["--resume", giga._session_id(previous)])
    check()
    deadline = time.monotonic() + timeout
    with diagnostic(author=True), Child(args, cwd, _env()) as child:
        session = connect(child, cwd, deadline, check, config, previous)
        before_send()
        session.child = ManagedReply(child, session.sid, config["id"])
        reply, _ = session.respond(config["id"], prompt, lambda _: None)
        check()
        t.setdefault("appliedModels", {})[role] = config
        from . import window

        hello = session.handshake
        caps = window.capabilities(
            t,
            hello,
            "stream-json",
            role=role,
            version=t.get("cliVersion"),
            disabled=t.get("disabledExtensions", []),
        )
        if role == "primary" and t["route"] == "cli" and caps["usage"]:
            try:
                session.deadline = min(session.deadline, time.monotonic() + 0.6)
                sample = session.control("get_context_usage")
                if not t.get("session"):
                    t["pendingWindow"] = dict(
                        sample={
                            k: sample.get(k)
                            for k in (
                                "modelName",
                                "totalTokens",
                                "contextWindowSize",
                                "isEstimated",
                                "subtype",
                            )
                        },
                        model=config["id"],
                    )
                    if isinstance(sample.get("breakdown"), dict):
                        t["pendingWindow"]["sample"]["breakdown"] = {
                            k: v
                            for k, v in sample["breakdown"].items()
                            if k in ("freeSpace", "autocompactBuffer", "thresholds")
                        }
                else:
                    window.measure(t, sample, sid=session.sid, model=config["id"])
            except (Failure, Retry, OSError, Block):
                check()
                window.missing(t, "unavailable")
        return session.sid, reply


def confirm_native(t, event, *, initial=False):
    """Reject model substitutions before granting any further native tool."""
    config = chosen(t)
    if initial:
        name = event.get("model")
        if config and name != config["id"]:
            raise Block("GigaCode не подтвердил выбранную модель исполнителя")
        if name:
            t.setdefault("appliedModels", {})["primary"] = dict(
                config, id=clean(name, 512)
            )
    if not config:
        return
    for part in (event, event.get("message"), event.get("event"), event.get("request")):
        if not isinstance(part, dict):
            continue
        for envelope in (part, part.get("message")):
            if (
                isinstance(envelope, dict)
                and envelope.get("model", config["id"]) != config["id"]
            ):
                raise Block("GigaCode сменил модель. Дальнейшие действия остановлены.")
