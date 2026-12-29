"""Build OS containers for the original vector sign. Playwright is a design-time tool."""

import struct
from pathlib import Path
from base64 import b64encode
from playwright.sync_api import sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "workbench" / "static"


def windows(images):
    sizes = [16, 24, 32, 48, 64, 128, 256]
    result = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    offset = 6 + 16 * len(sizes)
    for n in sizes:
        image = images[n]
        result.extend(
            struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(image), offset)
        )
        offset += len(image)
    return bytes(result) + b"".join(images[n] for n in sizes)


def apple(images):
    def group(tag, data):
        return struct.pack(">4sI", tag, len(data) + 8) + data

    types = [
        (b"icp4", 16),
        (b"icp5", 32),
        (b"icp6", 64),
        (b"ic07", 128),
        (b"ic08", 256),
        (b"ic09", 512),
        (b"ic10", 1024),
        (b"ic11", 32),
        (b"ic12", 64),
        (b"ic13", 256),
        (b"ic14", 512),
    ]
    return group(b"icns", b"".join(group(tag, images[n]) for tag, n in types))


def main():
    markup = (STATIC / "icon.svg").read_text("utf-8")
    images = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1024, "height": 1024})
        page.set_content("<style>body{margin:0}</style>" + markup)
        for size in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
            page.set_viewport_size({"width": size, "height": size})
            images[size] = page.screenshot(omit_background=True)
        gallery = "".join(
            '<img src="data:image/png;base64,'
            + b64encode(images[n]).decode("ascii")
            + '">'
            for n in (16, 24, 32, 48, 64, 128)
        )
        page.set_viewport_size({"width": 500, "height": 330})
        page.set_content(
            "<style>body{margin:0}div{height:165px;display:flex;align-items:center;justify-content:space-evenly}div+div{background:#171c1b}</style><div>"
            + gallery
            + "</div><div>"
            + gallery
            + "</div>"
        )
        page.screenshot(path=STATIC.parents[1] / "dist" / "screens" / "icons.png")
        browser.close()
    (STATIC / "stolz.ico").write_bytes(windows(images))
    (STATIC / "stolz.icns").write_bytes(apple(images))


if __name__ == "__main__":
    main()
