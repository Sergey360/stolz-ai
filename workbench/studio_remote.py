"""Asynchronous video. One durable transition per worker, never a worker waiting for a model."""

import time

from . import api_transport as transport, initiative_queue, materials as mat, scenario_calls as calls
from . import scenario_store as repo, studio_actions as ops, studio_exchange as exchange
from . import studio_files, studio_media as media, studio_protocol as protocol
from .paths import Block, clean

INTERVAL = 5
LIFETIME = 1800
MAX_POLLS = 240
MAX_GET = 4
ACTIVE = ("remote", "polling", "remotePaused")
EXPIRED = "Срок получения истёк. Сверьте заказ у поставщика. Повторный заказ не отправлен."
PAUSED = "Видеозаказ приостановлен. Можно проверить только этот заказ."
REVIEW = "Сверьте заказ, расход и внешнюю копию у поставщика. Автоматический повтор отключён."
STOPPED = "Местная работа остановлена. Сверьте итог и возможный расход у поставщика."
BUSY = "Дождитесь окончания операции с видеозаказом."
BAD = "Не удалось подтвердить номер, модель или состояние видеозаказа."


def entry(run):
    return run["attempts"][-1]


def receipt(run):
    return entry(run)["remote"]


def initial(stage):
    now = time.time()
    return dict(stage=stage, created=now, until=now + LIFETIME, next=now, polls=0, failures=0,
                downloads=0, upload="pending" if stage == "upload" else "none", generation="none",
                deletion="none", cancel="none", retrieval="none", expense="held")


def sending(job):
    stage = job["stage"]
    job["inflight"] = stage
    if stage == "status":
        job["polls"] += 1
        return
    field = dict(upload="upload", order="generation", remove="deletion",
                 download="retrieval", cancel="cancel")[stage]
    if stage == "download":
        job["downloads"] += 1
    elif job[field] not in ("none", "pending"):
        raise Block(repo.CHANGED)
    job[field] = "sending"


def can_continue(job):
    now = time.time()
    if not job["created"] <= now < job["until"]:
        return False
    if job["stage"] == "status" and job["polls"] >= MAX_POLLS and not job.get("inflight"):
        return False
    return job["stage"] != "download" or job["downloads"] < MAX_GET or job.get("inflight") == "download"


def uncertain(run, message=REVIEW):
    item, job = entry(run), receipt(run)
    phase = job.pop("inflight", None)
    if phase in ("upload", "order", "cancel", "remove", "download"):
        job[dict(upload="upload", order="generation", remove="deletion",
                 download="retrieval", cancel="cancel")[phase]] = "unknown"
    run.update(state="unknown", reason=message, pause=False)
    item.update(state="unknown", finished=time.time())


def pause(run, message=PAUSED):
    job = receipt(run)
    if job.get("stop") or job.get("inflight") in ("upload", "order", "cancel", "remove"):
        uncertain(run, STOPPED if job.get("stop") else REVIEW)
    elif not can_continue(job):
        uncertain(run, EXPIRED)
    else:
        if job.pop("inflight", None) == "download":
            job["retrieval"] = "interrupted"
        run.update(state="remotePaused", reason=message, pause=False)
        entry(run)["state"] = "remotePaused"


def defer(run, stage, *, delay=0):
    job = receipt(run)
    job.pop("inflight", None)
    job.update(stage=stage, next=time.time()+delay)
    if entry(run).get("superseded") or job.get("stop") and stage != "cancel":
        uncertain(run, STOPPED)
    elif run["pause"] or not can_continue(job):
        pause(run)
    else:
        run.update(state="remote", reason="", pause=False)
        entry(run)["state"] = "remote"


def control(app, run, data):
    """Stop never means DELETE. Remote cancellation has a separate explicit confirmation."""
    stage, action = run["state"], data["action"]
    job = receipt(run)
    if action == "pause" and stage in ("remote", "polling", "sending") and not job.get("stop"):
        if stage == "remote":
            pause(run)
        else:
            run["pause"] = True
    elif action == "continueRemote" and stage == "remotePaused" and data.get("confirmed") is True:
        verify(app, run)
        defer(run, job["stage"])
    elif action == "cancelRemote" and stage in ("remote", "remotePaused") and data.get("confirmed") is True:
        if (job["cancel"] != "none" or not job.get("jobId") or job["stage"] != "status"
                or not entry(run)["assignment"].get("videoCancel") or job.get("stop")):
            raise Block(repo.CHANGED)
        verify(app, run)
        job.update(stop=True, cancel="pending")
        defer(run, "cancel")
    elif action == "stop" and data.get("confirmed") is True and not job.get("stop"):
        job["stop"] = entry(run)["superseded"] = True
        if stage in ("polling", "sending"):
            run["pause"] = True
        else:
            uncertain(run, STOPPED)
    else:
        raise Block(repo.CHANGED)


