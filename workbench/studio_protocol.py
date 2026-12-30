"""Outbound contracts for one selected material. No catalog-driven guessing or retry."""

import base64
import math
import uuid

from . import api_transport as transport, material_transfer as transfer, materials as mat
from . import studio_actions as ops, studio_media as media
from .paths import Block, clean

MARKS = "Проверьте язык и временные отметки расшифровки."
MODEL = "Получен ответ другой модели. Автоматический повтор отключён."
TYPES = {"text": "string", "number": "number", "boolean": "boolean"}


def multipart(fields, meta, binary, *, name="source"):
    token = uuid.uuid4().hex
    ext = {"audio/wav": "wav", "image/png": "png", "image/jpeg": "jpg"}[meta["mime"]]
    if token.encode() in binary or any(token in v for v in fields.values()):
        raise Block(mat.INVALID)
    pieces = [f'--{token}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
              for k, v in fields.items()]
    pieces.append(f'--{token}\r\nContent-Disposition: form-data; name="file"; filename="{name}.{ext}"\r\n'
                  f'Content-Type: {meta["mime"]}\r\n\r\n')
    return dict(boundary=token, attachments=True,
                body="".join(pieces).encode() + binary + f"\r\n--{token}--\r\n".encode())


def selected(app, run, row, item):
    values = []
    mime, binary = None, None
    for _, meta, raw in transfer.read(app, run, item["uses"]):
        if meta["type"] in mat.TEXT_TYPES:
            values.append(raw.decode("utf-8"))
        elif binary is None:
            mime, binary = meta, raw
        else:
            raise Block(ops.INPUT)
    text = "\n\n".join(values)
    task = "\n".join(filter(None, (row["instruction"], row["accept"], item.get("note"))))
    prompt = "\n\n".join(filter(None, (task, text)))
    if not prompt.strip() or len(prompt) > mat.MAX_TEXT:
        raise Block(ops.INPUT)
    return dict(task=task, prompt=prompt, text=text, meta=mime, binary=binary)


def chat(action, model, opts, prompt, meta, raw):
    body = transport.payload("chat", model, "", "Use only the supplied material. Never invoke tools.", prompt)
    if action == ops.OCR:
        fields = opts["fields"]
        schema = dict(type="object", properties={k: {"type": TYPES[v]} for k, v in fields.items()},
                      required=list(fields), additionalProperties=False)
        body["response_format"] = dict(type="json_schema", json_schema=dict(name="fields", strict=True, schema=schema))
        body["messages"][-1]["content"] = "Document language: " + opts["language"] + "\n" + prompt
        transfer.content([transfer.part(meta, raw, "chat")])(body)
    else:
        if len(raw) > mat.MAX_OUTBOUND:
            raise Block(mat.OUT_LIMIT)
        url = "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
        transfer.content([dict(type="video_url", video_url=dict(url=url))])(body)
    return dict(protocol="chat", body=body, attachments=True)


def request(action, model, opts, material):
    task, prompt, text, meta, raw = (material[k] for k in ("task", "prompt", "text", "meta", "binary"))
    if action in (ops.OCR, ops.WATCH):
        return chat(action, model, opts, prompt, meta, raw)
    if action == ops.ASR:
        fields = dict(model=model, language=opts["language"], response_format="json")
        if opts["timestamps"]:
            fields.update(response_format="verbose_json")
            fields["timestamp_granularities[]"] = "segment"
        if text:
            fields["prompt"] = text
        return dict(protocol="asr", **multipart(fields, meta, raw))
    if action == ops.TTS:
        body = dict(model=model, voice=opts["voice"], input=clean(text or task, 4096), response_format="wav")
        if text and task:
            body["instructions"] = task
        return dict(protocol="speech", body=body)
    if action == ops.EFFECT:
        return dict(protocol="effect", body=dict(model_id=model, text=clean(prompt, 2500),
                                                duration_seconds=opts["seconds"]))
    raise Block(ops.INVALID)


def transcript(obj, opts, duration):
    requested = opts["language"]
    text = obj.get("text")
    given = obj.get("language")
    aliases = {"english": "en", "russian": "ru", "german": "de", "french": "fr", "spanish": "es",
               "chinese": "zh", "italian": "it", "japanese": "ja", "portuguese": "pt"}
    if (not isinstance(text, str) or not text.strip() or obj.get("task", "transcribe") != "transcribe"
            or given is not None and (not isinstance(given, str)
                                      or aliases.get(given.lower(), given.lower()) != requested)):
        raise Block(MARKS)
    if not opts["timestamps"]:
        return text
    parts = obj.get("segments")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 2000:
        raise Block(MARKS)
    lines = []
    last = 0
    for segment in parts:
        if not isinstance(segment, dict):
            raise Block(MARKS)
        start, end, phrase = (segment.get(k) for k in ("start", "end", "text"))
        if (not all(type(t) in (float, int) and 0 <= t <= 180 and math.isfinite(t) for t in (start, end))
                or not last <= start < end or end * 1000 > duration + 1
                or not isinstance(phrase, str) or not phrase.strip()):
            raise Block(MARKS)
        last = end
        lines.append(f"[{start:.3f}–{end:.3f}] " + " ".join(phrase.split()))
    return "\n".join(lines)


def decode(row, model, result, usage, material, sink):
    action = row["operation"]
    actual = {}
    if usage:
        actual["usage"] = usage
    sent = result.get("reportedModel") if action in (ops.OCR, ops.WATCH) else result.get("model")
    if sent is not None:
        if sent != model:
            raise Block(MODEL)
        actual["id"] = sent
    if action == ops.ASR:
        text = transcript(result, row["options"], material["meta"]["durationMs"])
        value = mat.written("text", text)
    elif action in (ops.TTS, ops.EFFECT):
        if action == ops.EFFECT:
            if len(sink) <= 44 or len(sink) % 2:
                raise Block(media.WAV)
            sink.file.seek(0)
            sink.file.write(media.wav_header(len(sink) - 44))
        value = mat.binary("audio", "sound.wav" if action == ops.EFFECT else "speech.wav", sink)
    elif action in (ops.WATCH, ops.OCR):
        value = mat.written(row["type"], result["text"])
    else:
        raise Block(ops.INVALID)
    ops.output_check(row, value)
    return value, actual
