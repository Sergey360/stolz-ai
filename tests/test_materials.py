"""PLN07–09. Actual bytes and recipients, revisions and billing boundaries on loopback."""

import base64
import io
import json
import time
import unittest
import zipfile
from unittest.mock import patch

from tests.api_endpoint import answer, completion
from tests.material_fixture import swatch, download, gray_jpeg, upload
from tests.test_scenarios import Flow, step
from workbench import materials as mat, raster, scenarios, studio_files
from workbench.paths import Block


class Contracts(unittest.TestCase):
    def test_strict_data_and_reports(self):
        for kind, body in (("json", '{"a":1,"a":2}'), ("json", "[NaN]"), ("json", "[1e900]"),
                           ("json", '"url"'), ("patch", "I fixed it!"),
                           ("evidence", '{"status":"passed"}'), ("file", "read /file")):
            with self.subTest(kind=kind, body=body), self.assertRaises(Block):
                mat.written(kind, body)
        for kind, body in (("json", '{"rows":[2.3,1]}'), ("patch", "--- a/a\n+++ b/a\n@@ -1 +1 @@\n-old\n+new\n"),
                           ("evidence", '{"status":"failed","details":"0 vs 1"}')):
            self.assertEqual(mat.written(kind, body).data, body.encode())

    def test_raster_rejects_truncation_crc_wrong_dimensions_and_active_content(self):
        raw = swatch()
        self.assertEqual(raster.inspect(raw), dict(mime="image/png", width=96, height=64))
        self.assertEqual(raster.inspect(swatch(w=3000, h=100))["width"], 3000)
        for item in (raw[:14], raw[:-3], raw+b"x", b"\xff\xd8\xff", raw[:22]+b"a"+raw[23:],
                     b"<svg></svg>", b"https://example.org/a.png", swatch(b"\0", 40, 4), swatch(w=13000,h=1)):
            with self.assertRaises(Block):
                raster.inspect(item)
        with self.assertRaises(Block):
            mat.binary("image", "x.jpg", raw)

    def test_no_model_url_or_filename_execution(self):
        for raw in ('{"name":"a.pdf","text":"read attachment"}',
                    '{"name":"p.md","text":"https://example.org/a.md"}', "see https://example.org",
                    '{"name":"../out.txt","text":"file"}', '{"name":"CON.txt","text":"file"}'):
            with self.assertRaises(Block):
                mat.generated("file", raw)
        for name in ("..", "dir/file.md", "C:\\a.txt", "a:ads", "b\u202efile.txt", "b.cmd. ", ".key"):
            with self.assertRaises(Block):
                mat.filename(name)


