"""Material contracts shared by preflight, manual work, model replies and local tools."""

import io
import json
import math
import re
import zipfile
from dataclasses import dataclass
from pathlib import PureWindowsPath

from . import raster, studio_actions, studio_media
from .paths import Block, PRIVATE, clean

TEXT_TYPES = ("text", "json", "patch", "evidence")
BINARY = ("image", "file", *studio_actions.MEDIA)
TYPES = TEXT_TYPES + BINARY
TOOLS = {"join": "text", "outline": "text", "bundle": "file"}
FEATURES = ("vision", "pdf", "generate")
MAX_TEXT = 32000
MAX_FILE = 8 * 1024 * 1024
MAX_BUNDLE = 32 * 1024 * 1024
MAX_RUN = 160 * 1024 * 1024
MAX_OUTBOUND = 12 * 1024 * 1024
MAX_BINARY_BODY = MAX_OUTBOUND * 4 // 3 + 256 * 1024
MAX_IMAGE_REPLY = (MAX_FILE * 4 + 2) // 3 + 128 * 1024
UTF8 = {".txt", ".csv", ".md", ".tsv", ".json", ".jsonl", ".diff", ".patch", ".rst", ".log", ".yaml", ".yml"}
PICTURE = {".jpeg": "image/jpeg", ".jpg": "image/jpeg", ".png": "image/png"}
EXT = {"text": "txt", "json": "json", "evidence": "json", "patch": "diff"}
LIMIT = "Файл пуст или превышает лимит 8 МиБ."
OUT_LIMIT = "Уменьшите объём вложений для модели до 12 МиБ."
INVALID = "Выберите загруженный файл целиком. Ссылка или путь не подходят."
SECRET = "Уберите ключи доступа из содержимого и названия файла."
OUTPUT = "Ответ не соответствует формату результата. Проверьте ответ у получателя."
FORMS = {
    "json": "Верни только объект или массив JSON без обрамления Markdown.",
    "patch": "Верни только текст изменения в формате unified diff с заголовками --- и +++ и блоками @@.",
    "evidence": 'Верни только JSON с полями status (passed, failed или inconclusive) и details (наблюдения).',
    "file": 'Верни только JSON {"name":"summary.txt","text":"содержимое файла UTF-8"}. '
            "Дай полный текст файла, без пути и без ссылки. Допустимы .txt, .md, .csv, .tsv, .json, .diff.",
}


@dataclass(frozen=True)
class Value:
    data: bytes | studio_media.Spool
    meta: dict


def filename(name):
    name = clean(name, 144)
    if (name[0] in ". " or name[-1] in ". " or not name.isprintable()
            or re.search(r'[\\/:*?"<>|]', name) or len(name.encode()) > 205
            or PureWindowsPath(name).is_reserved()):
        raise Block("Выберите простое имя файла без пути.")
    return name


def structured(text):
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError
        return result

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
        return number

    try:
        obj = json.loads(text, object_pairs_hook=pairs, parse_float=finite, parse_constant=finite)
        if isinstance(obj, (dict, list)):
            clean(json.dumps(obj, ensure_ascii=False, allow_nan=False), MAX_TEXT * 6).encode()
            return obj
    except (ValueError, RecursionError, OverflowError):
        pass
    raise Block("Нужен корректный объект или массив JSON без повторяющихся ключей.")


def written(kind, content):
    text = clean(content, MAX_TEXT)
    if kind == "json":
        structured(text)
    elif kind == "patch":
        if not re.search(r"(?m)^--- [^\n]+\n\+\+\+ [^\n]+\n@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@[^\n]*\n[-+ ]", text):
            raise Block("Вставьте изменение в формате unified diff.")
    elif kind == "evidence":
        obj = structured(text)
        if (not isinstance(obj, dict) or obj.get("status") not in ("passed", "failed", "inconclusive")
                or not isinstance(obj.get("details"), str) or not obj["details"].strip()):
            raise Block("В отчёте JSON нужны status (passed, failed или inconclusive) и непустое поле details.")
    elif kind != "text":
        raise Block(INVALID)
    return Value(text.encode(), dict(type=kind))


