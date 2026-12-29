"""Bounded raster envelopes for previews. No plugins, paths or URL resolution."""

import struct
import zlib

from .paths import Block

PNG = b"\x89PNG\r\n\x1a\n"
JPEG = b"\xff\xd8"
ERROR = "Выберите целое изображение PNG или JPEG до 24 мегапикселей."


def check(ok):
    if not ok:
        raise Block(ERROR)


def dimensions(w, h):
    check(0 < w <= 12000 and 0 < h <= 12000 and w * h <= 24_000_000)


def png(raw):
    """Check CRC, chunk order, a single non-animated frame and bounded deflate/filter rows."""
    cursor = len(PNG)
    fmt = None
    palette = ended = False
    data = []
    for _ in range(4096):
        size, tag = struct.unpack_from(">I4s", raw, cursor)
        cursor += 8
        end = cursor + size
        check(end + 4 <= len(raw) and tag.isalpha())
        check(zlib.crc32(memoryview(raw)[cursor-4:end]) == struct.unpack_from(">I", raw, end)[0])
        if tag == b"IHDR":
            check(fmt is None and cursor == 16 and size == 13)
            w, h, depth, fmt, compression, filtering, interlace = struct.unpack_from(">IIBBBBB", raw, cursor)
            dimensions(w, h)
            check(compression == filtering == 0 and interlace in (0, 1))
            check(depth in {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8),
                            4: (8, 16), 6: (8, 16)}.get(fmt, ()))
        elif tag == b"PLTE":
            check(not palette and fmt in (2, 3, 6) and not data and 0 < size <= 768 and size % 3 == 0)
            palette = True
        elif tag == b"IDAT":
            check(fmt is not None and (fmt != 3 or palette) and not ended)
            data.append(memoryview(raw)[cursor:end])
        elif tag == b"IEND":
            check(size == 0 and end + 4 == len(raw) and data)
            break
        else:
            check(fmt is not None and tag[:1].islower() and tag not in (b"acTL", b"fcTL", b"fdAT"))
            ended = bool(data)
        cursor = end + 4
    else:
        raise Block(ERROR)
    steps = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
             (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)) if interlace else ((0, 0, 1, 1),)
    bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[fmt]
    rows = []
    for x, y, dx, dy in steps:
        if w > x and h > y:
            rows.extend([1 + (len(range(x, w, dx)) * bits + 7) // 8] * len(range(y, h, dy)))
    # Bound peak decompression memory independently of the compression ratio.
    dec = zlib.decompressobj()
    row = offset = 0
    for block in data:
        while block:
            buf = dec.decompress(block, 128 * 1024)
            check(not dec.unused_data and (buf or len(dec.unconsumed_tail) < len(block)))
            i = 0
            while i < len(buf):
                check(row < len(rows) and (offset or buf[i] <= 4))
                take = min(len(buf) - i, rows[row] - offset)
                i += take
                offset += take
                if offset == rows[row]:
                    row += 1
                    offset = 0
            block = dec.unconsumed_tail
    check(dec.eof and not dec.unused_data and row == len(rows) and not offset)
    return dict(mime="image/png", width=w, height=h)


def tables(marker, body, quant, codes):
    """Table ids, lengths and Huffman code space for the supported 8-bit processes."""
    cursor = 0
    check(body)
    while cursor < len(body):
        key = body[cursor]
        cursor += 1
        check(key >> 4 in (0, 1) and key & 15 <= 3)
        if marker == 0xdb:
            width = 1 + (key >> 4)
            end = cursor + 64 * width
            check(end <= len(body))
            values = struct.unpack_from(">64" + ("B" if width == 1 else "H"), body, cursor)
            check(min(values) > 0)
            quant.add(key & 15)
            cursor = end
        else:
            check(cursor + 16 <= len(body))
            counts = body[cursor:cursor + 16]
            space = 1
            for count in counts:
                space = 2 * space - count
                check(space > 0)
            cursor += 16
            size = sum(counts)
            check(0 < size <= 256 and cursor + size <= len(body))
            if key < 16:
                check(max(body[cursor:cursor+size]) <= 11)
            codes.add(key)
            cursor += size


def scan(body, components, progressive, quant, codes, seen):
    count = body[0]
    check(1 <= count <= len(components) and len(body) == 4 + 2 * count)
    start, stop, approx = body[-3:]
    high, low = approx >> 4, approx & 15
    if progressive:
        check(0 <= start <= stop <= 63 and (start == 0 and stop == 0 or start > 0 and count == 1))
        check(low <= 13 and (not high or high == low+1))
    else:
        check((start, stop, approx) == (0, 63, 0))
    channels = set()
    for pos in range(1, count * 2 + 1, 2):
        key, selectors = body[pos:pos+2]
        check(key not in channels and key in components and components[key] in quant)
        channels.add(key)
        dc, ac = selectors >> 4, selectors & 15
        check(dc <= 3 and ac <= 3)
        if start == 0 and high == 0:
            check(dc in codes and key not in seen)
            seen.add(key)
        else:
            check(key in seen)
        if stop:
            check(16 + ac in codes)


def jpeg(raw):
    """Accept an 8-bit sequential or progressive frame. Decode pixels only in an image element."""
    pos, frame, scans = 2, None, 0
    components, quant, codes, seen = {}, set(), set(), set()
    progressive = False
    restart = 0
    for _ in range(8192):
        check(raw[pos] == 255)
        while raw[pos] == 255:
            pos += 1
        marker = raw[pos]
        pos += 1
        if marker == 0xd9:
            check(frame and scans and pos == len(raw) and seen == components.keys())
            return frame
        check(0xc0 <= marker <= 0xfe and not 0xd0 <= marker <= 0xd8)
        size = struct.unpack_from(">H", raw, pos)[0]
        end = pos + size
        check(size >= 2 and end < len(raw))
        if marker in (0xc0, 0xc1, 0xc2):
            check(not frame and size >= 11)
            bits, h, w, channels = struct.unpack_from(">BHHB", raw, pos + 2)
            dimensions(w, h)
            check(bits == 8 and channels in (1, 3, 4) and size == 8 + 3 * channels)
            progressive = marker == 0xc2
            for i in range(pos+8, end, 3):
                key, sampling, table = raw[i:i+3]
                check(key not in components and table < 4)
                check(1 <= sampling >> 4 <= 4 and 1 <= (sampling & 15) <= 4)
                components[key] = table
            frame = dict(mime="image/jpeg", width=w, height=h)
        elif marker in (0xc4, 0xdb):
            tables(marker, raw[pos+2:end], quant, codes)
        elif marker == 0xdd:
            check(size == 4)
            restart = struct.unpack_from(">H", raw, pos+2)[0]
        elif marker == 0xda:
            check(frame and scans < 128 and size >= 8 and size == 6 + 2 * raw[pos + 2])
            scan(raw[pos+2:end], components, progressive, quant, codes, seen)
            scans += 1
            cursor = end
            expected = 0
            while True:
                offset = raw.find(b"\xff", cursor)
                check(offset >= end)
                code = raw[offset + 1]
                if not (code == 0 or 0xd0 <= code <= 0xd7):
                    check(offset > end)
                    end = offset
                    break
                if code:
                    check(restart and code == 0xd0 + expected)
                    expected = (expected + 1) % 8
                cursor = offset + 2
        else:
            check(marker == 0xfe or 0xe0 <= marker <= 0xef)
        pos = end
    raise Block(ERROR)


def inspect(raw):
    try:
        if raw.startswith(PNG):
            return png(raw)
        if raw.startswith(JPEG):
            return jpeg(raw)
    except (IndexError, ValueError, struct.error, zlib.error):
        pass
    raise Block(ERROR)