class Materials(Flow):
    def enable(self, protocol="chat", *features):
        row = self.save(self.profile, auth="none", standalone=True, protocol=protocol, features=list(features))
        self.member.update(profileRevision=row["revision"])

    def sample(self, *steps, attach=False, image=None, include_file=None):
        data = self.form(*steps, attach=attach)
        if image is not False:
            data["plan"]["inputs"].append(dict(id="art", name="Picture", type="image"))
            data["values"]["art"] = upload(self.call, "test.png", image or swatch(), "image")
        if include_file:
            data["plan"]["inputs"].append(dict(id="doc", name="Table", type="file"))
            data["values"]["doc"] = upload(self.call, *include_file)
        return data

    def change(self, name, ident, **kw):
        return self.action(name, step=ident, confirmed=True, **kw)

    def get_bytes(self, run, ident):
        return download(self.call, self.rid, run["selected"][ident])

    def test_snapshot_survives_source_removal_restart_and_archive(self):
        blob = b"\x00\x01\xaa" * 300000
        local = self.base / "fragment.bin"
        local.write_bytes(blob)
        data = self.sample(step("zip", "tool", "p", "art", "doc", type="file", tool="bundle"),
                           include_file=(local.name, local.read_bytes()))
        run = self.begin(data)
        local.unlink()
        self.assertFalse(self.app.staging)
        self.restart()
        result = self.tick("done")
        self.assertFalse(result["calls"])
        self.assertEqual(self.get_bytes(result, "doc"), blob)
        self.assertEqual(self.get_bytes(result, "art"), swatch())
        selected = result["materials"][result["selected"]["zip"]]
        self.assertEqual(selected["uses"], run["selected"])
        with zipfile.ZipFile(io.BytesIO(self.get_bytes(result, "zip"))) as archive:
            self.assertEqual(archive.read("01-material.txt"), b"Selected sample")
            self.assertEqual(archive.read("02-test.png"), swatch())
            self.assertEqual(archive.read("03-fragment.bin"), blob)
            index = json.loads(archive.read("materials.json"))
            self.assertEqual([r["type"] for r in index], ["text", "image", "file"])
            self.assertNotIn(str(self.base), str(index))
        self.assertEqual(self.app.store.db.execute("PRAGMA user_version").fetchone()[0], 10)
        self.assertEqual(self.call("start", **self.req)["id"], run["id"])

    def test_partial_oversize_expired_wrong_type_and_key_blocked(self):
        data = self.sample(step("a", "api", "art"))
        partial = self.call("part", type="image", name="image.png", offset=0, size=48, chunk="YWJj")
        self.assertFalse(partial["complete"])
        for bad in (dict(upload=partial["upload"]), "https://example.org/a.png", {"path":"picture.png"},
                    upload(self.call, "photo.png", swatch())):
            data["values"]["art"] = bad
            self.assertIn("value", {r["code"] for r in self.call("preview", **data)["issues"]})
        for size in (0, mat.MAX_FILE+1, 2):
            with self.assertRaises(Block):
                self.call("part", type="image", name="test.png", offset=0, size=size, chunk="YWJj")
        with self.assertRaises(Block):
            self.call("part", upload=partial["upload"], offset=7, chunk="YWJj")
        self.save(self.profile, auth="memory", credential=self.credential)
        with self.assertRaises(Block):
            upload(self.call, "data.bin", b"\x01" + self.credential.encode())
        with patch.object(studio_files.time, "monotonic", return_value=time.monotonic() + studio_files.TTL + 1):
            with self.assertRaises(Block):
                studio_files.staged(self.app, partial["upload"])
        self.assertFalse(self.srv.calls)

    def test_jpeg_missing_tables_and_bad_component_cannot_be_submitted(self):
        self.enable("chat", "vision")
        valid = gray_jpeg()
        frame = bytes.fromhex("FFD8 FFC0 000B 08 0001 0001 01 01 11 00 FFDA 0008 01 01 00 00 3F 00 00 FFD9")
        for raw in (frame, valid.replace(b"\xff\xdb", b"\xff\xe1"),
                    valid.replace(b"\xff\xc4", b"\xff\xe2"),
                    valid.replace(b"\x01\x11\x00", b"\x01\x11\x01"),
                    valid.replace(b"\x00\x08\x01\x01", b"\x00\x08\x01\x05"),
                    valid.replace(b"\x00\x08\x01\x01\x00", b"\x00\x08\x01\x01\x11")):
            with self.assertRaises(Block):
                upload(self.call, "data.jpg", raw, "image")
        self.assertFalse(self.srv.calls)
        data = self.form(step("a", "api", "art"))
        data["plan"]["inputs"].append(dict(id="art", name="Image", type="image"))
        data["values"]["art"] = upload(self.call, "data.jpeg", valid, "image")
        self.begin(data)
        self.tick("done")
        self.assertIn("data:image/jpeg;base64,", str(self.srv.calls[0]))

    def test_preflight_seal_cannot_change_upload_or_infer_vision_from_model(self):
        data = self.sample(step("a", "api", "art"))
        self.assertIn("inputType", {r["code"] for r in self.call("preview", **data)["issues"]})
        self.enable("chat", "vision")
        proof = self.call("preview", **data)
        self.assertFalse(proof["issues"])
        data["values"]["art"] = upload(self.call, "test.png", swatch(b"\0\1\2"), "image")
        with self.assertRaises(Block):
            self.call("start", **data, seal=proof["seal"], request="c"*32, confirmed=True)
        self.member["model"] = dict(id="other")
        self.assertTrue(self.call("preview", **data)["issues"])
        self.assertFalse(self.srv.calls)

    def test_chat_and_responses_send_selected_snapshot_including_pdf_and_unicode(self):
        pdf = b"%PDF-1.6\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
        for protocol in ("chat", "responses"):
            self.enable(protocol, "vision", "pdf")
            data = self.sample(step("a", "api", "art", "doc"), include_file=("пример.pdf", pdf))
            self.begin(data)
            self.srv.response = completion("fine") if protocol == "chat" else answer("fine") | dict(model="example-model")
            r = self.tick("done")
            self.assertEqual(r["calls"], 1)
            path, body, _ = self.srv.calls[-1]
            self.assertNotIn("Selected sample", str(body))
            if protocol == "chat":
                self.assertEqual(path, "/v1/chat/completions")
                _, picture, file = body["messages"][-1]["content"]
                image = picture["image_url"]["url"]
                file = file["file"]
            else:
                self.assertEqual(path, "/v1/responses")
                _, picture, file = body["input"][0]["content"]
                image = picture["image_url"]
                self.assertEqual(picture["type"], "input_image")
                self.assertEqual(file["type"], "input_file")
                self.assertFalse(body["store"])
            self.assertEqual(base64.b64decode(image.split(",")[-1]), swatch())
            self.assertEqual(file["filename"], "пример.pdf")
            self.assertEqual(base64.b64decode(file["file_data"].split(",")[-1]), pdf)
            self.assertEqual(self.value("a"), "fine")

    def test_incompatible_binary_and_pdf_never_reach_model(self):
        for name, content in (("bytes.dat", b"\0\xff\x11"), ("r.pdf", b"%PDF-1.7\n%%EOF")):
            data = self.sample(step("a", "api", "doc"), include_file=(name, content))
            self.assertIn("inputType", {r["code"] for r in self.call("preview", **data)["issues"]})
        self.begin(self.form(step("m", "manual", type="file"), step("b", "api", "m")))
        self.action("provide", value=upload(self.call, "blob.bin", b"raw-file"))
        self.tick("blocked")
        self.assertFalse(self.srv.calls)

    def test_vision_generation_is_explicit_only_one_b64_image_no_url_fallback(self):
        data = self.form(step("a", "api", "p", type="image"))
        self.assertTrue(self.call("preview", **data)["issues"])
        self.enable("responses", "generate")
        self.begin(data)
        self.srv.response = dict(data=[dict(b64_json=base64.b64encode(swatch()).decode())])
        r = self.tick("done")
        self.assertEqual(self.get_bytes(r, "a"), swatch())
        self.assertEqual(self.srv.calls[0][0], "/v1/images/generations")
        self.assertEqual(set(self.srv.calls[0][1]), {"model","prompt","n"})
        for value in (dict(url="https://example.org/1.png"), dict(b64_json="YWJj")):
            self.begin(data)
            self.srv.response = dict(data=[value])
            r = self.tick()
            self.assertIn(r["state"], ("unknown", "blocked"))
            self.assertNotIn("a", r["selected"])
        self.assertEqual(len(self.srv.calls), 3)

    def test_only_reported_bounded_cost_and_token_counts_appear_in_receipts(self):
        for prices in (["0.000024"], ["bad"], ["2", "7"], []):
            self.srv.prices = prices
            self.srv.response = completion("OK") | dict(usage={"total_tokens": 23, "other": "ignored"})
            self.begin(self.form(step("a", "api", "p")))
            report = self.tick("done")["attempts"][0]["actual"]
            expected = {"tokens": 23}
            if prices == ["0.000024"]:
                expected.update(usd="0.000024")
            self.assertEqual(report["usage"], expected)

    def test_strict_output_and_text_files_keep_literal_contents(self):
        data = self.sample(step("a", "api", "doc", type="file"), step("b", "api", "a", type="json"),
                           image=False, include_file=("raw.csv", "amount\n2.34".encode()))
        self.begin(data)
        self.srv.response = completion('{"name":"out.txt","text":"Three rows"}')
        first = self.tick("ready")
        self.assertIn("2.34", str(self.srv.calls[-1]))
        self.assertEqual(self.get_bytes(first, "a"), b"Three rows")
        self.srv.response = completion("read reply at https://example.org")
        result = self.tick("blocked")
        self.assertIn("Three rows", str(self.srv.calls[-1]))
        self.assertNotIn("b", result["selected"])
        self.assertEqual(result["attempts"][-1]["state"], "rejected")
        self.tick("blocked")
        self.assertEqual(len(self.srv.calls), 2)

    def test_select_old_input_does_not_restore_stale_consumers_without_choice(self):
        self.enable("chat", "vision")
        data = self.sample(step("facts", "api", "p"), step("seen", "api", "art"),
                           step("result", "tool", "facts", "seen"),
                           step("check", "manual", "result", type="evidence"))
        self.begin(data)
        self.tick("ready")
        self.tick("ready")
        self.tick("waiting")
        r = self.action("provide", value='{"status":"passed","details":"Looked at both"}')
        self.assertEqual(r["state"], "approval")
        first = self.action("approve")["selected"]
        other = upload(self.call, "test.png", swatch(b"\xf0\x01\x01"), "image")
        changed = self.change("replace", "art", value=other)
        self.assertEqual(changed["state"], "paused")
        self.assertEqual(set(changed["selected"]), {"p","art","facts"})
        self.assertEqual(changed["selected"]["facts"], first["facts"])
        self.assertEqual(changed["changes"][-1]["invalidated"], [first[x] for x in ("seen", "result", "check")])
        with self.assertRaises(Block):
            self.change("select", "seen", ref=first["seen"])
        self.action("resume")
        after = self.tick("ready")
        self.assertEqual(len(self.srv.calls), 3)
        self.assertEqual(after["materials"][after["selected"]["seen"]]["version"], 2)
        old = self.change("select", "art", ref=first["art"])
        self.assertNotIn("seen", old["selected"])
        self.assertNotIn("check", old["selected"])
        self.change("select", "seen", ref=first["seen"])
        self.change("select", "result", ref=first["result"])
        approved = self.change("select", "check", ref=first["check"])
        self.assertEqual(approved["state"], "approval")
        self.assertEqual(self.action("approve")["selected"], first)
        self.assertEqual(len(self.srv.calls), 3)

    def test_superseded_paid_call_does_not_overwrite_owner_or_auto_dispatch(self):
        self.srv.delay = True
        self.begin(self.form(step("a", "api", "p"), step("b", "api", "a")))
        workers = []
        with self.app.store.mutex:
            scenarios.dispatch(self.app, workers)
        self.assertTrue(self.srv.entered.wait(5))
        initial = self.run_view("sending")
        try:
            self.change("replace", "a", value="Choice from owner")
            self.tick("sending", wait=False)
            with self.assertRaises(Block):
                self.action("replace", step="a", confirmed=True, value="stale", rev=initial["rev"])
            self.assertEqual(len(self.srv.calls), 1)
        finally:
            self.srv.release.set()
            workers[0].join(6)
        result = self.tick("paused")
        self.assertEqual(result["attempts"][-1]["state"], "discarded")
        self.assertEqual(result["calls"], 1)
        self.assertEqual(self.value("a"), "Choice from owner")
        self.action("resume")
        self.tick("done")
        self.assertIn("Choice from owner", str(self.srv.calls[-1]))
        self.assertNotIn("Check the second line", str(self.srv.calls[-1]))

    def test_superseded_unknown_outcome_requires_confirmation_even_after_restart(self):
        self.srv.delay = self.srv.disappear = True
        self.begin(self.form(step("a", "api", "p")))
        workers = []
        with self.app.store.mutex:
            scenarios.dispatch(self.app, workers)
        self.assertTrue(self.srv.entered.wait(5))
        try:
            self.change("replace", "p", value="Input B")
        finally:
            self.srv.release.set()
            workers[0].join(6)
        self.restart()
        self.tick("unknown")
        with self.assertRaises(Block):
            self.action("resolve", confirmed=True, note="invoiced", value="Stale reply")
        self.action("resolve", confirmed=True, note="invoiced")
        self.tick("paused")
        self.assertEqual(len(self.srv.calls), 1)

    def test_inherited_restriction_after_local_assembly_and_manual_edit(self):
        self.begin(self.form(step("a", "tool", "p"), step("b", "manual", "a"), step("c", "api", "b")))
        first = self.tick("waiting")
        self.action("provide", value="Abstract")
        self.change("replace", "b", value="Revised abstract")
        self.change("access", "p", ref=first["selected"]["p"], allowed=False)
        self.restart()
        with self.assertRaisesRegex(Block, "производных"):
            self.action("resume")
        self.assertFalse(self.srv.calls)
        self.change("access", "p", ref=first["selected"]["p"], allowed=True)
        self.action("resume")
        self.tick("done")
        self.assertNotIn("Selected sample", str(self.srv.calls))
        self.assertIn("Revised abstract", str(self.srv.calls))

    def test_producer_grant_must_still_exist_for_derivative(self):
        self.begin(self.form(step("a", "api", "p"), step("b", "tool", "a"), step("c", "manual", "b"),
                             step("d", "api", "c"), attach=True))
        self.tick("ready")
        self.tick("waiting")
        self.save(self.profile, auth="none", roots=[])
        with self.assertRaises(Block):
            self.action("provide", value="Private derivative")
        self.assertEqual(len(self.srv.calls), 1)
