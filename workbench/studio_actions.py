"""Versioned contracts for Studio. Capabilities belong to one direction, not to a provider name."""

import json
import math
import re
import time

from .paths import Block

VERSION = 12
ADAPTER = 1
TTL = 7 * 86400
TEXT = "text.compose@1"
VISION = "image.describe@1"
IMAGE = "image.create@1"
ASR = "audio.transcribe@1"
TTS = "speech.synthesize@1"
EFFECT = "audio.effect@1"
OCR = "document.extract@1"
WATCH = "video.describe@1"
MOVIE = "video.create@1"
FRAME = "video.animate@1"
LONG = (MOVIE, FRAME)
MEDIA = ("audio", "video")
# (required single binary input or None, output, compatible profile protocols).
ACTIONS = {
    VISION: ("image", "text", ("chat", "responses")),
    IMAGE: (None, "image", ("chat", "responses")),
    ASR: ("audio", "text", ("chat", "responses")),
    TTS: (None, "audio", ("chat", "responses")),
    EFFECT: (None, "audio", ("effects",)),
    OCR: ("image", "json", ("chat",)),
    WATCH: ("video", "text", ("chat",)),
    MOVIE: (None, "video", ("chat", "responses")),
    FRAME: ("image", "video", ("chat", "responses")),
}
NEW = tuple(k for k in ACTIONS if k not in (VISION, IMAGE))
LEGACY = {VISION: "vision", IMAGE: "generate"}
FIELDS = ("text", "number", "boolean")
MISSING = "Выберите подключение с проверенным действием для этой модели."
INVALID = "Проверьте параметры выбранного действия."
INPUT = "Проверьте количество, тип и размер входов этого действия."
BAD_FIELDS = "Поля результата не соответствуют схеме."
NEED_VIDEO = "Для проверки MP4 укажите доверенный FFmpeg в STOLZ_FFMPEG."


def options(action, values):
    """Only contracts and bounded scalar parameters. No paths, provider settings, URLs or templates."""
    if not isinstance(values, dict):
        raise Block(INVALID)
    normalized = {}
    if action in (ASR, OCR):
        lang = values.get("language", "ru")
        if not isinstance(lang, str) or not re.fullmatch("[a-z]{2}", lang):
            raise Block(INVALID)
        normalized["language"] = lang
    if action == ASR:
        timestamps = values.get("timestamps", False)
        if type(timestamps) is not bool:
            raise Block(INVALID)
        normalized["timestamps"] = timestamps
    if action == TTS:
        voice = values.get("voice", "alloy")
        if not isinstance(voice, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,48}", voice):
            raise Block(INVALID)
        normalized["voice"] = voice
    if action == EFFECT or action in LONG:
        seconds = values.get("seconds", 2 if action == EFFECT else 4)
        if type(seconds) is not int or seconds not in (range(1, 23) if action == EFFECT else (4, 8, 12)):
            raise Block(INVALID)
        normalized["seconds"] = seconds
    if action in LONG or action == WATCH:
        sound = values.get("sound", "optional")
        if sound not in ("required", "silent", "optional"):
            raise Block(INVALID)
        normalized["sound"] = sound
    if action == OCR:
        fields = values.get("fields", {})
        if not isinstance(fields, dict) or len(fields) > 16:
            raise Block(INVALID)
        for key, typ in fields.items():
            if (not re.fullmatch("[A-Za-z][A-Za-z0-9_]{0,39}", key)
                    or key in ("constructor", "prototype", "toString", "valueOf") or typ not in FIELDS):
                raise Block(INVALID)
        normalized["fields"] = fields.copy()
    if values.keys() - normalized.keys():
        raise Block(INVALID)
    return normalized


def configure(row, raw):
    action = raw.get("operation")
    if action is None and "options" not in raw and "operation" not in raw:
        return
    if not isinstance(action, str) or action not in ACTIONS or row["mode"] not in ("manual", "api"):
        raise Block(INVALID)
    if row["type"] != ACTIONS[action][1]:
        raise Block(INVALID)
    row.update(operation=action, options=options(action, raw.get("options", {})))


def validate_profile(protocol, actions, model):
    if (not isinstance(actions, list) or len(actions) > len(NEW)
            or any(not isinstance(a, str) or a not in NEW or protocol not in ACTIONS[a][2] for a in actions)
            or len(set(actions)) != len(actions) or actions and not model):
        raise Block(INVALID)
    return sorted(actions)


