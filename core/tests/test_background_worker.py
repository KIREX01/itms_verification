"""Separate background worker: jobs survive restarts, the web side only queues and reads."""
import os
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from core.models import BackgroundServiceState, VisionJob
from core.services import background
from core.services import pipeline_runner as pr


class DbRunnerTests(TestCase):
    def setUp(self):
        self.runner = pr.DbPipelineRunner()
        p = mock.patch.object(pr, "run_management_command", side_effect=lambda args, out, err: out.write("Phase 2: x\n"))
        self.cmd = p.start()
        self.addCleanup(p.stop)

    def test_queue_dedupes_and_survives_as_rows(self):
        self.assertEqual(self.runner.request_batch("B1"), "started")
        self.assertEqual(self.runner.request_batch("B2"), "queued")
        self.assertEqual(self.runner.request_batch("B2"), "queued")
        self.assertEqual(VisionJob.objects.count(), 2)
        self.assertTrue(self.runner.is_waiting("B2"))
        self.assertFalse(self.runner.start_pipeline("vision"))
        st = self.runner.get_status()
        self.assertTrue(st["running"])
        self.assertEqual(st["queued"], 2)

    def test_worker_runs_jobs_in_order_and_records_the_result(self):
        self.runner.request_batch("B1")
        self.runner.request_batch("B2", light=False)
        self.assertTrue(pr.run_next_job())
        self.assertTrue(pr.run_next_job())
        self.assertFalse(pr.run_next_job())
        batches = [next(a for a in c.args[0] if a.startswith("--batch=")) for c in self.cmd.call_args_list]
        self.assertEqual(batches, ["--batch=B1", "--batch=B2"])
        self.assertNotIn("--include-needs-review", self.cmd.call_args_list[0].args[0])
        self.assertIn("--include-needs-review", self.cmd.call_args_list[1].args[0])
        self.assertEqual(list(VisionJob.objects.values_list("status", flat=True)), ["DONE", "DONE"])
        st = self.runner.get_status()
        self.assertFalse(st["running"])
        self.assertTrue(any("Phase 2" in l["text"] for l in st["logs"]))

    def test_interrupted_job_goes_back_to_the_queue(self):
        VisionJob.objects.create(batch_id="B9", status="RUNNING")
        self.assertEqual(pr.requeue_interrupted_jobs(), 1)
        self.assertEqual(VisionJob.objects.get().status, "QUEUED")

    def test_worker_process_reads_plates_in_process(self):
        with mock.patch.dict(os.environ, {"CLOSE_WORKER_PROCESS": "1"}), \
                mock.patch("django.conf.settings.IS_TESTING", False, create=True):
            self.assertFalse(pr._use_subprocess())


class BackgroundServiceTests(TestCase):
    def test_requests_are_queued_then_run_by_the_worker(self):
        daemon = mock.MagicMock()
        daemon.get_status.return_value = {"is_running": True, "last_result": {"message": "ok"}}
        daemon.status.return_value = {"running": True}
        with mock.patch.dict(os.environ, {"CLOSE_BACKGROUND_WORKER": "external"}), \
                mock.patch.object(background, "_daemon", return_value=daemon), \
                mock.patch("threading.Thread") as thread:
            res = background.request("order_sync", "trigger_sync", force=True)
            self.assertTrue(res["queued"])
            daemon.trigger_sync.assert_not_called()          # the web process never runs it
            self.assertEqual(background.daemon_status("order_sync")["last_result"]["success"], False)  # no worker yet
            background.publish_and_run_pending()             # the worker
            target, args = thread.call_args.kwargs["target"], thread.call_args.kwargs["args"]
            target(*args)
            daemon.trigger_sync.assert_called_once_with(force=True)
            self.assertTrue(background.daemon_status("order_sync")["is_running"])
            self.assertEqual(BackgroundServiceState.objects.get(name="order_sync").pending, [])
            BackgroundServiceState.objects.filter(name="order_sync").update(
                updated_at=timezone.now() - timedelta(minutes=5))
            self.assertFalse(background.daemon_status("order_sync")["is_running"])   # worker went quiet

    def test_unknown_actions_are_refused(self):
        with self.assertRaises(ValueError):
            background.request("order_sync", "delete_everything")

    def test_without_external_worker_everything_runs_in_process(self):
        daemon = mock.MagicMock()
        with mock.patch.dict(os.environ, {"CLOSE_BACKGROUND_WORKER": ""}), \
                mock.patch.object(background, "_daemon", return_value=daemon):
            background.request("kit_sync", "trigger_sync", force=True)
        daemon.trigger_sync.assert_called_once_with(force=True)
        self.assertFalse(BackgroundServiceState.objects.exists())


class RunWorkerCommandTests(TestCase):
    def test_once_runs_queued_jobs_and_exits(self):
        from io import StringIO

        from django.core.management import call_command
        VisionJob.objects.create(batch_id="B-CMD", status="RUNNING")   # interrupted by a stop
        with mock.patch.dict(os.environ, {}), \
                mock.patch.object(pr, "run_management_command", return_value=None):
            out = StringIO()
            call_command("run_worker", "--once", stdout=out)
        self.assertIn("Re-queued 1", out.getvalue())
        self.assertEqual(VisionJob.objects.get().status, "DONE")
