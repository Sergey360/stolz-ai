"""Small synthetic test vectors. No local or external media required."""

import base64
import struct
import zlib

from workbench.studio_files import CHUNK


def swatch(rgb=b"\x16\x65\xf8", w=96, h=64):
    def block(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + block(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + block(b"IDAT", zlib.compress((b"\0" + rgb * w) * h)) + block(b"IEND", b""))


def gray_jpeg():
    # 1x1, single component with DC=0 and an end-of-block marker.
    q = b"\xff\xdb\x00\x43\x00" + bytes([1])*64
    table = bytes([1])+bytes(16)
    codes = b"\xff\xc4\x00\x26\x00" + table + b"\x10" + table
    frame = bytes.fromhex("FFC0 000B 08 0001 0001 01 01 11 00")
    scan = bytes.fromhex("FFDA 0008 01 01 00 00 3F 00 3F FFD9")
    return b"\xff\xd8" + q + frame + codes + scan


def upload(call, name, data, kind="file"):
    args = dict(name=name, size=len(data), type=kind)
    for offset in range(0, len(data), CHUNK):
        result = call("part", **args, offset=offset, chunk=base64.b64encode(data[offset:offset+CHUNK]).decode())
        args = dict(upload=result["upload"])
    assert result["complete"] and result["offset"] == len(data)
    return args


def download(call, rid, ref):
    raw = bytearray()
    while True:
        reply = call("value", id=rid, ref=ref, offset=len(raw))
        raw.extend(base64.b64decode(reply["chunk"], validate=True))
        assert len(raw) == reply["offset"]
        if len(raw) == reply["size"]:
            return bytes(raw)