def issues(row, sources):
    action = row.get("operation")
    if action:
        binary, output, _ = ACTIONS[action]
        actual = [r["type"] for r in sources if r["type"] not in ("text", "json", "patch", "evidence")]
        if (row["type"] != output or actual != ([binary] if binary else [])
                or action == OCR and not row["options"]["fields"]):
            return [dict(step=row["id"], code="actionInput", reason=INPUT if action != OCR else BAD_FIELDS)]
        return []
    if (row["mode"] != "manual" and row.get("tool") != "bundle"
            and (row["type"] in MEDIA or any(r["type"] in MEDIA for r in sources))):
        return [dict(step=row["id"], code="actionInput", reason=INPUT)]
    return None


def check_tracks(meta, opts):
    required = opts.get("sound", "optional")
    if (required == "required" and not meta.get("sound") or required == "silent" and meta.get("sound")):
        raise Block("Видеофайл не соответствует условию о звуковой дорожке.")


def input_check(row, inputs):
    action = row.get("operation")
    if action == WATCH:
        for meta in inputs:
            if meta["type"] == "video":
                check_tracks(meta, row["options"])
    if action == FRAME:
        for meta in inputs:
            if meta["type"] == "image" and (meta["width"], meta["height"]) != (1280, 720):
                raise Block("Начальный кадр должен быть размером 1280 × 720.")


def output_check(row, value):
    """Manual replacements pass exactly the same validation as model results."""
    action = row.get("operation")
    if not action:
        return
    if value.meta["type"] != ACTIONS[action][1]:
        raise Block(INVALID)
    opts = row["options"]
    if action == ASR and opts["timestamps"]:
        last = 0
        for line in value.data.decode("utf-8").splitlines():
            match = re.fullmatch(r"\[(\d{1,3}\.\d{3})–(\d{1,3}\.\d{3})\] \S.*", line)
            if not match or not last <= float(match[1]) < float(match[2]) <= 180:
                raise Block("Для расшифровки нужны отметки вида [0.000–1.500] и текст каждого фрагмента.")
            last = float(match[2])
    if action == OCR:
        obj = json.loads(value.data)
        fields = opts["fields"]
        if not fields or not isinstance(obj, dict) or obj.keys() != fields.keys():
            raise Block(BAD_FIELDS)
        for key, kind in fields.items():
            v = obj[key]
            if not (kind == "text" and isinstance(v, str) and v.strip()
                    or kind == "number" and (type(v) is int or type(v) is float and math.isfinite(v))
                    or kind == "boolean" and type(v) is bool):
                raise Block(BAD_FIELDS)
    if action == EFFECT or action in LONG:
        if abs(value.meta["durationMs"] - opts["seconds"] * 1000) > 100:
            raise Block("Длительность результата отличается от выбранной.")
    if action in LONG:
        check_tracks(value.meta, opts)
        if (value.meta["width"], value.meta["height"]) != (1280, 720):
            raise Block("Ожидается видео размером 1280 × 720.")


def available(row, profile, model, proof):
    action = row.get("operation")
    if not action:
        if profile["protocol"] == "effects":
            raise Block(MISSING)
        return
    if model.get("id") != profile["model"] or profile["protocol"] not in ACTIONS[action][2]:
        raise Block(MISSING)
    if action in LEGACY:
        if LEGACY[action] not in profile.get("features", []):
            raise Block(MISSING)
    elif action not in profile.get("actions", []) or not proof:
        raise Block(MISSING)
    elif model.get("effort"):
        raise Block("Для этого действия выберите штатный режим модели.")


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS studio_proofs(
        profile TEXT, revision INTEGER, action TEXT, generation TEXT, version INTEGER, observed REAL,
        PRIMARY KEY(profile, action))""")


def proof(db, profile, action, generation):
    row = db.execute("SELECT observed FROM studio_proofs WHERE profile=? AND revision=? AND action=? AND "
                     "generation=? AND version=?", (profile["id"], profile["revision"], action,
                                                   generation, ADAPTER)).fetchone()
    if row and 0 <= time.time() - row[0] < TTL:
        return dict(observed=row[0], expires=row[0] + TTL, version=ADAPTER)


def confirm(db, profile, action, generation):
    db.execute("INSERT OR REPLACE INTO studio_proofs VALUES(?,?,?,?,?,?)",
               (profile["id"], profile["revision"], action, generation, ADAPTER, time.time()))
