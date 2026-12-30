"""SP07–SP10. One loopback recipient, real MP4 decoding, no network dependency."""

import os
import re
import unittest
import uuid
from unittest.mock import patch

from tests.material_fixture import swatch
from tests.media_fixture import MediaFlow, clip
from tests.test_scenarios import step
from workbench import initiative_roots, resources, scenarios, studio_actions as ops, studio_remote
from workbench.paths import Block


@unittest.skipUnless(os.environ.get("STOLZ_FFMPEG"), "optional local decoder")
class Remote(MediaFlow):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(studio_remote, "INTERVAL", 0))
        self.configure(ops.MOVIE, ops.FRAME, billing={"group": "film", "daily": 3}, videoCancel=True)
        self.movie, self.image = clip(), swatch(w=1280, h=720)
        self.log = []
        self.disconnect = self.expired = self.foreign = self.hold = ""
        self.srv.response = self.provider

    def provider(self, method, path, body, headers):
        self.log.append((method, path))
        self.srv.code, self.srv.mime = 200, "application/json"
        if path == self.disconnect:
            return False
        if path == self.hold:
            self.srv.entered.set()
            self.srv.release.wait(8)
        if path == self.expired:
            self.srv.code = 410
            return {}
        if path == self.foreign:
            return {"id": "job1", "status": "completed", "url": "https://invalid.example/private?token=redacted"}
        job = dict(model="example-model", id="job1", seconds="4", size="1280x720", object="video")
        if path == "/v1/files":
            name = re.search(rb'filename="([^"]+)"', body)[1].decode()
            return dict(id="file-test", object="file", purpose="vision", bytes=len(self.image), filename=name)
        if path == "/v1/files/file-test":
            return dict(id="file-test", deleted=True)
        if path == "/v1/videos":
            return dict(job, status="queued")
        if path == "/v1/videos/job1":
            return dict(job, status="completed")
        if path == "/v1/videos/job1/cancel":
            return dict(job, status="cancelled")
        if path == "/v1/videos/job1/content":
            self.srv.mime = "video/mp4"
            return self.movie
        return {}

    def status_of(self, state=None):
        return self.run_view(state)["attempts"][0]["remote"]

    def pool(self):
        return self.api("profiles")["profiles"][0]["balance"]

    def start_thread(self):
        self.srv.entered.clear()
        jobs = []
        with self.app.store.mutex:
            scenarios.dispatch(self.app, jobs)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(self.srv.entered.wait(5))
        return jobs[0]

    def finish_thread(self, worker):
        self.srv.release.set()
        worker.join(timeout=8)
        self.assertFalse(worker.is_alive())

    def test_wait_releases_slot_keeps_task_and_tree_restart_never_reorders(self):
        self.begin(self.form_for(ops.MOVIE, attach=True))
        self.tick("remote")
        self.assertEqual(self.pool()["held"], 1)
        self.assertFalse(self.app.active)
        self.assertTrue(initiative_roots.uncertain(self.app, self.task()))
        self.assertTrue(resources.retained(self.task()))
        with self.assertRaises(Block):
            self.app.idle()
        self.assertIsNone(resources.acquire(dict(self.task(), id=uuid.uuid4().hex), self.home))
        with self.assertRaises(Block):
            self.app.api_steps.available(self.task())
        with self.assertRaises(Block):
            self.app.control(self.id, "cancel")
        self.restart()
        self.tick("remotePaused")
        self.assertEqual(self.log, [("POST", "/v1/videos")])
        self.assertEqual(self.status_of()["jobId"], "job1")
        rev = self.run_view()["rev"]
        self.action("continueRemote", confirmed=True, rev=rev)
        with self.assertRaises(Block):
            self.action("continueRemote", confirmed=True, rev=rev)
        self.hold = "/v1/videos/job1"
        worker = self.start_thread()
        self.tick("polling")
        self.finish_thread(worker)
        self.assertEqual(self.status_of("remote")["stage"], "download")
        self.tick("done")
        self.assertEqual(self.bytes_for("act"), self.movie)
        self.assertEqual(self.pool()["spent"], 1)
        self.assertEqual(self.log, [("POST", "/v1/videos"), ("GET", "/v1/videos/job1"),
                                    ("GET", "/v1/videos/job1/content")])
        self.assertNotIn("studioReservation", self.task())
        self.assertFalse(initiative_roots.uncertain(self.app, self.task()))

    def test_standalone_shutdown_between_polls_and_after_restart(self):
        self.app.control(self.id, "cancel")  # Retire the unrelated task created by the fixture.
        self.app.idle()
        self.begin(self.form_for(ops.MOVIE))
        self.tick("remote")
        self.assertFalse(self.app.active)
        with self.assertRaises(Block):
            self.app.shutdown_idle()
        self.restart()
        self.tick("remotePaused")
        with self.assertRaises(Block):
            self.app.shutdown_idle()
        self.action("continueRemote", confirmed=True)
        self.tick("remote")
        self.tick("done")
        self.app.idle()

    def test_confirmed_service_stop_never_reorders_or_assumes_cancellation(self):
        from tests.test_service_control import stop

        self.begin(self.form_for(ops.MOVIE, attach=True))
        self.tick("remote")
        card = stop(self.app)
        self.assertEqual(card["counts"]["transfers"], 1)
        self.restart()
        self.tick("remotePaused")
        self.assertEqual(self.status_of()["jobId"], "job1")
        self.assertEqual(self.log, [("POST", "/v1/videos")])
        self.assertTrue(self.task()["studioReservation"])

    def test_ready_pipeline_requires_explicit_resume_after_service_stop(self):
        from tests.test_service_control import stop

        self.begin(self.form_for(ops.MOVIE))
        card = stop(self.app)
        self.assertEqual(card["counts"]["scenarios"], 1)
        self.restart()
        self.tick("paused")
        self.assertFalse(self.log)
        self.action("resume")
        self.tick("remote")
        self.assertEqual(self.log, [("POST", "/v1/videos")])

    def test_interrupted_order_without_number_holds_queue_until_resolution(self):
        self.disconnect = "/v1/videos"
        self.begin(self.form_for(ops.MOVIE, attach=True))
        self.tick("unknown")
        self.restart()
        self.assertEqual(self.status_of()["generation"], "unknown")
        with self.assertRaises(Block):
            self.app.idle()
        with self.assertRaises(Block):
            self.action("resume")
        self.tick("unknown")
        self.assertEqual(len(self.log), 1)
        self.assertEqual(self.pool()["held"], 1)
        self.action("resolve", confirmed=True, note="Checked external record")
        self.assertNotIn("studioReservation", self.task())
        self.assertEqual(self.pool()["spent"], 1)

    def test_frame_upload_validated_then_revoked_cannot_create_or_delete(self):
        self.begin(self.form_for(ops.FRAME, self.image))
        view = self.tick("remote")
        self.assertEqual(self.status_of()["upload"], "received")
        self.assertIn(self.image, self.srv.calls[0][1])
        self.action("access", step="p", ref=view["selected"]["p"], allowed=False, confirmed=True)
        self.tick("unknown")
        self.assertEqual(self.status_of()["deletion"], "pending")
        self.assertEqual(self.log, [("POST", "/v1/files")])
        self.assertEqual(self.pool()["held"], 1)
        self.action("resolve", confirmed=True, note="File handled externally")
        self.run_view("stopped")

    def test_start_frame_after_profile_change_is_not_allowed(self):
        self.begin(self.form_for(ops.FRAME, self.image))
        self.tick("remote")
        self.configure(ops.MOVIE)
        self.tick("remotePaused")
        self.assertEqual(self.log, [("POST", "/v1/files")])
        self.action("stop", confirmed=True)
        self.assertEqual(self.status_of()["upload"], "received")
        self.run_view("unknown")

    def test_complete_frame_receipts_and_delete_only_owned_upload(self):
        self.begin(self.form_for(ops.FRAME, self.image))
        for phase in ("order", "status", "remove", "download"):
            self.tick("remote")
            self.assertEqual(self.status_of()["stage"], phase)
        run = self.tick("done")
        self.assertEqual(self.srv.calls[1][1]["input_reference"], {"file_id": "file-test"})
        self.assertEqual(self.log[3], ("DELETE", "/v1/files/file-test"))
        self.assertEqual(self.status_of()["deletion"], "deleted")
        self.assertEqual(run["calls"], 1)
        self.assertEqual(self.bytes_for("act"), self.movie)

    def test_cancel_loss_blocks_competing_worker_and_late_files(self):
        self.disconnect = "/v1/videos/job1/cancel"
        self.begin(self.form_for(ops.MOVIE, attach=True, next_step=True))
        self.tick("remote")
        self.action("cancelRemote", confirmed=True)
        self.tick("unknown")
        self.restart()
        self.tick("unknown")
        self.assertEqual(self.status_of()["cancel"], "unknown")
        self.assertTrue(initiative_roots.uncertain(self.app, self.task()))
        self.assertEqual(self.pool()["held"], 1)
        with self.assertRaises(Block):
            self.action("resolve", confirmed=True, note="Checked", value="late")
        self.action("resolve", confirmed=True, note="Checked cancellation")
        self.assertEqual(self.run_view("stopped")["selected"].keys(), {"p"})
        self.assertEqual(len(self.log), 2)

    def test_cancel_confirmed_excludes_retrieval_and_chaining(self):
        self.begin(self.form_for(ops.MOVIE, next_step=True))
        self.tick("remote")
        self.action("cancelRemote", confirmed=True)
        self.tick("stopped")
        self.assertEqual(self.status_of()["cancel"], "cancelled")
        self.assertNotIn("act", self.run_view()["selected"])
        self.assertEqual(len(self.log), 2)

    def test_stop_during_content_transfer_no_implicit_publish(self):
        self.begin(self.form_for(ops.MOVIE, next_step=True))
        self.tick("remote")
        self.tick("remote")
        self.hold = "/v1/videos/job1/content"
        worker = self.start_thread()
        self.action("stop", confirmed=True)
        self.finish_thread(worker)
        self.assertNotIn("act", self.run_view("unknown")["selected"])
        self.assertEqual(self.pool()["held"], 1)
        self.assertEqual(len(self.log), 3)

    def test_get_retry_only_with_same_id_and_confirmation(self):
        self.disconnect = "/v1/videos/job1/content"
        self.begin(self.form_for(ops.MOVIE))
        self.tick("remote")
        self.tick("remote")
        self.tick("remotePaused")
        self.assertEqual(self.status_of()["retrieval"], "interrupted")
        self.disconnect = ""
        self.action("continueRemote", confirmed=True)
        self.tick("done")
        self.assertEqual(sum(m == "POST" for m, _ in self.log), 1)
        self.assertEqual(self.log[-1], self.log[-2])

    def test_expired_result_or_unsafe_recipient_cannot_issue_second_order(self):
        self.foreign = "/v1/videos/job1"
        self.begin(self.form_for(ops.MOVIE))
        self.tick("remote")
        self.tick("remotePaused")
        self.assertNotIn("invalid.example", str(self.run_view()))
        self.foreign = ""
        self.expired = "/v1/videos/job1/content"
        self.action("continueRemote", confirmed=True)
        self.tick("remote")
        self.tick("unknown")
        with self.assertRaises(Block):
            self.action("resume")
        self.assertEqual(sum(m == "POST" for m, _ in self.log), 1)

    def test_wrong_duration_or_required_audio_never_fills_result(self):
        self.begin(self.form_for(ops.MOVIE, opts={"sound": "required"}))
        self.tick("remote")
        self.tick("remote")
        self.assertNotIn("act", self.tick("remotePaused")["selected"])
        self.movie = clip(audio=True, seconds=2)
        self.action("continueRemote", confirmed=True)
        self.assertNotIn("act", self.tick("remotePaused")["selected"])

    def test_an_independent_task_can_run_during_remote_wait(self):
        self.app.configure(1)
        with patch.object(studio_remote, "INTERVAL", 360):
            self.begin(self.form_for(ops.MOVIE, attach=True))
            self.tick("remote")
        first = self.rid
        self.begin(self.form(step("join", "tool", "p")))
        self.tick("done")
        self.assertEqual(self.call("run", id=first)["state"], "remote")
        self.assertEqual(len(self.log), 1)