def binary(kind, name, data):
    if kind in studio_actions.MEDIA:
        name = filename(name)
        return Value(data, dict(name=name, type=kind, **studio_media.inspect(kind, name, data)))
    if not 0 < len(data) <= MAX_FILE:
        raise Block(LIMIT)
    name = filename(name)
    ext = PureWindowsPath(name).suffix.lower()
    meta = dict(name=name, type=kind, mime="application/octet-stream")
    if kind == "image":
        meta.update(raster.inspect(data))
        if PICTURE.get(ext) != meta["mime"]:
            raise Block("Расширение файла должно соответствовать PNG или JPEG.")
    elif kind != "file":
        raise Block(INVALID)
    elif ext in UTF8:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise Block("Для текстовых файлов нужна кодировка UTF-8.") from None
        if "\0" in text or PRIVATE.search(text):
            raise Block(SECRET)
        meta.update(mime="text/plain")
    elif ext == ".pdf":
        if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
            raise Block("Файл PDF неполный или имеет другой формат.")
        meta.update(mime="application/pdf")
    return Value(bytes(data), meta)


def generated(kind, output):
    if kind == "file":
        obj = structured(clean(output, MAX_TEXT))
        if not isinstance(obj, dict) or set(obj) != {"name", "text"}:
            raise Block(OUTPUT)
        name = filename(obj["name"])
        text = clean(obj["text"], MAX_TEXT)
        if (PureWindowsPath(name).suffix.lower() not in UTF8
                or re.fullmatch(r"(?is)\s*(?:https?://|file:|data:|[a-z]:[\\/]|/|\\\\)\S+\s*", text)):
            raise Block(OUTPUT)
        return binary(kind, name, text.encode())
    if kind == "image":
        if not isinstance(output, bytes):
            raise Block(OUTPUT)
        suffix = ".png" if output.startswith(raster.PNG) else ".jpg"
        return binary(kind, "image" + suffix, output)
    return written(kind, output)


def bundle(parts):
    """Package actual bytes in input order. Do not copy prompts, source paths or sessions."""
    if sum(len(data) for _, data in parts) > MAX_BUNDLE:
        raise Block("Объём материалов в архиве превышает 32 МиБ.")
    stream = io.BytesIO()
    index = []
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as target:
        for i, (meta, data) in enumerate(parts, 1):
            kind = meta["type"]
            name = meta.get("name") or f"material.{EXT[kind]}"
            if PureWindowsPath(name).suffix.lower() not in UTF8 | set(PICTURE) | {
                    ".pdf", ".docx", ".pptx", ".xlsx", ".zip", ".odt", ".ods", ".odp", ".bin", ".mp4", ".wav"}:
                name += ".bin"
            key = f"{i:02d}-{filename(name)}"
            target.writestr(zipfile.ZipInfo(key), data)
            index.append(dict(file=key, type=kind, version=meta["version"], size=len(data)))
        target.writestr(zipfile.ZipInfo("materials.json"), json.dumps(index, ensure_ascii=False, indent=2))
    return Value(stream.getvalue(), dict(type="file", name="materials.zip", mime="application/zip"))


def format_issues(step, inputs, capabilities=None):
    """A missing capability is never inferred from an address, model name or catalog."""
    issues = studio_actions.issues(step, inputs)
    if issues is not None:
        return issues
    mode, kind = step["mode"], step["type"]
    if mode == "manual" or mode == "tool" and step["tool"] == "bundle" and kind == "file":
        return []
    problems = []
    if (mode == "tool" and kind != TOOLS[step["tool"]]
            or kind == "image" and (mode != "api" or capabilities is not None and "generate" not in capabilities)
            or mode == "author" and kind in BINARY):
        problems.append(dict(code="outputType", step=step["id"]))
    for row in inputs:
        source = row["type"]
        if (source == "image" and (mode != "api" or kind == "image" or
                                   capabilities is not None and "vision" not in capabilities)
                or source == "file" and row.get("tool") == "bundle"):
            problems.append(dict(code="inputType", step=step["id"], input=row["id"]))
    return problems


def compatible(meta, mode, kind, features):
    if meta["type"] in TEXT_TYPES or mode == "manual":
        return
    if meta["type"] == "file" and meta.get("mime") == "text/plain":
        return
    if mode == "api" and kind != "image":
        if meta["type"] == "image" and "vision" in features:
            return
        if meta.get("mime") == "application/pdf" and "pdf" in features:
            return
    raise Block("Этот получатель не принимает выбранное вложение. Проверьте тип файла и возможности модели.")
