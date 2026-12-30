"""Synthetic fixtures shared by the browser and protocol tests."""

import os
import subprocess
import tempfile
from pathlib import Path

from tests.material_fixture import upload
from tests.test_scenarios import Flow, step
from workbench import studio_actions as ops, studio_media as media


def sound(fill=0, seconds=1):
    raw = bytes([fill, 0]) * (seconds * 24000)
    return media.wav_header(len(raw)) + raw


def clip(audio=False, size="1280x720", seconds=4):
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "sample.mp4"
        args = [os.environ["STOLZ_FFMPEG"], "-v", "error", "-f", "lavfi", "-i",
                f"color=c=teal:s={size}:r=5:d={seconds}"]
        if audio:
            args += ["-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-c:a", "aac"]
        subprocess.run([*args, "-t", str(seconds), "-c:v", "libx264", "-threads", "1",
                        "-preset", "ultrafast", str(target)], check=True, timeout=12)
        return target.read_bytes()


class MediaFlow(Flow):
    def configure(self, *actions, approved=True, **extra):
        row = self.save(self.profile, **(dict(standalone=True, auth="none", credential="",
                                              actions=list(actions)) | extra))
        self.member.update(profileRevision=row["revision"], profile=row["id"])
        profiles = self.app.api_steps.profiles
        if approved:
            with self.app.store.db as db:
                for action in actions:
                    ops.confirm(db, row, action, profiles.generation(row))
        return row

    def trial(self, op):
        return self.call("trial-preview", profile=self.profile["id"], revision=self.profile["revision"],
                         operation=op)

    def form_for(self, op, data=None, opts=None, *, attach=False, next_step=False):
        source, target, _ = ops.ACTIONS[op]
        rows = [step("act", "api", "p", type=target, operation=op, options=opts or {})]
        if next_step:
            rows.append(step("pack", "tool", "act", tool="bundle", type="file"))
        config = self.form(*rows, attach=attach)
        if source:
            config["plan"]["inputs"][0]["type"] = source
            name = {"audio": "selected.wav", "video": "selected.mp4", "image": "selected.png"}[source]
            config["values"]["p"] = upload(self.call, name, data, source)
        return config

    def bytes_for(self, name):
        from tests.material_fixture import download
        return download(self.call, self.rid, self.run_view()["selected"][name])
