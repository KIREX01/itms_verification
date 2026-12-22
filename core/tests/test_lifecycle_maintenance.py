"""
Unit tests for CLOSE Copilot lifecycle control & maintenance mode.
- Verifies config_service maintenance mode toggling and HTML compilation.
- Verifies MaintenanceModeMiddleware response behavior (HTML vs JSON vs bypass).
- Verifies itms_ctl management command subactions (status, maintenance, switch).
"""
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from core.services import config_service


class LifecycleMaintenanceTests(TestCase):
    def setUp(self):
        self.http_client = Client()
        self.user = User.objects.create_user(username="testop", password="password123")
        self.http_client.login(username="testop", password="password123")
        # Ensure maintenance mode is off initially
        config_service.set_maintenance_mode(False)

    def tearDown(self):
        config_service.set_maintenance_mode(False)
        flag = config_service.get_maintenance_flag_path()
        if flag.is_file():
            flag.unlink()

    def test_set_maintenance_mode_compiles_html_and_sets_flag(self):
        config_service.set_maintenance_mode(
            enabled=True,
            title="Custom Maintenance Title",
            message="We are updating database indices.",
            estimated_duration="20 minutes",
            contact_support="help@kirex.online",
            retry_after_seconds=45,
        )

        self.assertTrue(config_service.is_maintenance_enabled())
        self.assertTrue(config_service.get_maintenance_flag_path().is_file())

        m_cfg = config_service.get_maintenance_config()
        self.assertTrue(m_cfg["enabled"])
        self.assertEqual(m_cfg["title"], "Custom Maintenance Title")
        self.assertEqual(m_cfg["message"], "We are updating database indices.")
        self.assertEqual(m_cfg["estimated_duration"], "20 minutes")
        self.assertEqual(m_cfg["contact_support"], "help@kirex.online")
        self.assertEqual(m_cfg["retry_after_seconds"], 45)

        # Verify static file contains custom title
        tpl_path = config_service._get_project_root() / "templates" / "maintenance.html"
        self.assertTrue(tpl_path.is_file())
        content = tpl_path.read_text(encoding="utf-8")
        self.assertIn("Custom Maintenance Title", content)
        self.assertIn("We are updating database indices.", content)
        self.assertIn("20 minutes", content)

    def test_maintenance_middleware_returns_503_html(self):
        config_service.set_maintenance_mode(
            enabled=True,
            title="Scheduled Maintenance Notice",
            message="Server undergoing migration.",
        )

        resp = self.http_client.get("/")
        self.assertEqual(resp.status_code, 503)
        self.assertIn("text/html", resp["Content-Type"])
        self.assertIn(b"Scheduled Maintenance Notice", resp.content)
        self.assertIn(b"Server undergoing migration", resp.content)

    def test_maintenance_middleware_returns_503_json_for_api(self):
        config_service.set_maintenance_mode(enabled=True)

        resp = self.http_client.get("/api/stock/reconciliation/")
        self.assertEqual(resp.status_code, 503)
        self.assertIn("application/json", resp["Content-Type"])
        data = resp.json()
        self.assertTrue(data.get("maintenance"))
        self.assertIn("scheduled maintenance", data.get("error").lower())

    def test_maintenance_query_param_bypass_removed(self):
        config_service.set_maintenance_mode(enabled=True)

        # The unauthenticated ?bypass_maintenance=1 escape hatch no longer exists.
        resp = self.http_client.get("/?bypass_maintenance=1")
        self.assertEqual(resp.status_code, 503)
        resp2 = self.http_client.get("/")
        self.assertEqual(resp2.status_code, 503)

    def test_maintenance_superuser_bypass_and_login_reachable(self):
        from django.contrib.auth.models import User
        config_service.set_maintenance_mode(enabled=True)

        # Login page stays reachable so an administrator can sign in.
        self.assertNotEqual(self.http_client.get("/login/").status_code, 503)

        admin = User.objects.create_superuser("maint_admin", "maint@example.com", "pw-Strong-123")
        self.http_client.force_login(admin)
        self.assertNotEqual(self.http_client.get("/").status_code, 503)

        operator = User.objects.create_user("maint_op", "op@example.com", "pw-Strong-123")
        self.http_client.force_login(operator)
        self.assertEqual(self.http_client.get("/").status_code, 503)

    def test_maintenance_allows_backoffice_and_platform_admin(self):
        from governance.models import AccountState

        config_service.set_maintenance_mode(enabled=True)

        # Backoffice routes (including 2FA) must never return 503 during maintenance.
        self.assertNotEqual(self.http_client.get("/backoffice/").status_code, 503)
        self.assertNotEqual(self.http_client.get("/backoffice/2fa/").status_code, 503)

        # Active platform admin (superuser) bypasses 503, while a suspended one does not.
        padmin = User.objects.create_superuser("platform_admin_maint", "pa@example.com", "pw-Strong-123")
        self.http_client.force_login(padmin)
        self.assertNotEqual(self.http_client.get("/").status_code, 503)

        AccountState.objects.update_or_create(user=padmin, defaults={"status": AccountState.Status.SUSPENDED})
        self.assertEqual(self.http_client.get("/").status_code, 503)

    def test_server_ops_health_logs_and_stop_guard(self):
        from backoffice import server_ops

        health = server_ops.get_server_health()
        self.assertIn("disk", health)
        self.assertGreater(health["disk"]["total_gb"], 0)
        self.assertIn("units", health)

        log_res = server_ops.read_log_tail("web", lines=50)
        self.assertEqual(log_res["key"], "web")
        with self.assertRaises(ValueError):
            server_ops.read_log_tail("../../etc/passwd", lines=10)

        # Stopping web service must be blocked unless maintenance mode is enabled.
        config_service.set_maintenance_mode(False)
        with self.assertRaises(ValueError):
            server_ops.run_host_action("stop_web")

    def test_maintenance_request_does_not_rewrite_template_files(self):
        from unittest.mock import patch
        config_service.set_maintenance_mode(enabled=True)
        with patch("pathlib.Path.write_text") as mock_write:
            self.http_client.get("/")
        mock_write.assert_not_called()

    def test_itms_ctl_maintenance_subaction(self):
        out = StringIO()
        call_command("itms_ctl", "maintenance", "on", stdout=out)
        self.assertTrue(config_service.is_maintenance_enabled())
        self.assertIn("Maintenance Mode ENABLED", out.getvalue())

        out2 = StringIO()
        call_command("itms_ctl", "maintenance", "off", stdout=out2)
        self.assertFalse(config_service.is_maintenance_enabled())
        self.assertIn("Maintenance Mode DISABLED", out2.getvalue())

    def test_itms_ctl_switch_subaction(self):
        out = StringIO()
        call_command("itms_ctl", "switch", "off", stdout=out)
        self.assertFalse(config_service.is_itms_enabled())
        self.assertIn("ITMS Master Switch PAUSED", out.getvalue())

        out2 = StringIO()
        call_command("itms_ctl", "switch", "on", stdout=out2)
        self.assertTrue(config_service.is_itms_enabled())
        self.assertIn("ITMS Master Switch ONLINE", out2.getvalue())

    def test_itms_ctl_status(self):
        out = StringIO()
        call_command("itms_ctl", "status", stdout=out)
        output = out.getvalue()
        self.assertIn("CLOSE Copilot — System Status", output)
        self.assertIn("Maintenance Mode:", output)
        self.assertIn("ITMS Master Switch:", output)
        self.assertIn("Database Engine:", output)

    def test_maintenance_html_uses_official_logo_theme_tokens_and_escapes_html(self):
        config_service.set_maintenance_mode(
            enabled=True,
            title="Upgrade <script>alert(1)</script>",
            message="Scheduled <b>window</b>",
            estimated_duration="10 < 15 mins",
            contact_support="ops+1@kirex.online",
            retry_after_seconds=25,
        )
        rendered = config_service.generate_maintenance_html(write_files=False)

        self.assertIn("/static/core/logos/android-chrome-192x192.png", rendered)
        self.assertIn("/static/core/css/close.css", rendered)
        self.assertIn('html[data-theme="dark"]', rendered)
        self.assertIn('html[data-theme="light"]', rendered)
        self.assertIn('localStorage.getItem("close-theme")', rendered)
        self.assertIn('id="m-theme-toggle"', rendered)
        self.assertNotIn("m-mark", rendered)

        self.assertIn("Upgrade &lt;script&gt;alert(1)&lt;/script&gt;", rendered)
        self.assertIn("Scheduled &lt;b&gt;window&lt;/b&gt;", rendered)
        self.assertIn("10 &lt; 15 mins", rendered)
        self.assertNotIn("<script>alert(1)</script>", rendered)

