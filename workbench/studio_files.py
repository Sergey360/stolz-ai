"""Local owner uploads. Incomplete bytes never enter the profile or a model request."""

import base64
import time
import uuid

from . import materials as mat
from .paths import Block

CHUNK = 384 * 1024
MEMORY = 48 * 1024 * 1024
TTL = 30 * 60
EXPIRED = "Промежуточная загрузка недоступна. Выберите файл ещё раз."
FULL = "Закончите предыдущие загрузки. Лимит временных файлов составляет 48 МиБ."


def expire(app):
    now = time.monotonic()
    for key, entry in tuple(app.staging.items()):
        if entry["expires"] <= now:
            del app.staging[key]


def safe(app, value):
    profiles = app.api_steps.profiles
    if profiles.contains_key(value.data) or profiles.contains_key(value.meta):
        raise Block(mat.SECRET)


def part(app, data):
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
        app.staging[token] = dict(size=size, name=mat.filename(data["name"]), type=data["type"],
                                  expires=time.monotonic() + TTL, raw=bytearray())
    entry = app.staging.get(token)
    if entry is None:
        raise Block(EXPIRED)
    raw = entry.get("raw")
    if raw is None or len(raw) != data["offset"] or len(raw) + len(block) > entry["size"]:
        raise Block(mat.INVALID)
    raw.extend(block)
    entry["expires"] = time.monotonic() + TTL
    if len(raw) != entry["size"]:
        return dict(upload=token, offset=len(raw), complete=False)
    try:
        value = mat.binary(entry["type"], entry["name"], bytes(raw))
        safe(app, value)
    except Exception:
        del app.staging[token]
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
            app.staging.pop(value["upload"], None)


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
