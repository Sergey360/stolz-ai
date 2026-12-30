"""Local media validation and bounded staging. File names never become decoder arguments."""

import os
import shutil
import struct
import tempfile
from pathlib import Path

from . import studio_actions as ops
from .paths import Block

CHUNK = 384 * 1024
MAX_VIDEO = 32 * 1024 * 1024
MAX_AUDIO = 8 * 1024 * 1024
PROFILE = 1024 * 1024 * 1024
HEADROOM = 64 * 1024 * 1024
NO_SPACE = "Недостаточно места для материалов. Проверьте свободное место и лимит профиля."
WAV = "Нужен целый WAV в формате PCM 16 бит, с одним или двумя каналами и длительностью до 3 минут."
MP4 = "Нужен целый MP4 с одной дорожкой H.264, без звука или с одной дорожкой AAC, длительностью до 60 секунд."
SIZE = "Материал превышает разрешённый объём или получен не полностью."


def quota(app, amount, *, exclude=None, moving=()):
    """Count pending bytes separately. Leave space for staging, database and transaction journal."""
    db = app.store.db
    used = db.execute("SELECT coalesce(sum(length(payload)),0) FROM scenario_materials").fetchone()[0]
    pending = db.execute(
        "SELECT coalesce(sum(json_extract(body,'$.mediaHold')),0) FROM scenario_runs "
        "WHERE state NOT IN ('done','stopped') AND id IS NOT ?", (exclude,)).fetchone()[0]
    staged = sum(v["size"] for v in app.staging.values() if v.get("stream") not in moving)
    try:
        free = shutil.disk_usage(app.store.home).free
    except OSError:
        raise Block(NO_SPACE) from None
    if used + staged + pending + amount > PROFILE or free < HEADROOM + 3 * (amount + pending + staged):
        raise Block(NO_SPACE)


class Spool:
    """Anonymous local file. On Windows the OS removes it on final handle close."""

    def __init__(self, home, limit):
        self.length = self.parts = 0
        self.limit = limit
        try:
            self.file = tempfile.TemporaryFile(mode="w+b", dir=home)
        except OSError:
            raise Block(NO_SPACE) from None

    def close(self):
        self.file.close()

    def __len__(self):
        return self.length

    def append(self, data):
        if not data or self.length + len(data) > self.limit or self.parts >= 2048:
            raise Block(SIZE)
        try:
            self.file.seek(self.length)
            if self.file.write(data) != len(data):
                raise Block(NO_SPACE)
            self.length += len(data)
            self.parts += 1
        except OSError:
            raise Block(NO_SPACE) from None

    def chunks(self):
        self.file.seek(0)
        left = self.length
        while left > 0:
            data = self.file.read(min(CHUNK, left))
            if not data:
                raise Block(SIZE)
            left -= len(data)
            yield data

    def read_at(self, offset, length, error):
        if offset < 0 or offset + length > self.length:
            raise Block(error)
        self.file.seek(offset)
        chunk = self.file.read(length)
        if len(chunk) != length:
            raise Block(error)
        return chunk


def write(db, run, ref, data):
    if not isinstance(data, Spool):
        db.execute("INSERT INTO scenario_materials VALUES(?,?,?)", (run, ref, data))
        return
    row = db.execute("INSERT INTO scenario_materials VALUES(?,?,zeroblob(?))", (run, ref, len(data)))
    with db.blobopen("scenario_materials", "payload", row.lastrowid) as dest:
        for chunk in data.chunks():
            dest.write(chunk)


def wav_header(length, rate=24000):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", length + 36, b"WAVE", b"fmt ", 16,
                       1, 1, rate, rate * 2, 2, 16, b"data", length)


def wav(data):
    header = data.read_at(0, 12, WAV)
    if (header[:4] != b"RIFF" or header[8:] != b"WAVE"
            or int.from_bytes(header[4:8], "little") + 8 != len(data)):
        raise Block(WAV)
    pos, samples = 12, 0
    fmt = None
    metadata = False
    while pos < len(data):
        key, size = struct.unpack("<4sI", data.read_at(pos, 8, WAV))
        pos += 8
        if not size or pos + size > len(data):
            raise Block(WAV)
        if key == b"fmt " and size == 16 and fmt is None:
            fmt = struct.unpack("<HHIIHH", data.read_at(pos, 16, WAV))
            enc, channels, rate, speed, align, bits = fmt
            if (enc != 1 or channels not in (1, 2) or not 8000 <= rate <= 48000 or bits != 16
                    or align != channels * 2 or speed != rate * align):
                raise Block(WAV)
        elif key == b"data" and fmt and not samples and size % align == 0:
            samples = size // align
        elif key == b"LIST" and not metadata and size <= 16384 and data.read_at(pos, 4, WAV) == b"INFO":
            metadata = True
        else:
            raise Block(WAV)
        pos += size + (size & 1)
    if pos != len(data) or not samples or not 1 <= (ms := round(samples * 1000 / rate)) <= 180000:
        raise Block(WAV)
    return dict(mime="audio/wav", codec="pcm_s16le", durationMs=ms, channels=channels,
                sampleRate=rate, metadata=metadata)


