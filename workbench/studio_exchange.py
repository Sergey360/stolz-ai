"""Short specialist steps. A local validation failure is distinct from a lost reply."""

from . import api_transport, materials as mat, scenario_store as repo, studio_actions as ops
from . import studio_media as media, studio_protocol as protocol
from .paths import Block

FAILED = "Поставщик не вернул подходящий результат. Проверьте формат и ограничения модели."


def check_space(app, run, row):
    action = row.get("operation")
    if action in (*ops.LONG, ops.WATCH):
        media.trusted_decoder(app)
    if row["type"] not in ops.MEDIA:
        return 0
    size = media.MAX_VIDEO if row["type"] == "video" else media.MAX_AUDIO
    if sum(meta["size"] for meta in run["materials"].values()) + size > mat.MAX_RUN:
        raise Block(media.NO_SPACE)
    media.quota(app, size, exclude=run.get("id"))
    return size


def permit(app, assignment, body):
    profiles = app.api_steps.profiles
    cfg = profiles.get(assignment["profile"], assignment["profileRevision"])
    if (cfg["base"] != assignment["recipient"] or cfg["model"] != assignment["model"]["id"]
            or profiles.generation(cfg) != assignment["authRef"]):
        raise Block(ops.MISSING)
    if body is not None and profiles.contains_key(body):
        raise Block(mat.SECRET)
    return profiles.credential(cfg)


def invoke(app, run, row, item, limits, current, claim):
    from . import scenario_calls as calls

    a, token, action = item["assignment"], calls.PREFIX + item["id"], row["operation"]
    with app.store.mutex:
        inputs = protocol.selected(app, run, row, item)
        args = protocol.request(action, a["model"]["id"], row["options"], inputs)
        permit(app, a, args["body"])
        call = app.api_steps.reserve(token, a["profile"])

    def authorize():
        with app.store.mutex:
            key = permit(app, a, args["body"])
            claim(None)
            return key

    sink = None
    try:
        if row["type"] == "audio":
            sink = media.Spool(app.store.home, media.MAX_AUDIO)
            if action == ops.EFFECT:
                sink.append(media.wav_header(0))
        actual, failure = {}, None
        try:
            result = call.request(a["recipient"], **args, authorize=authorize, seconds=limits["turnSeconds"], sink=sink)
            value, actual = protocol.decode(row, a["model"]["id"], result, call.usage, inputs, sink)
        except api_transport.Refused as exc:
            if exc.code in ("network", "server"):
                raise Block(repo.UNCLEAR) from None
            failure = FAILED + " (" + exc.code + ")"
        except Block as exc:
            failure = str(exc)
        with app.store.mutex:
            fresh = current()
            if fresh["state"] != "sending":
                raise Block(failure or calls.MISMATCH)
            entry = fresh["attempts"][-1]
            if calls.discard_superseded(app, fresh, entry, actual):
                return
            if calls.ready(app, fresh, require_budget=False)[-1] != entry["uses"]:
                raise Block(calls.MISMATCH)
            if failure:
                calls.reject(app, fresh, entry, actual, failure)
            else:
                calls.accept_reply(app, fresh, row, entry, value, actual)
    finally:
        if sink is not None:
            sink.close()
        with app.store.mutex:
            app.api_steps.calls.pop(token, None)
