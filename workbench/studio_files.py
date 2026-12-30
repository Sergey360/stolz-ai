"""Local owner uploads. Incomplete bytes never enter the profile or a model request."""

import base64
import time
import uuid

from . import materials as mat, studio_actions as ops, studio_media as media
from .paths import Block

CHUNK = 384 * 1024
MEMORY = 48 * 1024 * 1024
TTL = 30 * 60
EXPIRED = "Промежуточная загрузка недоступна. Выберите файл ещё раз."
FULL = "Закончите предыдущие загрузки. Лимит временных файлов составляет 48 МиБ."


def discard(app, token):
    item = app.staging.get(token)
    if item and item.get("checking"):
        item["discard"] = True
        return
    app.staging.pop(token, None)
    if item and item.get("stream") is not None:
        item["stream"].close()


def expire(app, *, all_files=False):
    now = time.monotonic()
    for key, entry in tuple(app.staging.items()):
        if all_files or entry["expires"] <= now:
            discard(app, key)


def safe(app, value):
    profiles = app.api_steps.profiles
    if isinstance(value.data, media.Spool):
        tail = b""
        for chunk in value.data.chunks():
            if profiles.contains_key(tail + chunk):
                raise Block(mat.SECRET)
            tail = (tail + chunk)[-2048:]
    elif profiles.contains_key(value.data):
        raise Block(mat.SECRET)
    if profiles.contains_key(value.meta):
        raise Block(mat.SECRET)


def upload(app, data):
    """Do not hold the service lock while decoding a user-provided clip."""
    from . import blueprints

    with app.store.mutex:
        app.authorize()
        blueprints.authority(app, None)
        result = part(app, data, defer_video=True)
        if isinstance(result, dict):
            return result
        token, entry = result
        if getattr(app, "decoding", False):
            discard(app, token)
            raise Block("Дождитесь проверки предыдущего видео.")
        entry["checking"] = app.decoding = True
    try:
        value = mat.binary("video", entry["name"], entry["stream"])
        with app.store.mutex:
            app.authorize()
            blueprints.authority(app, None)
            if entry.get("discard") or entry["expires"] <= time.monotonic() or app.shutdown.is_set():
                raise Block(EXPIRED)
            safe(app, value)
            entry["value"] = value
            return dict(upload=token, offset=entry["size"], size=entry["size"], complete=True, **value.meta)
    finally:
        with app.store.mutex:
            entry["checking"] = app.decoding = False
            if entry.get("discard") or "value" not in entry:
                discard(app, token)


def part(app, data, *, defer_video=False):
    expire(app)
    try:
        block = base64.b64decode(data["chunk"], validate=True)
    except (TypeError, ValueError, KeyError):
        raise Block(mat.INVALID) from None
    if not 0 < len(block) <= CHUNK or type(data.get("offset")) is not int:
        raise Block(mat.INVALID)
    token = data.get("upload")
    if token is None:
        size = data.get("size")
        if type(size) is not int or not 0 < size <= mat.MAX_FILE:
            raise Block(mat.LIMIT)
        if data.get("type") not in mat.BINARY or data["offset"] != 0 or len(block) > size:
            raise Block(mat.INVALID)
        if len(app.staging) >= 96 or size + sum(row["size"] for row in app.staging.values()) > MEMORY:
            raise Block(FULL)
        token = uuid.uuid4().hex
        name = mat.filename(data["name"])
        stream = None
        if data["type"] == "video":
            media.trusted_decoder(app)
        if data["type"] in ops.MEDIA:
            media.quota(app, size)
            stream = media.Spool(app.store.home, size)
        app.staging[token] = dict(size=size, name=name, type=data["type"], stream=stream,
                                  expires=time.monotonic() + TTL, raw=stream if stream is not None else bytearray())
    entry = app.staging.get(token)
    if entry is None:
        raise Block(EXPIRED)
    raw = entry.get("raw")
    if raw is None or len(raw) != data["offset"] or len(raw) + len(block) > entry["size"]:
        raise Block(mat.INVALID)
    try:
        if isinstance(raw, media.Spool):
            raw.append(block)
        else:
            raw.extend(block)
    except Exception:
        discard(app, token)
        raise
    entry["expires"] = time.monotonic() + TTL
    if len(raw) != entry["size"]:
        return dict(upload=token, offset=len(raw), complete=False)
    if defer_video and entry["type"] == "video":
        entry.pop("raw")
        return token, entry
    try:
        value = mat.binary(entry["type"], entry["name"], raw if isinstance(raw, media.Spool) else bytes(raw))
        safe(app, value)
    except Exception:
        discard(app, token)
        raise
    entry.pop("raw")
    entry["value"] = value
    return dict(upload=token, offset=len(raw), size=len(raw), complete=True, **value.meta)


def staged(app, token):
    expire(app)
    if not isinstance(token, str) or token not in app.staging:
        raise Block(EXPIRED)
    item = app.staging[token].get("value")
    if not item:
        raise Block(mat.INVALID)
    return item


def owner_value(app, kind, value):
    if kind in mat.BINARY:
        if not isinstance(value, dict) or set(value) != {"upload"}:
            raise Block(mat.INVALID)
        item = staged(app, value["upload"])
        if item.meta["type"] != kind:
            raise Block(mat.INVALID)
    else:
        item = mat.written(kind, value)
    safe(app, item)
    return item


def release(app, values):
    for value in values:
        if isinstance(value, dict) and isinstance(value.get("upload"), str):
            discard(app, value["upload"])


def payload(db, run, data):
    """Fetch one immutable local value. A file is transport data, never a browser navigation."""
    ref = data["ref"]
    item = run["materials"].get(ref)
    if not item:
        raise Block(EXPIRED)
    row = db.execute("SELECT rowid, length(payload) FROM scenario_materials WHERE run=? AND ref=?",
                     (run["id"], ref)).fetchone()
    if not row or row[1] != item["size"]:
        raise Block(EXPIRED)
    with db.blobopen("scenario_materials", "payload", row[0], readonly=True) as blob:
        if item["type"] in mat.TEXT_TYPES:
            return dict(text=blob.read().decode())
        offset = data.get("offset", 0)
        if type(offset) is not int or not 0 <= offset < len(blob):
            raise Block(mat.INVALID)
        blob.seek(offset)
        chunk = blob.read(CHUNK)
        return dict(chunk=base64.b64encode(chunk).decode("ascii"), offset=blob.tell(), size=len(blob))
