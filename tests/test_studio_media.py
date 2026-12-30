"""SP05, SP06, SP09, SP10. File validation, typed protocols and explicit approval."""

import base64
import io
import json
import os
import unittest
import uuid
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from tests.api_endpoint import completion
from tests.material_fixture import swatch, upload
from tests.media_fixture import MediaFlow, clip, sound
from tests.test_scenarios import step
from workbench import studio_actions as ops, studio_files, studio_media as media
from workbench.paths import Block


class Audio(MediaFlow):
    def test_repeated_inputs_reserve_separate_copies_at_commit(self):
        raw = sound(7)
        data = self.form_for(ops.ASR, raw)
        row = data["plan"]["steps"][0]
        row.update(mode="manual")
        data["bindings"]["members"].clear()
        data["plan"]["inputs"].append(dict(id="copy", type="audio", name="Copy"))
        data["values"]["copy"] = data["values"]["p"]
        with patch.object(media, "PROFILE", len(raw) + 1):
            with self.assertRaisesRegex(Block, media.NO_SPACE):
                self.begin(data)
        self.assertFalse(self.app.store.db.execute("SELECT id FROM scenario_runs").fetchall())
        self.assertFalse(self.srv.calls)

    def test_partial_disk_timeout_overflow_wrong_type_and_profile_fence(self):
        raw = sound(7, 10)
        data = dict(offset=0, type="audio", name="brief.wav", size=len(raw),
                    chunk=base64.b64encode(raw[:studio_files.CHUNK]))
        ref = self.call("part", **data)
        self.assertFalse(ref["complete"])
        stream = self.app.staging[ref["upload"]]["stream"]
        self.assertNotIsInstance(stream, (bytes, bytearray))
        with self.assertRaises(Block):
            studio_files.owner_value(self.app, "audio", {"upload": ref["upload"]})
        self.assertFalse(self.app.store.db.execute("SELECT * FROM scenario_materials").fetchall())
        self.restart()
        self.assertTrue(stream.file.closed)
        with self.assertRaises(Block):
            self.call("part", upload=ref["upload"], offset=ref["offset"], chunk=data["chunk"])
        for name, body in (("x.mp4", sound()), ("x.wav", sound()[:-1]), ("x.wav", b"<html>"),
                           ("x.wav", sound().replace(b"data", b"xxss", 1)), ("x.wav", sound()+b"zip")):
            with self.assertRaises(Block):
                upload(self.call, name, body, "audio")
        with patch("workbench.studio_media.shutil.disk_usage", return_value=SimpleNamespace(free=1000)):
            with self.assertRaisesRegex(Block, media.NO_SPACE):
                upload(self.call, "x.wav", sound(), "audio")
        with patch.object(media, "PROFILE", 100):
            with self.assertRaisesRegex(Block, media.NO_SPACE):
                self.call("part", **data)
        self.assertFalse(self.app.staging)
        raw = sound(4, 10)
        cfg = self.form_for(ops.ASR, raw)
        cfg["plan"]["steps"][0]["mode"] = "manual"
        cfg["bindings"]["members"].clear()
        self.begin(cfg)
        self.assertEqual(self.bytes_for("p"), raw)
        self.assertFalse(self.app.staging)
        self.assertEqual(self.app.store.db.execute("PRAGMA user_version").fetchone()[0], 12)

    def test_transcribe_then_read_selected_version_only(self):
        self.configure(ops.ASR, ops.TTS)
        cfg = self.form_for(ops.ASR, sound(1), {"timestamps": True, "language": "en"})
        cfg["plan"]["steps"].append(step("voice", "api", "act", type="audio", operation=ops.TTS))
        cfg["bindings"]["members"]["voice"] = self.member
        self.begin(cfg)
        self.action("replace", step="p", confirmed=True, value=upload(self.call, "new.wav", sound(2), "audio"))
        self.action("resume")
        self.srv.response = dict(text="Hello", language="english", segments=[dict(start=0, end=.5, text="Hello")])
        self.tick("ready")
        self.assertEqual(self.value("act"), "[0.000–0.500] Hello")
        path, body, _ = self.srv.calls[-1]
        self.assertEqual(path, "/v1/audio/transcriptions")
        self.assertIn(sound(2), body)
        self.assertNotIn(sound(1), body)
        self.assertNotIn(b"new.wav", body)
        self.assertIn(b"timestamp_granularities[]", body)
        self.srv.response, self.srv.mime = sound(9), "audio/wav"
        self.tick("done")
        self.assertEqual(self.bytes_for("voice"), sound(9))
        path, body, _ = self.srv.calls[-1]
        self.assertEqual(path, "/v1/audio/speech")
        self.assertEqual((body["input"], body["voice"], body["response_format"]),
                         ("[0.000–0.500] Hello", "alloy", "wav"))

    def test_denial_applies_to_derived_transcript(self):
        self.configure(ops.ASR)
        cfg = self.form_for(ops.ASR, sound(), {"language": "ru"})
        cfg["plan"]["steps"].append(step("next", "api", "act"))
        cfg["bindings"]["members"]["next"] = self.member
        self.begin(cfg)
        self.srv.response = dict(text="Sample", language="russian")
        ref = self.tick("ready")["selected"]["p"]
        self.action("access", step="p", ref=ref, confirmed=True, allowed=False)
        with self.assertRaises(Block):
            self.action("resume")
        self.assertEqual(len(self.srv.calls), 1)
        self.assertIn(b'\r\nru\r\n', self.srv.calls[0][1])

    def test_malformed_timestamps_and_explicit_wrong_language(self):
        self.configure(ops.ASR)
        for reply in [dict(language="ru", segments=[dict(start=0, end=2, text="a")]),
                      dict(language="en", segments=[dict(start=0, end=.7, text="ok")]),
                      dict(language="ru", segments=[]), dict(language="ru", segments=[dict(start=1, end=0)])]:
            self.srv.response = dict(reply, text="a")
            self.begin(self.form_for(ops.ASR, sound(), {"timestamps": True}))
            self.assertNotIn("act", self.tick("blocked")["selected"])

    def test_oversized_binary_wrong_type_key_and_damaged_audio_never_create_a_version(self):
        self.configure(ops.TTS)
        for result, mime in [(b"<html>", "audio/wav"), (sound(), "audio/mpeg"),
                             (sound()[:-4], "audio/wav"), (b"x" * (media.MAX_AUDIO+1), "audio/wav")]:
            self.begin(self.form_for(ops.TTS))
            self.srv.response, self.srv.mime = result, mime
            self.assertNotIn("act", self.tick("blocked")["selected"])
        with patch.object(media, "PROFILE", 12000):
            self.assertTrue(self.call("preview", **self.form_for(ops.TTS))["issues"])
        self.assertEqual(len(self.srv.calls), 4)

    def test_effect_pcm_has_own_auth_and_duration(self):
        self.configure(ops.EFFECT, protocol="effects", auth="memory", credential=self.credential)
        self.srv.response, self.srv.mime = sound(8, 2)[44:], "audio/pcm"
        self.begin(self.form_for(ops.EFFECT))
        self.tick("done")
        self.assertEqual(self.bytes_for("act"), sound(8, 2))
        path, body, auth = self.srv.calls[-1]
        self.assertEqual(path, "/v1/sound-generation?output_format=pcm_24000")
        self.assertEqual(body["duration_seconds"], 2)
        self.assertEqual(self.srv.request_headers["xi-api-key"], self.credential)
        self.assertIsNone(auth)
        self.begin(self.form_for(ops.EFFECT, opts={"seconds": 1}))
        self.tick("blocked")
        self.assertNotIn(self.credential, str(self.run_view()))

    def test_ocr_strict_json_and_manual_replacement(self):
        self.configure(ops.OCR)
        opts = {"fields": {"amount": "number", "title": "text"}, "language": "en"}
        self.begin(self.form_for(ops.OCR, swatch(), opts))
        self.srv.response = completion('{"title":"sum","amount":false}')
        self.tick("blocked")
        body = self.srv.calls[0][1]
        self.assertTrue(body["response_format"]["json_schema"]["strict"])
        self.assertIn(base64.b64encode(swatch()).decode(), str(body))
        for bad in ['{"amount":3}', '{"amount":"3","title":"sum"}', '{"amount":2,"title":"ok","extra":0}']:
            with self.assertRaises(Block):
                self.action("replace", step="act", confirmed=True, value=bad)
        self.action("replace", step="act", confirmed=True, value='{"amount":3,"title":"sum"}')
        self.assertEqual(json.loads(self.value("act"))["amount"], 3)

    def test_server_trial_no_owner_input_no_premature_proof_no_replay(self):
        self.configure(ops.OCR, approved=False)
        ticket = self.trial(ops.OCR)
        self.assertEqual(ticket["inputs"]["sample"]["type"], "image")
        self.assertFalse(self.srv.calls)
        args = dict(ticket=ticket["ticket"], request=uuid.uuid4().hex, confirmed=True)
        with self.assertRaises(Block):
            self.call("trial", **args, values={"p": "private text"})
        self.rid = self.call("trial", **args)["id"]
        self.srv.response = completion('{"amount":42}')
        run = self.tick("approval")
        self.assertNotIn(self.task()["goal"], str(self.srv.calls))
        self.assertNotIn("authRef", str(run))
        self.assertFalse(self.api("profiles")["profiles"][0]["verified"])
        with self.assertRaises(Block):
            self.action("replace", step="test", confirmed=True, value='{"amount":45}')
        self.assertEqual(self.action("approve")["state"], "done")
        self.assertIn(ops.OCR, self.api("profiles")["profiles"][0]["verified"])
        self.assertEqual(self.call("trial", **args)["id"], self.rid)
        with self.assertRaises(Block):
            self.call("trial", **dict(args, request=uuid.uuid4().hex))
        self.assertEqual(len(self.srv.calls), 1)

    def test_version_selection_retains_independent_image_rebuilds_archive(self):
        self.configure(ops.TTS)
        self.begin(self.form(step("art", "manual", "p", type="image"),
                             step("speech", "api", "p", type="audio", operation=ops.TTS),
                             step("pack", "tool", "speech", "art", tool="bundle", type="file")))
        self.action("provide", value=upload(self.call, "art.png", swatch(), "image"))
        self.srv.mime, self.srv.response = "audio/wav", sound(2)
        selected = self.tick("ready")["selected"]
        self.tick("done")
        second = self.action("replace", step="speech", confirmed=True,
                             value=upload(self.call, "take.wav", sound(6), "audio"))
        self.assertNotIn("pack", second["selected"])
        self.action("resume")
        self.tick("done")
        with zipfile.ZipFile(io.BytesIO(self.bytes_for("pack"))) as archive:
            self.assertEqual(archive.read("01-take.wav"), sound(6))
        self.action("select", step="speech", ref=selected["speech"], confirmed=True)
        self.action("resume")
        self.assertEqual(self.tick("done")["selected"]["art"], selected["art"])
        self.assertEqual(self.bytes_for("speech"), sound(2))
        self.assertEqual(len(self.srv.calls), 1)


