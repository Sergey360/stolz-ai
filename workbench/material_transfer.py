"""Check the exact snapshot again at dispatch. Never fetch a model-supplied path or URL."""

import base64

from . import materials as mat, scenario_store as repo, studio_files
from . import studio_actions as ops
from .paths import Block


def check(row, assignment, inputs):
    ops.input_check(row, inputs)
    if row["mode"] == "manual" or row.get("tool") == "bundle":
        return
    total = 0
    for meta in inputs:
        if row.get("operation") not in ops.NEW:
            mat.compatible(meta, row["mode"], row["type"], assignment.get("features", []))
        if meta["type"] in mat.BINARY:
            total += meta["size"]
    if total > mat.MAX_OUTBOUND:
        raise Block(mat.OUT_LIMIT)


def part(meta, raw, protocol):
    encoded = "data:" + meta["mime"] + ";base64," + base64.b64encode(raw).decode("ascii")
    if meta["type"] == "image":
        if protocol == "chat":
            return dict(type="image_url", image_url=dict(url=encoded))
        return dict(type="input_image", image_url=encoded)
    if meta["mime"] != "application/pdf":
        raise Block(mat.INVALID)
    data = dict(filename=meta["name"], file_data=encoded)
    return dict(type="file", file=data) if protocol == "chat" else dict(type="input_file", **data)


def content(attachments):
    if not attachments:
        return None

    def apply(body):
        if "messages" in body:
            user = body["messages"][-1]
            user["content"] = [dict(type="text", text=user["content"]), *attachments]
        else:
            body["input"] = [dict(role="user", content=[dict(type="input_text", text=body["input"]),
                                                        *attachments])]
    return apply


def read(app, run, uses):
    for key, ref in uses.items():
        meta = run["materials"][ref]
        raw = repo.load_material(app.store.db, run, ref)
        studio_files.safe(app, mat.Value(raw, meta))
        yield key, meta, raw


def extract(app, run, uses, attachments=None, protocol=None):
    """The receiving model sees only the input labels, versions and their selected contents."""
    labels = {r["id"]: r["name"] for r in run["plan"]["inputs"] + run["plan"]["steps"]}
    outputs = []
    remaining = mat.MAX_TEXT
    for key, meta, raw in read(app, run, uses):
        source = dict(name=labels[key], version=meta["version"])
        if meta["type"] != "text":
            source.update(type=meta["type"])
        if meta["type"] in mat.BINARY:
            source.update(filename=meta["name"], size=len(raw))
        if meta["type"] in mat.TEXT_TYPES or meta.get("mime") == "text/plain":
            if len(raw) > remaining * 4:
                raise Block("Объём текста превышает лимит шага.")
            text = raw.decode("utf-8")
            remaining -= len(text)
            if remaining < 0:
                raise Block("Объём текста превышает лимит шага.")
            source.update(text=text)
        elif attachments is not None and protocol in ("chat", "responses"):
            attachments.append(part(meta, raw, protocol))
            source.update(attachment=len(attachments))
        else:
            raise Block(mat.INVALID)
        outputs.append(source)
    repo.safe(app, outputs)
    return outputs


def pack(app, run, uses):
    return mat.bundle([(meta, raw) for _, meta, raw in read(app, run, uses)])