def verify(app, run):
    job, item = receipt(run), entry(run)
    if not can_continue(job):
        raise Block(EXPIRED)
    task, limits, row, assignment, uses = calls.ready(app, run, require_budget=False)
    if (item.get("superseded") or job.get("stop") and job["stage"] != "cancel"
            or assignment != item["assignment"] or uses != item["uses"]):
        raise Block(calls.MISMATCH)
    if task:
        if task.get("studioReservation") != run["id"]:
            raise Block(calls.MISMATCH)
        initiative_queue.auxiliary(app, task, reservation=run["id"])
    if job["stage"] not in ("cancel", "remove", "status"):
        exchange.check_space(app, run, row)
    return row, limits, assignment


def recover(app, run):
    """A crash during either POST is not proof the provider never saw it."""
    pause(run)
    repo.save(app, run)


def failed(app, run, error):
    job = receipt(run)
    stage, code = job["stage"], getattr(error, "code", "")
    if stage in ("status", "download") and code == "expired":
        uncertain(run, EXPIRED)
    elif (stage == "status" and code in ("network", "quota", "server") and job["failures"] < 3
          and not run["pause"] and not job.get("stop") and can_continue(job)):
        job["failures"] += 1
        defer(run, "status", delay=INTERVAL*2**job["failures"])
    else:
        pause(run, str(error) if isinstance(error, Block) else PAUSED)
    repo.save(app, run)


def order(model, options, prompt, file_id=None):
    text = clean(prompt, 32000)
    if options["sound"] != "optional":
        text += "\nAudio track: " + options["sound"]
    body = dict(model=model, size="1280x720", prompt=text, seconds=str(options["seconds"]))
    if file_id is not None:
        body.update(input_reference=dict(file_id=file_id))
    return dict(protocol="order", body=body)


def request(app, run, row, item, stage):
    a = item["assignment"]
    if stage in ("upload", "order"):
        material = protocol.selected(app, run, row, item)
        if stage == "upload":
            return dict(protocol="upload", **protocol.multipart(
                {"purpose": "vision"}, material["meta"], material["binary"], name="stolz-" + item["id"]))
        return order(a["model"]["id"], row["options"], material["prompt"],
                     item.get("remote", {}).get("fileId"))
    job = item["remote"]
    return dict(protocol=stage, body={} if stage == "cancel" else None,
                resource=job["fileId" if stage == "remove" else "jobId"])


def remote_id(result):
    key = result.get("id")
    if (not isinstance(key, str) or not transport.REMOTE_ID.fullmatch(key)
            or key.startswith(("sk-", "glpat-", "ghp-"))):
        raise Block(BAD)
    return key


def unique(db, a, key, value):
    """A provider cannot reuse a receipt for a different order with the same account."""
    if db.execute(
        "SELECT 1 FROM scenario_runs s,json_each(s.body,'$.attempts') e "
        "WHERE json_extract(e.value,'$.assignment.authRef')=? AND json_extract(e.value,?)=? LIMIT 1",
        (a["authRef"], "$.remote." + key, value),
    ).fetchone():
        raise Block(BAD)


