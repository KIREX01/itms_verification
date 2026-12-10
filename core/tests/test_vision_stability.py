"""Simultaneous uploads: no reading request is dropped, status never leaks, counts never collide."""
import threading
import time
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase

from core.models import EvidenceImage, IngestionBatch, VehicleInstallationPair
from core.services import pipeline_runner as pr
from core.services import vault_service


class RunnerQueueTests(TestCase):
    def setUp(self):
        self.runner = pr.PipelineRunner()
        self.calls, self.gate = [], threading.Event()

        def fake_cmd(args, out, err):
            self.calls.append(list(args))
            self.gate.wait(5)
        p = mock.patch.object(pr, "run_management_command", side_effect=fake_cmd)
        p.start()
        self.addCleanup(p.stop)

    def _wait_idle(self):
        for _ in range(200):
            if not self.runner.get_status()["running"]:
                return
            time.sleep(0.02)
        self.fail("runner never finished")

    def test_busy_reader_queues_batches_in_order_without_duplicates(self):
        self.assertEqual(self.runner.request_batch("B1"), "started")
        self.assertEqual(self.runner.request_batch("B2"), "queued")
        self.assertEqual(self.runner.request_batch("B3"), "queued")
        self.assertEqual(self.runner.request_batch("B2"), "queued")   # already waiting: not added twice
        self.assertTrue(self.runner.is_waiting("B3"))
        self.assertFalse(self.runner.start_pipeline("vision"))        # manual unscoped run still refused
        self.gate.set()
        self._wait_idle()
        batches = [next(a for a in c if a.startswith("--batch=")) for c in self.calls]
        self.assertEqual(batches, ["--batch=B1", "--batch=B2", "--batch=B3"])
        self.assertNotIn("--include-needs-review", self.calls[0])     # phone runs don't re-read reviewed photos
        self.assertFalse(self.runner.is_waiting("B3"))

    def test_running_never_drops_between_queued_jobs(self):
        seen = []
        orig = self.runner._run_worker

        def spy(*a, **k):
            orig(*a, **k)
            seen.append(self.runner.get_status()["running"])
        self.runner._run_worker = spy
        self.runner.request_batch("B1")
        self.runner.request_batch("B2")
        self.gate.set()
        self._wait_idle()
        self.assertEqual(seen, [True, False])   # still "running" after B1 because B2 follows


class StatusScopeTests(TestCase):
    def test_other_peoples_batch_logs_are_hidden(self):
        owner = User.objects.create_user("own", password="x")
        other = User.objects.create_user("oth", password="x")
        IngestionBatch.objects.create(batch_id="B-OWN", operator=owner)
        status = {"running": True, "batch_id": "B-OWN", "task_type": "vision", "stage": "JOINT_VISION",
                  "logs": [{"text": "Pair #1 Plate=UAA111A"}], "message": "Phase 2", "user_id": 1}
        c = Client()
        c.force_login(other)
        with mock.patch.object(pr.runner, "get_status", return_value=dict(status)), \
                mock.patch("core.services.account_scope.scope_for_user", return_value=(frozenset(), other.pk, frozenset())):
            data = c.get("/api/pipeline/status/", secure=True).json()
        self.assertEqual(data["logs"], [])
        self.assertIsNone(data["batch_id"])
        self.assertTrue(data["other_batch"])
        self.assertNotIn("user_id", data)
        c.force_login(owner)
        with mock.patch.object(pr.runner, "get_status", return_value=dict(status)), \
                mock.patch("core.services.account_scope.scope_for_user", return_value=(frozenset(), owner.pk, frozenset())):
            data = c.get("/api/pipeline/status/?batch_id=B-OWN", secure=True).json()
        self.assertEqual(data["batch_id"], "B-OWN")
        self.assertEqual(len(data["logs"]), 1)


class CaptureTests(TestCase):
    def test_batch_counter_increments_in_the_database(self):
        batch = IngestionBatch.objects.create(batch_id="B-CNT")
        stale = IngestionBatch.objects.get(pk=batch.pk)
        vault_service._bump_batch(batch, "ingested_count", True)
        vault_service._bump_batch(stale, "ingested_count", True)   # a stale copy no longer loses a count
        batch.refresh_from_db()
        self.assertEqual((batch.total_files, batch.ingested_count), (2, 2))

    def test_conveyor_pair_keeps_operator_and_completes_once(self):
        user = User.objects.create_user("cam", password="x")
        batch = IngestionBatch.objects.create(batch_id="B-CONV", operator=user, facility_code="EAGLE")
        imgs = [EvidenceImage.objects.create(batch=batch, file_hash=c * 64, original_source_path=f"{c}.jpg",
                                             vault_file=f"v/{c}.jpg", orientation=o)
                for c, o in (("a", "FRONT"), ("b", "REAR"))]
        p1, done1 = vault_service.link_or_create_conveyor_pair("bike-123456", imgs[0], "FRONT")
        p2, done2 = vault_service.link_or_create_conveyor_pair("bike-123456", imgs[1], "REAR")
        self.assertEqual(p1.pk, p2.pk)
        self.assertEqual((done1, done2), (False, True))
        p2.refresh_from_db()
        self.assertEqual((p2.operator_id, p2.facility_code), (user.pk, "EAGLE"))
        self.assertEqual(VehicleInstallationPair.objects.count(), 1)

    def test_sweep_queues_stale_unread_batches_once(self):
        from datetime import timedelta

        from django.utils import timezone

        from core.services import outbox_daemon
        batch = IngestionBatch.objects.create(batch_id="B-STALE")
        img = EvidenceImage.objects.create(batch=batch, file_hash="c" * 64, original_source_path="c.jpg",
                                           vault_file="v/c.jpg", orientation="FRONT")
        EvidenceImage.objects.filter(pk=img.pk).update(ingested_at=timezone.now() - timedelta(minutes=5))
        outbox_daemon._SWEPT.clear()
        with mock.patch.object(pr.runner, "request_batch") as req, \
                mock.patch.object(pr.runner, "is_waiting", return_value=False):
            self.assertEqual(outbox_daemon.sweep_unread_photos(), ["B-STALE"])
            self.assertEqual(outbox_daemon.sweep_unread_photos(), [])   # not again within 10 minutes
        req.assert_called_once_with("B-STALE", "full_pipeline", light=True)
