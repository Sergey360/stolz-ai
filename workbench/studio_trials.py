"""A user-approved synthetic example is the only way to certify a specialist operation."""

import base64
import math
import os
import struct
import subprocess
import tempfile
import time
import uuid
import zlib

from . import scenario_store as repo, studio_actions as ops, studio_files, studio_media as media
from .paths import Block, digest

LIFETIME = 120
EXPIRED = "Пример устарел. Откройте настройки и проверьте условия ещё раз."
LOCKED = "Для другого примера начните отдельную проверку подключения."
SAMPLES = {
    ops.ASR: ("Transcribe this synthetic vowel sound.", {"language": "en", "timestamps": True}),
    ops.TTS: ("Testing speech. One, two.", {"voice": "alloy"}),
    ops.EFFECT: ("A brief gentle rain shower.", {"seconds": 2}),
    ops.OCR: ("Read the two-digit number in the image as amount, in JSON. No other fields.",
              {"language": "en", "fields": {"amount": "number"}}),
    ops.WATCH: ("Name the dominant color of this short clip.", {"sound": "silent"}),
    ops.MOVIE: ("A blue circle moves slowly over a white background.", {"seconds": 4}),
    ops.FRAME: ("Pan slowly across the blue background.", {"seconds": 4}),
}


def picture(frame):
    def block(tag, raw):
        return struct.pack(">I", len(raw)) + tag + raw + struct.pack(">I", zlib.crc32(tag + raw))

    if frame:
        w, h, kind = 1280, 720, 2
        data = (b"\x00" + b"\x18\x81\xee" * w) * h
    else:
        w, h, kind = 360, 220, 0
        lines = ["10010 11111", "10010 00001", "10010 00001", "11111 11111",
                 "00010 10000", "00010 10000", "00010 11111"]
        data = b"".join((b"\0" + b"\xff"*70 + b"".join(
            (b"\0" if c == "1" else b"\xff") * 20 for c in r) + b"\xff"*70) * 20
            for r in [" "*11]*2 + lines + [" "*11]*2)
    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, kind, 0, 0, 0))
            + block(b"IDAT", zlib.compress(data)) + block(b"IEND", b""))


def vowel():
    # A synthetic open vowel, never a microphone capture or an installed voice.
    samples = []
    for i in range(16000):
        t = i / 16000
        phase = 2 * math.pi * (121 * t - 3 * t*t)
        fade = max(0, min(1, (t - .1) * 12, (.9 - t) * 10))
        wave = sum(weight * math.sin(n * phase) for n, weight in ((1, 1), (6, .9), (7, .8), (10, .7), (21, .3)))
        samples.append(round(4900 * fade * wave))
    return media.wav_header(32000, 16000) + struct.pack("<16000h", *samples)


def clip():
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    try:
        with tempfile.TemporaryDirectory() as isolated:
            subprocess.run([media.decoder(), "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=5:d=1",
                            "-an", "-threads", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "sample.mp4"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                           cwd=isolated, env=env, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            with open(os.path.join(isolated, "sample.mp4"), "rb") as source:
                return source.read(studio_files.CHUNK + 1)
    except (OSError, subprocess.SubprocessError):
        raise Block(ops.NEED_VIDEO) from None


def example(app, action):
    kind = ops.ACTIONS[action][0]
    if kind == "audio":
        name, raw = "vowel.wav", vowel()
    elif kind == "image":
        name, raw = "sample.png", picture(action == ops.FRAME)
    elif kind == "video":
        name, raw = "blue.mp4", clip()
    else:
        return {}, []
    ref = studio_files.part(app, dict(offset=0, type=kind, size=len(raw), name=name, chunk=base64.b64encode(raw)))
    return {"sample": {"upload": ref["upload"]}}, [dict(type=kind, name=name, id="sample")]


def expire(app):
    for ticket, (until, data, _) in list(app.studio_trials.items()):
        if until <= time.monotonic():
            studio_files.release(app, data["values"].values())
            del app.studio_trials[ticket]


def prepare(app, request):
    from . import scenarios

    expire(app)
    if len(app.studio_trials) >= 16:
        raise Block(EXPIRED)
    action = request.get("operation")
    row = app.api_steps.profiles.get(request["profile"], request["revision"])
    if (set(request) != {"operation", "profile", "revision"} or action not in row.get("actions", ())
            or not row["standalone"]):
        raise Block(ops.MISSING)
    if action in (*ops.LONG, ops.WATCH):
        from .studio_exchange import check_space

        check_space(app, {"materials": {}}, dict(type=ops.ACTIONS[action][1], operation=action))
    prompt, options = SAMPLES[action]
    values, inputs = example(app, action)
    step = dict(id="test", name=action, type=ops.ACTIONS[action][1], operation=action,
                needs=list(values), mode="api", options=options, instruction=prompt, next="ask")
    member = dict(connection="api", profile=row["id"], profileRevision=row["revision"],
                  budget=1, model={"id": row["model"]})
    data = dict(plan=dict(format=1, name="Stolz · " + action, inputs=inputs, steps=[step]),
                bindings=dict(name="Stolz", members={"test": member}), values=values, limit=1)
    try:
        config, review = scenarios.preview(app, data, trial=True)
        if not config:
            raise Block(review["issues"][0].get("reason") or ops.INVALID)
        ticket = uuid.uuid4().hex
        app.studio_trials[ticket] = (time.monotonic() + LIFETIME, data, review["seal"])
        return dict(ticket=ticket, example=prompt, options=options, inputs=review["inputs"],
                    balance=review["balances"].get("test"))
    except Exception:
        studio_files.release(app, values.values())
        raise


def begin(app, data):
    from . import scenarios

    expire(app)
    request = scenarios.request_id(data)
    ticket = data.get("ticket")
    if (set(data) != {"ticket", "request", "confirmed"} or data.get("confirmed") is not True
            or not isinstance(ticket, str)):
        raise Block(EXPIRED)
    if app.store.db.execute("SELECT 1 FROM scenario_runs WHERE id=?", (request,)).fetchone():
        prior = repo.read(app.store.db, request)
        if prior.get("trialTicket") != digest(ticket):
            raise Block(EXPIRED)
        return repo.describe(prior)
    if ticket not in app.studio_trials:
        raise Block(EXPIRED)
    _, config, seal = app.studio_trials.pop(ticket)
    try:
        return scenarios.start(app, dict(**config, confirmed=True, request=request, seal=seal),
                               trial=True, ticket=digest(ticket))
    except Exception:
        studio_files.release(app, config["values"].values())
        raise


def approved(app, run):
    from . import scenario_calls as calls

    item = run["attempts"][-1]
    if (item["state"] != "received" or run["selected"].get("test") != item.get("result")
            or item.get("resolution") or item.get("superseded") or run["calls"] != 1
            or run["materials"][item["result"]]["by"] != item["id"]):
        raise Block(LOCKED)
    _, _, step, a, _ = calls.ready(app, run, require_budget=False)
    profiles = app.api_steps.profiles
    cfg = profiles.get(a["profile"], a["profileRevision"])
    generation = profiles.generation(cfg)
    if generation != a["authRef"]:
        raise Block(EXPIRED)
    return lambda db: ops.confirm(db, cfg, step["operation"], generation)
