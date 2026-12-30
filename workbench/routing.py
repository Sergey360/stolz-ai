"""Explicit task choices. Never let a browser supply a recipient, command, credential or grant."""

from pathlib import Path

from . import api_profiles, directories, models, providers, teams
from .giga import wire
from .paths import Block, digest
from .profile import policy

STALE = "Изменились условия передачи. Проверьте получателя и задачу заново."
BUSY = "Завершите текущий ход и сверьте незавершённые действия перед передачей."
NO_ROUTE = "Для этой задачи смена исполнителя недоступна."
INDEPENDENCE = "Для обязательных рецензий нужны разные подтверждённые получатели."
REVIEW = "Укажите хотя бы одного обязательного рецензента. Всего доступно до трёх."


def paths(t):
    return {teams.project_id(t): (t.get("feature") or {}).get("source", t["root"]),
            **directories.project_paths(t)}


def role(app, t, value, name):
    """Reuse the role contract for CLI, catalog, billing, model, quota and local policy."""
    if not isinstance(value, dict):
        raise Block(STALE)
    key = value.get("connection")
    if not isinstance(key, str) or (name == "primary" and key not in ("gigacode", *providers.EXTERNAL)):
        raise Block("Для исполнения нужен поддерживаемый CLI.")
    limits = policy(app.home)[0]
    directories.check_recipient(limits, t, key)
    if key == "api" and (not isinstance(value.get("profile"), str)
                         or type(value.get("profileRevision")) is not int):
        raise Block(STALE)
    selected = teams.resolve(app, value, name, paths(t))
    if key == "api":
        if selected["protocol"] not in ("chat", "responses", "messages"):
            raise Block("Для проверки выберите текстовую модель.")
        row = app.api_steps.profiles.get(selected["profile"], selected["profileRevision"])
        api_profiles.grant(app.home, t, row)
    if name == "primary" and key in providers.EXTERNAL and t.get("note"):
        note = Path(t["note"])
        if not any(note.is_relative_to(path) for path in paths(t).values()):
            providers.allowed(limits, key, note.parent)
    if app.api_steps.profiles.contains_key(selected):
        raise Block("Уберите ключ из параметров подключения.")
    return selected


def current(app, t, selected, name):
    if role(app, t, selected, name) != selected:
        raise Block(STALE)
    return selected


def caption(a):
    if not a:
        return None
    return teams.presentation(a)


def presentation(a):
    # The editor needs the same opaque connection stamps as the team form, never authRef.
    return {k: a[k] for k in (
        "profile", "profileRevision", "connection", "agentProfile", "model",
        "recipient", "label", "budget", "protocol"
    ) if k in a} if a else None


def author(t):
    conn = providers.connection(t)
    return dict(connection=conn.id, label=conn.label, model=models.chosen(t),
                recipient=(t.get("agentProfile") or {}).get("recipient", conn.recipient),
                **({"agentProfile": t["agentProfile"]} if t.get("agentProfile") else {}))


def same(a, b):
    return all(a.get(k) == b.get(k) for k in ("connection", "model", "agentProfile", "profile"))


def reserve(app, t, choice):
    if not choice:
        return None
    if t["route"] != "cli" or t.get("focus") or (t.get("plan") or {}).get("items"):
        raise Block("Резерв доступен в управляемом диалоге без активного плана.")
    target = role(app, t, choice, "primary")
    if same(author(t), target):
        raise Block("Для резерва выберите другое подключение или модель.")
    return target


def review_options(t):
    cfg = t.get("routing") or {}
    return cfg.get("reviews", [])


def default_review(t):
    return (t.get("routing") or {}).get("defaultReview", t.get("reviewer", {}))


def recipient_stamp(t):
    # Local drafts may outlive their tab's view. Issue a new address stamp on every handoff,
    # including a preapproved fallback. Do not expose the receipt token or session identity.
    last = (t.get("routingReceipts") or [{}])[-1].get("token")
    epoch = t.get("authorEpoch")
    return digest(wire([epoch, last])) if epoch or last else ""


def inherited_role(t):
    if not default_review(t).get("enabled"):
        return None
    return (teams.member(t, "reviewer") or (t.get("routing") or {}).get("pinnedReviewer")
            or dict(author(t), model=models.chosen(t, "reviewer")))


def has_panel(t):
    return bool(review_options(t) or (t.get("routing") or {}).get("pinnedReviewer"))


