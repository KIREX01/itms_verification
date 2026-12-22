"""Tests for centralized sequential application logging (logs/itms.log) and request correlation."""
import logging
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from backoffice import server_ops
from core.middleware.activity_log_middleware import ActivityLogMiddleware
from core.services import app_logging


class AppLoggingUnitTests(TestCase):
    def test_event_logs_structured_fields_and_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "logs" / "itms.log"
            handler = app_logging.SafeRotatingFileHandler(log_path, maxBytes=1024 * 64, backupCount=2)
            handler.addFilter(app_logging.AppContextFilter())
            handler.setFormatter(
                logging.Formatter("%(asctime)s [%(levelname)s] [req:%(req_id)s op:%(actor)s bond:%(bond)s] %(message)s")
            )
            test_logger = logging.getLogger("itms.queue")
            orig_level = test_logger.level
            test_logger.setLevel(logging.INFO)
            test_logger.addHandler(handler)
            try:
                tokens = app_logging.set_log_context(req_id="req12345", actor="a.gerrad@itms-ug.com", bond="EAGLE")
                try:
                    app_logging.event(
                        "QUEUE",
                        "Pair approved",
                        pair_id=42,
                        plate="UMA989RP",
                        api_token="super-secret-token",
                        password="hidden-password",
                    )
                finally:
                    app_logging.reset_log_context(tokens)
                handler.flush()
            finally:
                test_logger.removeHandler(handler)
                handler.close()
                test_logger.setLevel(orig_level)

            content = log_path.read_text(encoding="utf-8")
            self.assertIn("[req:req12345 op:a.gerrad@itms-ug.com bond:EAGLE]", content)
            self.assertIn("[QUEUE] Pair approved", content)
            self.assertIn("plate=UMA989RP", content)
            self.assertIn("api_token=[REDACTED]", content)
            self.assertIn("password=[REDACTED]", content)
            self.assertNotIn("super-secret-token", content)
            self.assertNotIn("hidden-password", content)

    def test_activity_middleware_logs_mutations_errors_and_unhandled_exceptions(self):
        rf = RequestFactory()
        user = User.objects.create_user("log_op", "log.op@itms-ug.com", "Str0ng-pass!")

        with self.assertLogs("itms.http", level="INFO") as captured:
            # 1. Mutating POST logs INFO + sets X-Request-ID
            mw = ActivityLogMiddleware(lambda req: HttpResponse("ok", status=200))
            req_post = rf.post("/api/pairs/1/action/")
            req_post.user = user
            resp = mw(req_post)
            self.assertTrue(resp.get("X-Request-ID"))

            # 2. Failed request logs WARNING
            mw_err = ActivityLogMiddleware(lambda req: HttpResponse("bad", status=400))
            req_bad = rf.post("/api/mobile/upload/")
            req_bad.user = user
            mw_err(req_bad)

            # 3. Unhandled exception logs ERROR + stack trace
            req_boom = rf.get("/api/orders/")
            req_boom.user = user
            mw.process_exception(req_boom, RuntimeError("Boom during lookup"))

        joined = "\n".join(captured.output)
        self.assertIn("[HTTP] POST /api/pairs/1/action/ -> 200", joined)
        self.assertIn("[HTTP] POST /api/mobile/upload/ -> 400", joined)
        self.assertIn("Unhandled RuntimeError on GET /api/orders/: Boom during lookup", joined)

    def test_server_ops_reads_application_log_tail(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            (base / "logs").mkdir(parents=True, exist_ok=True)
            (base / "logs" / "itms.log").write_text("line1\n[QUEUE] Pair approved\n", encoding="utf-8")
            with self.settings(BASE_DIR=base):
                tail = server_ops.read_log_tail("app", lines=10)
            self.assertTrue(tail["exists"])
            self.assertEqual(tail["lines"], ["line1", "[QUEUE] Pair approved"])

    def test_system_services_emit_app_logs_for_email_outbox_and_stock_monitor(self):
        from core.services import email_service
        from core.services.outbox_daemon import OfflineOutboxDaemon

        with patch("core.services.email_service.requests.post") as mock_post:
            mock_post.return_value.status_code = 200
            mock_post.return_value.json.return_value = {"id": "re_123"}
            with self.assertLogs("itms.email", level="INFO") as cap_email:
                ok, _detail = email_service._send_via_resend({"to": "a@example.com"}, kind="stock_report")
            self.assertTrue(ok)
            self.assertIn("[EMAIL] Sent via Resend", "\n".join(cap_email.output))

        daemon = OfflineOutboxDaemon()
        with patch("core.services.outbox_daemon.sweep_unread_photos", return_value=["BATCH-LOG-1"]), \
             patch("core.services.email_service.flush_email_outbox", return_value={"sent": 0, "waiting": 0, "gave_up": 0}):
            with self.assertLogs("itms.outbox", level="INFO") as cap_outbox:
                daemon.tick()
            self.assertIn("[OUTBOX] Swept unread photos for plate reader", "\n".join(cap_outbox.output))

    def test_safe_rotating_handler_handles_permission_error_quietly(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "logs" / "itms.log"
            handler = app_logging.SafeRotatingFileHandler(log_path)
            record = logging.LogRecord("itms.test", logging.INFO, __file__, 1, "hello", (), None)
            with patch.object(logging.handlers.RotatingFileHandler, "emit", side_effect=PermissionError("denied")):
                handler.emit(record)
            self.assertTrue(handler._open_failed_perm)
            handler.close()