@unittest.skipUnless(os.environ.get("STOLZ_FFMPEG"), "optional local decoder")
class Video(MediaFlow):
    def test_clip_verified_and_sent_as_selected_not_a_path(self):
        self.configure(ops.WATCH)
        raw = clip(True)
        self.begin(self.form_for(ops.WATCH, raw, {"sound": "required"}))
        self.tick("done")
        self.assertIn(base64.b64encode(raw).decode(), str(self.srv.calls))
        self.assertIn("video_url", str(self.srv.calls))
        silent = self.form_for(ops.WATCH, clip(), {"sound": "required"})
        self.assertTrue(self.call("preview", **silent)["issues"])
        self.assertEqual(len(self.srv.calls), 1)
        silent["plan"]["steps"][0]["options"] = {}
        with patch.dict(os.environ, STOLZ_FFMPEG=""):
            self.assertTrue(self.call("preview", **silent)["issues"])

    def test_project_decoder_refused_before_execution(self):
        with patch("workbench.clients.outside", return_value=False), patch("workbench.studio_decoder.check") as decode:
            with self.assertRaisesRegex(Block, "FFmpeg"):
                upload(self.call, "sample.mp4", b"untrusted", "video")
            decode.assert_not_called()
        self.assertFalse(self.app.staging)

    def test_decoded_frames_must_match_track_duration_and_geometry(self):
        raw = clip(seconds=2)
        header = raw.index(b"mdhd")
        self.assertEqual(raw[header + 4], 0)
        duration = header + 20
        scale = int.from_bytes(raw[duration-4:duration], "big")
        wrong_time = raw[:duration] + (4 * scale).to_bytes(4, "big") + raw[duration+4:]
        width = raw.index(b"avc1", raw.index(b"stsd")) + 28
        wrong_size = raw[:width] + (640).to_bytes(2, "big") + raw[width+2:]
        for bad in (wrong_time, wrong_size):
            with self.assertRaises(Block):
                upload(self.call, "sample.mp4", bad, "video")
        self.assertFalse(self.srv.calls)

    def test_mp4_rejects_bad_codec_external_refs_and_truncated_payload(self):
        raw = clip(True)
        for bad in [raw[:-30], raw.replace(b"avc1", b"vp09"), raw.replace(b"mp4a", b"abcd"),
                    raw.replace(b"url ", b"urn "), sound(), b"https://example.org"]:
            with self.assertRaises(Block):
                upload(self.call, "sample.mp4", bad, "video")
        self.assertFalse(self.srv.calls)