def configured(t):
    cfg = t.get("routing") or {}
    return dict(
        fallback=presentation(cfg.get("fallback")),
        reviews=[dict(required=r["required"], role=presentation(r["role"])) for r in cfg.get("reviews", [])],
        distinct=cfg.get("distinct", False),
        rounds=t.get("reviewer", {}).get("rounds", 3),
        inherited=default_review(t).get("enabled", False),
        firstReviewer=caption(inherited_role(t)),
        recipientStamp=recipient_stamp(t),
        changes=t.get("routingHistory", [])[-12:],
    )


def configure(app, t, options):
    """Preserve reviews mandated by the original assignment. Extra roles are task-local."""
    if not isinstance(options, dict) or set(options) - {"fallback", "reviews", "distinct", "rounds"}:
        raise Block(STALE)
    if t["route"] not in ("auto", "cli") or t.get("exerciseKind"):
        raise Block(NO_ROUTE)
    default = default_review(t)
    inherited = bool(default.get("enabled"))
    distinct = options.get("distinct", False)
    reviews = options.get("reviews", [])
    rounds = options.get("rounds", default.get("rounds", 3))
    if (type(distinct) is not bool or not isinstance(reviews, list)
            or len(reviews) + inherited > 3 or type(rounds) is not int or not 1 <= rounds <= 5):
        raise Block(REVIEW)
    if inherited and t.get("team") and rounds != default["rounds"]:
        raise Block("Число раундов задано в настройках команды.")
    selected = []
    for value in reviews:
        if (not isinstance(value, dict) or set(value) != {"role", "required"}
                or type(value["required"]) is not bool):
            raise Block(REVIEW)
        a = role(app, t, value["role"], "reviewer")
        selected.append(dict(role=a, required=value["required"]))
    if selected and (t["mode"] not in ("code", "agent")
                     or not inherited and not any(item["required"] for item in selected)):
        raise Block(REVIEW)
    if distinct and sum(item["required"] for item in selected) + inherited < 2:
        raise Block(INDEPENDENCE)
    t["reviewer"] = models.reviewer(dict(t, reviewer=dict(
        default, enabled=inherited or bool(selected), rounds=rounds
    )), policy(app.home)[0])
    cfg = t.setdefault("routing", {})
    cfg.update(fallback=reserve(app, t, options.get("fallback")), defaultReview=default,
               reviews=selected, distinct=distinct)
    if has_panel(t):
        panel(app, t)


def panel(app, t):
    """Derive the same group again for each version, without material from another opinion."""
    if not has_panel(t):
        return []
    members = []
    if default_review(t)["enabled"]:
        pinned = (t.get("routing") or {}).get("pinnedReviewer")
        default = teams.grant(app, t, "reviewer") or (
            current(app, t, pinned, "reviewer") if pinned else role(app, t, inherited_role(t), "reviewer")
        )
        members.append(dict(role=default, required=True, inherited=True))
    members.extend(review_options(t))
    if t["routing"].get("distinct"):
        endpoints = [recipient(item["role"]) for item in members if item["required"]]
        if None in endpoints or len(endpoints) != len(set(endpoints)):
            raise Block(INDEPENDENCE)
    return members


def recipient(a):
    """An arbitrary gateway hostname does not identify its upstream supplier."""
    from urllib.parse import urlsplit

    if a["connection"] == "codex":
        return "openai"
    if a["connection"] not in ("api", "qwen", "claude"):
        return None
    address = a.get("recipient", "").lower()
    if a["connection"] == "api":
        url = urlsplit(address)
        if url.scheme != "https" or url.path.rstrip("/") not in ("", "/v1") or url.query:
            return None
        address = url.netloc
    direct = {"api.openai.com": "openai", "api.anthropic.com": "anthropic"}
    return direct.get(address.removesuffix(":443"))


def grant_author(app, t):
    a = (t.get("routing") or {}).get("author")
    if not a:
        return
    if not same(current(app, t, a, "primary"), author(t)):
        raise Block(STALE)
    if t.get("handoff") and t["handoff"].get("scope") != scope(t):
        raise Block("Изменились права после передачи. Проверьте назначение заново.")


def scope(t):
    return digest(wire([t["root_id"], t["policy"], t["mode"], t["route"], t["write"],
                        t.get("directories", []), t.get("note_id")]))