def boxes(data, start, end):
    """Non-fragmented ISO BMFF only. No nested references to external tracks."""
    table = {}
    pos = start
    for _ in range(256):
        if pos == end:
            return table
        size, key = struct.unpack(">I4s", data.read_at(pos, 8, MP4))
        if size < 8 or pos + size > end:
            raise Block(MP4)
        table.setdefault(key, []).append((pos + 8, pos + size))
        pos += size
    raise Block(MP4)


def one(table, key):
    entries = table.get(key, [])
    if len(entries) != 1:
        raise Block(MP4)
    return entries[0]


def track(data, limits):
    mdia = boxes(data, *one(boxes(data, *limits), b"mdia"))
    start, end = one(mdia, b"mdhd")
    mdhd = data.read_at(start, min(end-start, 36), MP4)
    if len(mdhd) >= 20 and mdhd[0] == 0:
        rate, units = struct.unpack(">II", mdhd[12:20])
    elif len(mdhd) >= 32 and mdhd[0] == 1:
        rate, units = struct.unpack(">IQ", mdhd[20:32])
    else:
        raise Block(MP4)
    if not rate or not 1 <= (ms := round(1000 * units / rate)) <= 60100:
        raise Block(MP4)
    handler = data.read_at(one(mdia, b"hdlr")[0] + 8, 4, MP4)
    info = boxes(data, *one(mdia, b"minf"))
    refs = boxes(data, *one(info, b"dinf"))
    ptr, bound = one(refs, b"dref")
    if bound - ptr != 20 or data.read_at(ptr + 4, 16, MP4) != struct.pack(">II4sI", 1, 12, b"url ", 1):
        raise Block(MP4)
    table = boxes(data, *one(info, b"stbl"))
    count = int.from_bytes(data.read_at(one(table, b"stsz")[0] + 8, 4, MP4), "big")
    ptr, bound = one(table, b"stsd")
    desc = data.read_at(ptr, min(bound-ptr, 44), MP4)
    if len(desc) < 44 or desc[4:8] != b"\0\0\0\1" or int.from_bytes(desc[8:12], "big") != bound - ptr - 8:
        raise Block(MP4)
    if handler == b"vide" and desc[12:16] == b"avc1" and 1 <= count <= 1800:
        width, height = struct.unpack(">HH", desc[40:44])
        if (ms > 60000 or min(width, height) < 16 or max(width, height) > 1920
                or width * height > 2073600 or count * 1000 > ms * 60 + 1000):
            raise Block(MP4)
        return "video", dict(width=width, height=height, durationMs=ms, frames=count)
    if handler == b"soun" and desc[12:16] == b"mp4a" and 1 <= count <= 3000:
        return "sound", ms
    raise Block(MP4)


def mp4(data):
    from . import studio_decoder

    directory = boxes(data, 0, len(data))
    if (data.read_at(4, 4, MP4) != b"ftyp" or directory.keys() - {b"ftyp", b"moov", b"mdat", b"free", b"wide"}
            or one(directory, b"ftyp")[1] > 256 or one(directory, b"mdat")[1] > len(data)):
        raise Block(MP4)
    movie = boxes(data, *one(directory, b"moov"))
    tracks = {}
    for location in movie.get(b"trak", []):
        name, info = track(data, location)
        if name in tracks:
            raise Block(MP4)
        tracks[name] = info
    video = tracks.get("video")
    if not video or abs(tracks.get("sound", video["durationMs"]) - video["durationMs"]) > 150:
        raise Block(MP4)
    expected = dict(video)
    if "sound" in tracks:
        expected["audioMs"] = tracks["sound"]
    studio_decoder.check(data, expected, MP4)
    return dict(**video, mime="video/mp4", codec="h264", sound="sound" in tracks,
                metadata=b"udta" in movie or b"meta" in movie)


def inspect(kind, name, data):
    if not isinstance(data, Spool):
        raise Block(SIZE)
    if kind == "audio" and name.lower().endswith(".wav") and 0 < len(data) <= MAX_AUDIO:
        return wav(data)
    if kind == "video" and name.lower().endswith(".mp4") and 0 < len(data) <= MAX_VIDEO:
        return mp4(data)
    raise Block(WAV if kind == "audio" else MP4)


def trusted_decoder(app):
    from .clients import excluded, local, outside
    from .profile import policy

    path = decoder()
    if not local(path) or not outside(Path(path), excluded(app.store, policy(app.home)[0])):
        raise Block(ops.NEED_VIDEO)
    return path


def decoder():
    raw = os.environ.get("STOLZ_FFMPEG", "")
    if (not raw or not Path(raw).is_absolute() or raw.startswith(("//", "\\"))
            or os.name == "nt" and Path(raw).suffix.lower() != ".exe" or not Path(raw).is_file()
            or not os.access(raw, os.X_OK)):
        raise Block(ops.NEED_VIDEO)
    return str(Path(raw).resolve())
