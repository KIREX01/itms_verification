"""Regression coverage for Backoffice global switches, required access request fields, and bond/ITMS lineage."""
from datetime import date
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import (
    DailyStockLedger,
    InstallationKit,
    KitAccess,
    OperatorITMSSession,
    PlateCategory,
    StockBondTransfer,
    StockDelivery,
    StockReturnScan,
)
from core.services import bond_scope, config_service, monthly_report_service, stock_monitoring_service
from core.services.itms_web_client import ITMSWebClient, resolve_dry_run
from governance.capabilities import Role
from governance.models import AccessRequest, BondMembership, CompanyEmailLink, FeatureFlag
from governance.services import flags, switches


@override_settings(DEPLOYMENT_ROLE="central", GOVERNANCE_ENFORCE=True)
class GlobalBackofficeControlsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner", "owner@example.com", "Owner-pass-1")
        self.tl = User.objects.create_user("tl_user", "tl@gmail.com", "Strong-pass-1")
        BondMembership.objects.create(user=self.tl, bond_code="AGM", role=Role.TEAM_LEADER, status="ACTIVE")
        CompanyEmailLink.objects.create(user=self.tl, email="tl@itms-ug.com", status="VERIFIED")
        OperatorITMSSession.objects.create(
            user=self.tl,
            itms_email="tl@itms-ug.com",
            active_bond_code="AGM",
            is_authenticated=True,
        )

    def tearDown(self):
        FeatureFlag.objects.filter(key__startswith="switch.").delete()
        config_service.set_setting("submission.dry_run_mode", True)
        config_service.set_setting("outbox.enabled", True)

    def test_backoffice_dry_run_on_locks_simulation_even_against_explicit_false(self):
        config_service.set_setting("submission.dry_run_mode", False)
        switches.set_switch("submission.dry_run_mode", True, actor=self.admin, reason="Lock simulation")
        self.assertTrue(config_service.is_dry_run_enforced_by_backoffice())
        self.assertTrue(config_service.is_dry_run_mode())
        self.assertTrue(resolve_dry_run(explicit_dry_run=False))

    def test_non_admin_cannot_toggle_dry_run_or_admin_settings(self):
        c = Client()
        c.force_login(self.tl)
        self.assertEqual(c.post(reverse("core:api_toggle_dry_run"), {"mode": "false"}).status_code, 403)
        for key, val in (
            ("submission.dry_run_mode", "false"),
            ("sync.auto_sync_enabled", "false"),
            ("bond.active_bond_code", "EAGLE"),
            ("bond.strict_bond_scoping", "false"),
        ):
            r = c.post(reverse("core:api_settings"), {"key": key, "value": val})
            self.assertEqual(r.status_code, 403, f"Expected 403 for non-admin key {key}")

    def test_admin_toggle_dry_run_syncs_backoffice_switch(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        c = admin_client_with_2fa(self.admin)
        switches.set_switch("submission.dry_run_mode", True, actor=self.admin, reason="init")
        r = c.post(reverse("core:api_toggle_dry_run"), {"mode": "false"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["dry_run"])
        self.assertFalse(switches.current_value("submission.dry_run_mode"))
        self.assertFalse(config_service.is_dry_run_enforced_by_backoffice())

    def test_outbox_switch_off_stops_daemon_tick(self):
        from core.services.outbox_daemon import OfflineOutboxDaemon
        flags.set_flag("switch.outbox.enabled", False, actor=self.admin)
        self.assertEqual(OfflineOutboxDaemon().tick(), "off")


@override_settings(DEPLOYMENT_ROLE="central", CLOSE_DEVICE_ADMISSION=True)
class AccessRequestRequiredFieldsTests(TestCase):
    def setUp(self):
        cache.clear()
        User.objects.create_superuser("owner", "owner@example.com", "Owner-pass-1")

    def test_device_request_requires_both_names(self):
        c = Client()
        with mock.patch("core.services.email_service.send_device_code_email", return_value=(True, "")) as send:
            self.assertEqual(c.post("/device/", {"action": "send", "email": "a@gmail.com"}).status_code, 403)
            self.assertEqual(
                c.post("/device/", {"action": "send", "first_name": "Akello", "email": "a@gmail.com"}).status_code,
                403,
            )
            send.assert_not_called()

    @mock.patch("core.services.email_service.send_access_request_admin_alert", return_value=(True, "sent"))
    def test_access_request_requires_full_name_phone_and_note(self, _alert):
        c = Client()
        base = {
            "full_name": "Akello Grace",
            "email": "akello@gmail.com",
            "requested_role": Role.HELPER,
            "bond_code": "AGM",
            "phone": "+256701234567",
            "message": "Morning shift kit preparation",
        }
        # Single-word name, missing phone, or missing note must fail 400
        for bad_over in ({"full_name": "Akello"}, {"phone": ""}, {"message": ""}):
            r = c.post("/access/request/", {**base, **bad_over})
            self.assertEqual(r.status_code, 400, bad_over)
        self.assertFalse(AccessRequest.objects.exists())

        r_ok = c.post("/access/request/", base)
        self.assertContains(r_ok, "Request sent")
        req = AccessRequest.objects.get(email="akello@gmail.com")
        self.assertEqual((req.full_name, req.phone, req.message),
                         ("Akello Grace", "+256701234567", "Morning shift kit preparation"))


class BondAndAccountLineageTests(TestCase):
    def test_kit_sync_uses_connected_itms_session_bond_when_warehouse_blank(self):
        tl = User.objects.create_user("eagle_tl", "eagle.tl@gmail.com", "Strong-pass-1")
        OperatorITMSSession.objects.create(
            user=tl,
            itms_email="eagle.tl@itms-ug.com",
            active_bond_code="EAGLE",
            is_authenticated=True,
        )
        client = ITMSWebClient(user=tl)
        client.session_store.session.user_email = "eagle.tl@itms-ug.com"
        res = client.sync_kits_to_local_db([{"kit_code": "IK-EAGLE01", "registration_number": "UGM 001A", "warehouse": ""}])
        self.assertTrue(res["success"])
        kit = InstallationKit.all_accounts.get(kit_code="IK-EAGLE01")
        self.assertEqual(kit.facility_code, "EAGLE")
        self.assertTrue(KitAccess.objects.filter(kit=kit, account_email="eagle.tl@itms-ug.com").exists())

    def test_reconciliation_and_monthly_report_isolate_non_agm_bond(self):
        today = date(2026, 12, 15)
        DailyStockLedger.all_bonds.create(
            facility_code="AGM", work_date=today, work_date_suffix="151226",
            opening_stock=10, opening_balance_psv=10, opening_balance_pmo=0,
        )
        DailyStockLedger.all_bonds.create(
            facility_code="EAGLE", work_date=today, work_date_suffix="151226",
            opening_stock=25, opening_balance_psv=25, opening_balance_pmo=0,
        )
        StockDelivery.all_bonds.create(
            facility_code="EAGLE", delivery_number="DN-E1", delivery_date=today,
            target_date_suffix="151226", plate_category=PlateCategory.PSV, total_plates_count=7, notes="",
        )
        StockDelivery.all_bonds.create(
            facility_code="AGM", delivery_number="DN-A1", delivery_date=today,
            target_date_suffix="151226", plate_category=PlateCategory.PSV, total_plates_count=99, notes="",
        )
        StockBondTransfer.all_bonds.create(
            facility_code="EAGLE", transfer_number="TR-E1", transfer_date=today,
            target_date_suffix="151226", transfer_type=StockBondTransfer.TransferType.TRANSFER_IN,
            plate_category=PlateCategory.PMO, plates_count=3, other_bond_name="NAGURU", notes="",
        )
        StockReturnScan.all_bonds.create(
            facility_code="EAGLE", registration_number="UGM 123E", work_date=today,
            work_date_suffix="151226", plate_category=PlateCategory.PSV, notes="",
        )

        # Unscoped background reconciliation for EAGLE must not raise MultipleObjectsReturned
        with bond_scope.bond_scope("EAGLE"):
            recon = stock_monitoring_service.compute_daily_reconciliation("151226")
        self.assertEqual(recon["opening_stock"], 25)
        self.assertEqual(recon["kits_received_psv"], 7)
        self.assertEqual(recon["kits_received_pmo"], 0)

        summary = monthly_report_service.get_monthly_summary(2026, 12, bond_code="EAGLE")
        self.assertEqual(summary["stock"]["received"]["total"], 7)
        self.assertEqual(summary["stock"]["transfer_in"]["total"], 3)
        self.assertEqual(summary["stock"]["returned"]["total"], 1)


@override_settings(DEPLOYMENT_ROLE="central", GOVERNANCE_ENFORCE=True)
class BackofficeControlsCompletenessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner", "owner@example.com", "Owner-pass-1")

    def tearDown(self):
        FeatureFlag.objects.all().delete()
        config_service.set_itms_enabled(True, paused_by="test", reason="cleanup")
        config_service.set_maintenance_mode(enabled=False)
        config_service.set_setting("submission.dry_run_mode", True)
        config_service.set_setting("sync.auto_sync_enabled", True)
        config_service.set_setting("outbox.enabled", True)
        config_service.set_setting("signup.device_enabled", True)
        config_service.set_setting("access.requests_enabled", True)
        config_service.set_setting("queue.pairs_limit", 2500)
        config_service.set_setting("queue.render_chunk_size", 80)
        config_service.set_setting("mobile.max_devices", 2)
        config_service.set_setting("mobile.max_batch_photos", 200)

    def test_no_registry_flag_or_switch_is_missing_from_backoffice_controls(self):
        from backoffice.views import EDITABLE_POLICY_FLAGS
        managed_keys = set(switches.SWITCHES.keys()) | set(flags.FEATURES.keys()) | set(EDITABLE_POLICY_FLAGS)
        self.assertTrue(set(flags.FLAG_REGISTRY.keys()).issubset(managed_keys))
        self.assertIn("resilience.circuit_breakers", switches.SWITCHES)
        self.assertIn("governance.enforce", switches.SWITCHES)

    def test_all_switches_and_features_toggle_off_and_on_from_backoffice(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        from core.services import circuit_breaker
        from governance.services import authz

        c = admin_client_with_2fa(self.admin)
        page = c.get("/backoffice/controls/").content.decode()
        self.assertIn("Allowed company email domains", page)
        self.assertIn("Circuit breakers", page)
        self.assertIn("Role &amp; permission enforcement", page)

        for key in switches.SWITCHES:
            c.post("/backoffice/controls/", {
                "action": "switch", "key": key, "value": "off",
                "reason": f"Test {key} off", "confirm_password": "Owner-pass-1",
            })
            self.assertFalse(switches.is_on(key), f"Expected {key} OFF")
            if key == "resilience.circuit_breakers":
                self.assertFalse(circuit_breaker.breakers_enabled())
            elif key == "governance.enforce":
                self.assertFalse(authz.enforcement_enabled())
            elif key == "itms.enabled":
                self.assertFalse(config_service.is_itms_enabled())

            c.post("/backoffice/controls/", {
                "action": "switch", "key": key, "value": "on",
                "reason": f"Test {key} on", "confirm_password": "Owner-pass-1",
            })
            self.assertTrue(switches.is_on(key), f"Expected {key} ON")
            if key == "resilience.circuit_breakers":
                self.assertTrue(circuit_breaker.breakers_enabled())
            elif key == "governance.enforce":
                self.assertTrue(authz.enforcement_enabled())
            elif key == "itms.enabled":
                self.assertTrue(config_service.is_itms_enabled())

        for fkey in flags.FEATURES:
            c.post("/backoffice/controls/", {
                "action": "feature", "key": fkey, "value": "off",
                "reason": f"Test {fkey} off", "confirm_password": "Owner-pass-1",
            })
            self.assertFalse(flags.feature_on(fkey, "AGM"), f"Expected feature {fkey} OFF")
            c.post("/backoffice/controls/", {
                "action": "feature", "key": fkey, "value": "on",
                "reason": f"Test {fkey} on", "confirm_password": "Owner-pass-1",
            })
            self.assertTrue(flags.feature_on(fkey, "AGM"), f"Expected feature {fkey} ON")

    def test_policy_validation_and_human_labels(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        c = admin_client_with_2fa(self.admin)
        # Invalid domain rejected
        c.post("/backoffice/controls/", {
            "action": "policy", "key": "identity.company_domains", "value": "not a domain",
            "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(flags.get_flag("identity.company_domains"), ["itms-ug.com"])
        # Out-of-range integer rejected
        c.post("/backoffice/controls/", {
            "action": "policy", "key": "identity.company_email_grace_days", "value": "999",
            "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(flags.get_flag("identity.company_email_grace_days"), 14)
        # Valid bounded update accepted
        c.post("/backoffice/controls/", {
            "action": "policy", "key": "identity.company_email_grace_days", "value": "21",
            "reason": "Extend grace window", "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(flags.get_flag("identity.company_email_grace_days"), 21)

    def test_central_queue_mobile_and_runtime_parameters_covered_and_wired(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        from core.services.device_session_service import session_manager
        from governance.services import service_control as sc

        for required_key in (
            "queue.pairs_limit",
            "queue.render_chunk_size",
            "mobile.max_devices",
            "mobile.max_batch_photos",
            "submission.batch_pacing_seconds",
            "itms.page_timeout_seconds",
            "vision.pipeline_in_subprocess",
        ):
            self.assertIn(required_key, sc.CENTRAL_SETTINGS)

        c = admin_client_with_2fa(self.admin)
        c.post("/backoffice/services/", {
            "kind": "setting", "key": "queue.pairs_limit", "value": "350",
            "confirm_password": "Owner-pass-1",
        })
        c.post("/backoffice/services/", {
            "kind": "setting", "key": "queue.render_chunk_size", "value": "40",
            "confirm_password": "Owner-pass-1",
        })
        c.post("/backoffice/services/", {
            "kind": "setting", "key": "mobile.max_devices", "value": "4",
            "confirm_password": "Owner-pass-1",
        })

        self.assertEqual(session_manager.get_max_allowed(), 4)
        pairs_resp = c.get("/api/pairs/?batch=ALL&status=ALL").json()
        self.assertEqual(pairs_resp["pairs_limit"], 350)
        self.assertEqual(pairs_resp["render_chunk_size"], 40)