def received(app, run, row, result, usage):
    job, item = receipt(run), entry(run)
    a, stage = item["assignment"], job["stage"]
    if stage == "upload":
        key = remote_id(result)
        meta, = (run["materials"][v] for v in item["uses"].values() if run["materials"][v]["type"] == "image")
        ext = "png" if meta["mime"] == "image/png" else "jpg"
        if (result.get("object") != "file" or result.get("purpose") != "vision"
                or result.get("filename") != "stolz-" + item["id"] + "." + ext
                or result.get("bytes") != meta["size"] or not key.startswith(("file-", "file_"))):
            raise Block(BAD)
        unique(app.store.db, a, "fileId", key)
        job.update(fileId=key, upload="received", uploaded=time.time(), deletion="pending")
        defer(run, "order")
    elif stage == "remove":
        if remote_id(result) != job["fileId"] or result.get("deleted") is not True:
            raise Block(BAD)
        job["deletion"] = "deleted"
        defer(run, "download")
    else:
        key, status = remote_id(result), result.get("status")
        if (result.get("object", "video") != "video" or result.get("model") != a["model"]["id"]
                or str(result.get("seconds", row["options"]["seconds"])) != str(row["options"]["seconds"])
                or result.get("size", "1280x720") != "1280x720"
                or stage != "order" and job["jobId"] != key
                or status not in ("queued", "in_progress", "completed", "failed", "cancelled", "canceled")):
            raise Block(BAD)
        if stage == "order":
            unique(app.store.db, a, "jobId", key)
            job.update(jobId=key, ordered=time.time())
            if usage:
                item["actual"] = {"usage": usage}
        expires = result.get("expires_at")
        if expires is not None:
            if type(expires) is not int or expires <= 0:
                raise Block(BAD)
            job["until"] = min(job["until"], expires)
        job.update(generation=status, checked=time.time(), failures=0)
        if stage == "cancel":
            job.pop("inflight", None)
            if status in ("cancelled", "canceled"):
                job.update(cancel="cancelled", expense="spent")
                item.update(state="discarded", finished=time.time())
                run.update(state="stopped", reason="", pause=False)
            else:
                job["cancel"] = "unconfirmed"
                uncertain(run, STOPPED)
        elif status == "completed":
            defer(run, "remove" if job.get("fileId") else "download")
        elif status in ("queued", "in_progress"):
            defer(run, "status", delay=INTERVAL)
        else:
            job.pop("inflight", None)
            uncertain(run)
    repo.save(app, run)


def transfer(app, run, row, item, limits, *, claim=None):
    first = claim is not None
    a, token = item["assignment"], calls.PREFIX + item["id"]
    job = initial("upload" if row["operation"] == ops.FRAME else "order") if first else item["remote"]
    stage = job["stage"]
    with app.store.mutex:
        args = request(app, run, row, item, stage)
        exchange.permit(app, a, args["body"])
        call = app.api_steps.reserve(token, a["profile"])

    def current():
        fresh = repo.read(app.store.db, run["id"])
        if fresh["state"] != ("sending" if first else "polling") or entry(fresh)["id"] != item["id"]:
            raise Block(repo.CHANGED)
        return fresh

    def authorize():
        with app.store.mutex:
            key = exchange.permit(app, a, args["body"])
            if first:
                sending(job)
                claim(None, job)
            else:
                fresh = current()
                verify(app, fresh)
                if fresh["pause"] or receipt(fresh)["stage"] != stage or receipt(fresh).get("inflight"):
                    raise Block(PAUSED)
                sending(receipt(fresh))
                repo.save(app, fresh)
            return key

    sink = None
    try:
        if stage == "download":
            sink = media.Spool(app.store.home, media.MAX_VIDEO)
        result = call.request(a["recipient"], **args, authorize=authorize, seconds=limits["turnSeconds"], sink=sink)
        if stage == "download":
            value = mat.binary("video", "clip.mp4", sink)
            ops.output_check(row, value)
        with app.store.mutex:
            fresh = current()
            if stage != "download":
                # Keep the ack even when revoked in flight. verify() is mandatory
                # again before the next request, including cleanup and retrieval.
                received(app, fresh, row, result, call.usage)
                return
            verify(app, fresh)
            if fresh["pause"]:
                raise Block(PAUSED)
            studio_files.safe(app, value)
            job = receipt(fresh)
            job.pop("inflight", None)
            job.update(retrieval="received", expense="spent", retrieved=time.time())
            actual = dict(entry(fresh).get("actual", {}), id=a["model"]["id"])
            calls.accept_reply(app, fresh, row, entry(fresh), value, actual)
    finally:
        if sink is not None:
            sink.close()
        with app.store.mutex:
            app.api_steps.calls.pop(token, None)


def start(app, run, row, item, limits, claim):
    transfer(app, run, row, item, limits, claim=claim)


def prepare(app, run):
    row, limits, _ = verify(app, run)
    item = entry(run)
    run["state"] = item["state"] = "polling"
    repo.save(app, run)
    return row, item, limits
