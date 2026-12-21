"""Backoffice: admin-only, every page renders, key actions work end to end."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from core.services import config_service
from governance.capabilities import Role
from governance.models import AccessRequest, AccountState, AdminAuditLog, BondMembership, CompanyEmailLink
from governance.services import onboarding

def admin_client_with_2fa(admin):
    """A signed-in administrator client that has completed 2-step sign-in for this session."""
    from governance.models import AdminTOTP
    from governance.services import totp
    AdminTOTP.objects.update_or_create(user=admin, defaults={"secret_sealed": totp._seal("JBSWY3DPEHPK3PXP"),
                                                             "confirmed": True})
    c = Client()
    c.force_login(admin)
    session = c.session
    session[totp.SESSION_KEY] = True
    session.save()
    return c


PAGES = ["/backoffice/", "/backoffice/support/", "/backoffice/access/", "/backoffice/people/", "/backoffice/bonds/",
         "/backoffice/controls/", "/backoffice/devices/", "/backoffice/reports/", "/backoffice/audit/",
         "/backoffice/technical/", "/backoffice/roles/", "/backoffice/signins/", "/backoffice/installs/",
         "/backoffice/services/", "/backoffice/photos/"]


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
@patch("core.services.email_service.send_2fa_verification_code", return_value=(True, "sent"))
@patch("core.services.email_service.send_access_request_admin_alert", return_value=(True, "sent"))
class BackofficeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner", "owner@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.tl = User.objects.create_user("tl_bo", "tl.bo@gmail.com", "Tl-pass-123!")
        BondMembership.objects.create(user=self.tl, bond_code="AGM", role=Role.TEAM_LEADER)
        CompanyEmailLink.objects.create(user=self.tl, email="tl.bo@itms-ug.com", status="VERIFIED")

    def tearDown(self):
        config_service.set_maintenance_mode(enabled=False)
        config_service.set_itms_enabled(True)

    def test_every_page_renders_for_admin(self, *_):
        for url in PAGES + [f"/backoffice/people/{self.tl.pk}/"]:
            r = self.c.get(url)
            self.assertEqual(r.status_code, 200, url)

    def test_non_admins_are_refused(self, *_):
        tl_client = Client()
        tl_client.force_login(self.tl)
        for url in PAGES:
            self.assertEqual(tl_client.get(url).status_code, 403, url)
        anon = Client().get("/backoffice/")
        self.assertEqual(anon.status_code, 302)
        self.assertIn("/login/", anon["Location"])

    def test_suspend_requires_password_and_then_works(self, *_):
        url = f"/backoffice/people/{self.tl.pk}/"
        self.c.post(url, {"action": "suspend", "reason": "check", "confirm_password": "wrong"})
        self.assertEqual(AccountState.objects.get(user=self.tl).status, "ACTIVE")
        self.c.post(url, {"action": "suspend", "reason": "check", "confirm_password": "Owner-pass-1"})
        self.assertEqual(AccountState.objects.get(user=self.tl).status, "SUSPENDED")

    def test_burn_requires_typed_username(self, *_):
        url = f"/backoffice/people/{self.tl.pk}/"
        self.c.post(url, {"action": "burn", "reason": "fraud", "confirm_password": "Owner-pass-1",
                          "confirm_username": "nope"})
        self.assertNotEqual(AccountState.objects.get(user=self.tl).status, "BURNED")
        self.c.post(url, {"action": "burn", "reason": "fraud", "confirm_password": "Owner-pass-1",
                          "confirm_username": "tl_bo"})
        self.assertEqual(AccountState.objects.get(user=self.tl).status, "BURNED")

    def test_assign_and_remove_role(self, *_):
        url = f"/backoffice/people/{self.tl.pk}/"
        self.c.post(url, {"action": "assign_role", "bond_code": "EAGLE", "role": Role.SUPERVISOR,
                          "confirm_password": "Owner-pass-1"})
        m = BondMembership.objects.get(user=self.tl, bond_code="EAGLE")
        self.assertEqual(m.status, "ACTIVE")
        self.c.post(url, {"action": "remove_role", "membership_id": m.pk, "confirm_password": "Owner-pass-1"})
        m.refresh_from_db()
        self.assertEqual(m.status, "REMOVED")
        self.assertTrue(AdminAuditLog.objects.filter(action="role.remove").exists())

    def test_grant_access_request_from_page(self, mock_alert, mock_invite):
        req = onboarding.submit_request("New QI", "qi.new@gmail.com", Role.QUALITY_INSPECTOR, "AGM",
                                        company_email="qi.new@itms-ug.com", phone="+256700000003",
                                        message="Quality inspection role at AGM")
        self.c.post(f"/backoffice/access/{req.pk}/", {"action": "grant", "role": Role.QUALITY_INSPECTOR,
                                                       "bond_code": "AGM", "company_email": "qi.new@itms-ug.com"})
        req.refresh_from_db()
        self.assertEqual(req.status, AccessRequest.Status.GRANTED)
        mock_invite.assert_called_once()

    def test_kill_switch_requires_password_and_applies(self, *_):
        self.c.post("/backoffice/controls/", {"action": "switch", "key": "itms.enabled", "value": "off",
                                              "reason": "portal outage", "confirm_password": "bad"})
        self.assertTrue(config_service.is_itms_enabled())
        self.c.post("/backoffice/controls/", {"action": "switch", "key": "itms.enabled", "value": "off",
                                              "reason": "portal outage", "confirm_password": "Owner-pass-1"})
        self.assertFalse(config_service.is_itms_enabled())
        self.assertTrue(AdminAuditLog.objects.filter(action="flag.set", target_id="switch.itms.enabled").exists())

    def test_policy_edit(self, *_):
        from governance.services.identity import allowed_company_domains
        self.c.post("/backoffice/controls/", {"action": "policy", "key": "identity.company_domains",
                                              "value": "itms-ug.com, @close.ug", "confirm_password": "Owner-pass-1"})
        self.assertEqual(allowed_company_domains(), ["itms-ug.com", "close.ug"])



@override_settings(DEPLOYMENT_ROLE="edge")
class EdgeHasNoBackofficeTests(TestCase):
    def test_backoffice_is_not_found_on_installed_apps(self):
        admin = User.objects.create_superuser("edge_owner", "eo@example.com", "Owner-pass-1")
        c = Client()
        c.force_login(admin)
        for url in PAGES:
            self.assertEqual(c.get(url).status_code, 404, url)

    def test_onboarding_redirects_to_central(self):
        r = Client().get("/access/request/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].endswith("/access/request/"))
        self.assertTrue(r["Location"].startswith("http"))
        r = Client().get("/signup/?invite=abc")
        self.assertTrue(r["Location"].endswith("/signup/?invite=abc"))


@override_settings(DEPLOYMENT_ROLE="central", CSRF_TRUSTED_ORIGINS=["https://testserver"])
class TwoFactorSetupOverHttpsTests(TestCase):
    """Like a real browser on close.kirex.online: HTTPS, CSRF checks on, Origin/Referer from the page."""

    def test_setup_then_verify(self):
        import re as _re
        from governance.models import AdminTOTP
        from governance.services import totp
        admin = User.objects.create_superuser("owner2", "o2@example.com", "Owner-pass-1")
        c = Client(enforce_csrf_checks=True)
        c.force_login(admin)
        page = c.get("/backoffice/2fa/setup/", secure=True)
        self.assertEqual(page.status_code, 200)
        body = page.content.decode()
        self.assertNotIn("no-referrer", body)
        self.assertNotIn("Google Authenticator", body)  # trimmed wording
        token = _re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', body).group(1)
        secret = totp._unseal(AdminTOTP.objects.get(user=admin).secret_sealed)
        r = c.post("/backoffice/2fa/setup/", {"code": totp.current_code(secret), "csrfmiddlewaretoken": token},
                   secure=True, HTTP_ORIGIN="https://testserver", HTTP_REFERER="https://testserver/backoffice/2fa/setup/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "2-step sign-in is on")
        self.assertTrue(totp.is_enrolled(admin))


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class HelperTeamLeaderTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner2", "owner2@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.tl = User.objects.create_user("tl_h", "tl.h@gmail.com", "Tl-pass-123!", first_name="Tina")
        BondMembership.objects.create(user=self.tl, bond_code="AGM", role=Role.TEAM_LEADER)
        self.other_tl = User.objects.create_user("tl_x", "tl.x@gmail.com", "Tl-pass-123!", first_name="Xavier")
        BondMembership.objects.create(user=self.other_tl, bond_code="EAGLE", role=Role.TEAM_LEADER)
        self.helper = User.objects.create_user("helper_h", "h@gmail.com", "He-pass-123!")
        self.m = BondMembership.objects.create(user=self.helper, bond_code="AGM", role=Role.HELPER)
        self.url = f"/backoffice/people/{self.helper.pk}/"

    def test_page_offers_team_leaders_of_that_bond(self):
        r = self.c.get(self.url)
        self.assertContains(r, "set_helper_team_leader")
        self.assertContains(r, "Tina")
        self.assertNotContains(r, "Xavier")

    def test_assign_and_clear_team_leader(self):
        self.c.post(self.url, {"action": "set_helper_team_leader", "membership_id": self.m.pk,
                               "team_leader_id": self.tl.pk, "confirm_password": "Owner-pass-1"})
        self.m.refresh_from_db()
        self.assertEqual(self.m.team_leader_id, self.tl.pk)
        self.assertTrue(AdminAuditLog.objects.filter(action="membership.helper_team_leader").exists())
        # A Team Leader from another bond is refused.
        self.c.post(self.url, {"action": "set_helper_team_leader", "membership_id": self.m.pk,
                               "team_leader_id": self.other_tl.pk, "confirm_password": "Owner-pass-1"})
        self.m.refresh_from_db()
        self.assertEqual(self.m.team_leader_id, self.tl.pk)
        self.c.post(self.url, {"action": "set_helper_team_leader", "membership_id": self.m.pk,
                               "team_leader_id": "", "confirm_password": "Owner-pass-1"})
        self.m.refresh_from_db()
        self.assertIsNone(self.m.team_leader_id)


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class ExpiredItmsInboxTests(TestCase):
    def test_inbox_lists_expired_itms_sign_ins(self):
        from core.models import OperatorITMSSession
        cache.clear()
        admin = User.objects.create_superuser("owner3", "owner3@example.com", "Owner-pass-1")
        c = admin_client_with_2fa(admin)
        tl = User.objects.create_user("tl_e", "tl.e@gmail.com", "Tl-pass-123!", first_name="Esther")
        OperatorITMSSession.objects.create(user=tl, itms_email="esther@itms-ug.com", is_authenticated=False,
                                           last_status_message="Session expired on ITMS server.")
        r = c.get("/backoffice/")
        self.assertContains(r, "esther@itms-ug.com")
        self.assertContains(r, "has expired")


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class TechnicalServerOpsTests(TestCase):
    def test_technical_os_health_and_api_json(self):
        import os as _os
        import platform as _platform
        from backoffice import server_ops

        admin = User.objects.create_superuser("owner_tech", "ot@example.com", "Owner-pass-1")
        c = admin_client_with_2fa(admin)

        r_json = c.get("/backoffice/api/server/health/")
        self.assertEqual(r_json.status_code, 200)
        data = r_json.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["os_name"], _platform.system() or _os.name)
        self.assertEqual(data["python_version"], _platform.python_version())
        self.assertGreaterEqual(data["cpu_cores"], 1)
        self.assertIn("mount", data["disk"])
        self.assertIn("memory_sub", data)
        self.assertIn("load_display", data)
        self.assertIn("load_sub", data)

        if _os.name == "nt":
            self.assertIsNotNone(data["memory"]["total_mb"])
            self.assertGreater(data["memory"]["total_mb"], 0)
            self.assertIsNotNone(data["cpu_percent"])
            self.assertIn("% used", data["load_display"])
            labels = [u["label"] for u in data["units"]]
            self.assertIn("CLOSE Copilot Web", labels)
            self.assertNotIn("Nginx Reverse Proxy", labels)
            keys = [s["key"] for s in server_ops.list_log_sources()]
            self.assertEqual(keys, ["web", "app"])

        r_page = c.get("/backoffice/technical/")
        self.assertEqual(r_page.status_code, 200)
        self.assertContains(r_page, data["os_name"])
        self.assertNotContains(r_page, "Memory figures come from Linux servers only.")

    def test_posix_log_sources_and_systemctl_units(self):
        from backoffice import server_ops

        with (
            patch.object(server_ops, "_is_posix", return_value=True),
            patch.object(server_ops, "_is_nt", return_value=False),
            patch.object(server_ops.platform, "system", return_value="Linux"),
            patch.object(server_ops.os, "cpu_count", return_value=4),
            patch.object(server_ops.os, "getloadavg", return_value=(0.42, 0.38, 0.31), create=True),
            patch.object(server_ops, "detect_web_unit", return_value="itms-gunicorn.service"),
            patch.object(server_ops, "_run_systemctl", return_value=(True, "active")),
        ):
            keys = [s["key"] for s in server_ops.list_log_sources()]
            self.assertIn("nginx_error", keys)
            self.assertIn("deploy", keys)
            health = server_ops.get_server_health()
            self.assertEqual(health["load_avg"], [0.42, 0.38, 0.31])
            self.assertEqual(health["load_display"], "0.42, 0.38, 0.31")
            self.assertIn("4 cores", health["load_sub"])
            unit_names = [u["unit"] for u in health["units"]]
            self.assertIn("itms-gunicorn.service", unit_names)
            self.assertIn("nginx.service", unit_names)


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class SupportHubAndVisionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner_sup", "os@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.op = User.objects.create_user("atine_sup", "atine@example.com", "Op-pass-123!", first_name="Atine")
        BondMembership.objects.create(user=self.op, bond_code="AGM", role=Role.TEAM_LEADER)

    def test_support_hub_lists_operators_and_starts_support_session(self):
        from core.models import EvidenceImage, IngestionBatch

        batch = IngestionBatch.objects.create(batch_id="BATCH-SUP-VIS-1", facility_code="AGM", operator=self.op)
        EvidenceImage.objects.create(
            batch=batch, file_hash="a" * 64, original_source_path="front.jpg",
            vault_file="vault/front.jpg", orientation=EvidenceImage.Orientation.FRONT,
            status=EvidenceImage.Status.NEW,
        )
        r = self.c.get("/backoffice/support/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "atine_sup")
        self.assertContains(r, "Open their screen")
        self.assertContains(r, "Run vision pipeline")

        start = self.c.post(f"/backoffice/people/{self.op.pk}/support/", {
            "mode": "read_only",
            "bond_code": "AGM",
            "reason": "Inspecting unread photos for Atine",
            "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(start.status_code, 302)
        self.assertEqual(start["Location"], "/")
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_backoffice_run_vision_on_photos_and_person_support(self):
        from core.models import EvidenceImage, IngestionBatch

        batch = IngestionBatch.objects.create(
            batch_id="BATCH-VIS-2", facility_code="AGM", operator=self.op, account_email="a.gerrad@itms-ug.com",
        )
        img_f = EvidenceImage.objects.create(
            batch=batch, file_hash="b" * 64, original_source_path="f2.jpg",
            vault_file="vault/f2.jpg", orientation=EvidenceImage.Orientation.FRONT,
            status=EvidenceImage.Status.NEW,
        )
        img_r = EvidenceImage.objects.create(
            batch=batch, file_hash="c" * 64, original_source_path="r2.jpg",
            vault_file="vault/r2.jpg", orientation=EvidenceImage.Orientation.REAR,
            status=EvidenceImage.Status.FAILED, retry_count=3,
        )

        def _fake_vision(img, save_crops=False):
            img.detected_plate = "UMA555AA"
            img.ocr_confidence = 0.96
            img.status = EvidenceImage.Status.PLATE_DETECTED
            img.error_message = ""
            img.save(update_fields=["detected_plate", "ocr_confidence", "status", "error_message"])
            return {"success": True, "status": img.status, "detected_plate": "UMA555AA"}

        with patch("core.services.vault_service.process_single_image_vision", side_effect=_fake_vision) as mock_vis:
            r1 = self.c.post(f"/backoffice/people/{self.op.pk}/", {
                "action": "support_run_vision",
                "batch_id": batch.batch_id,
                "reason": "Re-run vision on stuck uploads",
                "confirm_password": "Owner-pass-1",
            })
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(mock_vis.call_count, 2)
        img_f.refresh_from_db()
        img_r.refresh_from_db()
        self.assertEqual(img_f.status, EvidenceImage.Status.MATCHED)
        self.assertEqual(img_r.status, EvidenceImage.Status.MATCHED)
        self.assertEqual(img_r.retry_count, 0)
        self.assertTrue(AdminAuditLog.objects.filter(action="support.run_vision").exists())
        # Auto-pairing should also have created/matched the UMA555AA pair
        from core.models import VehicleInstallationPair
        self.assertTrue(VehicleInstallationPair.objects.filter(registration_number_detected="UMA555AA", is_deleted=False).exists())

        # Also test that person_detail/#support renders clearly even on superuser pk (e.g. /backoffice/people/1/#support)
        admin_detail = self.c.get(f"/backoffice/people/{self.admin.pk}/")
        self.assertEqual(admin_detail.status_code, 200)
        self.assertContains(admin_detail, "Unread photos")
        self.assertContains(admin_detail, "Support sessions apply to non-administrator operator accounts")

        # Also test triggering vision from /backoffice/photos/ for a targeted single photo
        img_nr = EvidenceImage.objects.create(
            batch=batch, file_hash="d" * 64, original_source_path="nr2.jpg",
            vault_file="vault/nr2.jpg", orientation=EvidenceImage.Orientation.FRONT,
            status=EvidenceImage.Status.NEEDS_REVIEW,
        )
        with patch("core.services.vault_service.process_single_image_vision", side_effect=_fake_vision) as mock_vis2:
            r2 = self.c.post("/backoffice/photos/", {
                "action": "run_vision",
                "image_id": str(img_nr.pk),
                "reason": "Retry single photo from Photos page",
                "confirm_password": "Owner-pass-1",
            })
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(mock_vis2.call_count, 1)
        img_nr.refresh_from_db()
        self.assertEqual(img_nr.detected_plate, "UMA555AA")
        self.assertEqual(img_nr.status, EvidenceImage.Status.INCOMPLETE)
        self.assertTrue(AdminAuditLog.objects.filter(action="photos.run_vision").exists())

    def test_photos_unified_scope_and_preview_priority(self):
        from core.models import EvidenceImage, IngestionBatch

        b1 = IngestionBatch.objects.create(
            batch_id="BATCH-SCO-1", facility_code="AGM", account_email="a.gerrad@itms-ug.com",
        )
        b2 = IngestionBatch.objects.create(
            batch_id="BATCH-SCO-2", facility_code="EAGLE", account_email="e.akena@itms-ug.com",
        )
        EvidenceImage.objects.create(
            batch=b1, file_hash="1" * 64, original_source_path="s1.jpg",
            vault_file="vault/s1.jpg", thumbnail_file="thumbs/s1_sm.webp",
            preview_file="previews/s1_md.webp", orientation=EvidenceImage.Orientation.FRONT,
            detected_plate="UMA101AA",
        )
        EvidenceImage.objects.create(
            batch=b2, file_hash="2" * 64, original_source_path="s2.jpg",
            vault_file="vault/s2.jpg", thumbnail_file="thumbs/s2_sm.webp",
            preview_file="previews/s2_md.webp", orientation=EvidenceImage.Orientation.REAR,
            detected_plate="UMA202BB",
        )

        # Unified Bond / ITMS scope filter returns matching account or bond without blurry _sm thumb
        r_bond = self.c.get("/backoffice/photos/?scope=bond:AGM")
        self.assertEqual(r_bond.status_code, 200)
        self.assertContains(r_bond, "UMA101AA")
        self.assertNotContains(r_bond, "UMA202BB")
        self.assertContains(r_bond, "/media/previews/s1_md.webp")

        r_acct = self.c.get("/backoffice/photos/?scope=acct:e.akena@itms-ug.com")
        self.assertEqual(r_acct.status_code, 200)
        self.assertContains(r_acct, "UMA202BB")
        self.assertNotContains(r_acct, "UMA101AA")


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class ReportsBondAndAccountScopingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner_rep", "or@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)

    def test_backoffice_reports_bond_account_scoping_and_multi_bond_ledger_sum(self):
        from datetime import date as dt_date
        from core.models import (
            DailyStockLedger, EvidenceImage, IngestionBatch, InstallationOrder, VehicleInstallationPair,
        )
        from core.services import monthly_report_service

        day = dt_date(2026, 12, 18)
        # Distinct orders across EAGLE vs EAGLES (tests zero substring leakage) and two ITMS accounts at AGM
        InstallationOrder.all_accounts.create(
            order_number="PO-EAGLE-181226", registration_number="UGM100E",
            facility_code="EAGLE", warehouse_name="EAGLE GENERAL", account_email="eagle@itms-ug.com",
            order_status="Installed", is_archived=True,
        )
        InstallationOrder.all_accounts.create(
            order_number="PO-EAGLES-181226", registration_number="UGM200S",
            facility_code="EAGLES", warehouse_name="EAGLES LTD", account_email="eagles@itms-ug.com",
            order_status="Installed", is_archived=True,
        )
        InstallationOrder.all_accounts.create(
            order_number="PO-AGM-A-181226", registration_number="UMA101A",
            facility_code="AGM", warehouse_name="AGM SPIRO", account_email="e.akena@itms-ug.com",
        )
        InstallationOrder.all_accounts.create(
            order_number="PO-AGM-B-181226", registration_number="UMA102B",
            facility_code="AGM", warehouse_name="AGM SPIRO", account_email="n.catherine@itms-ug.com",
        )

        # Two ledgers on the same day in different bonds must sum under ALL (never overwrite)
        DailyStockLedger.all_bonds.create(
            facility_code="AGM", work_date=day, work_date_suffix="181226",
            opening_stock=40, opening_balance_psv=40, opening_balance_pmo=0,
            closing_stock=35, closing_balance_psv=35, closing_balance_pmo=0,
        )
        DailyStockLedger.all_bonds.create(
            facility_code="EAGLE", work_date=day, work_date_suffix="181226",
            opening_stock=15, opening_balance_psv=15, opening_balance_pmo=0,
            closing_stock=12, closing_balance_psv=12, closing_balance_pmo=0,
        )

        # Active vs soft-deleted pairs
        b_agm = IngestionBatch.all_accounts.create(
            batch_id="BATCH-REP-A", facility_code="AGM", account_email="e.akena@itms-ug.com",
        )
        img_a = EvidenceImage.objects.create(
            batch=b_agm, file_hash="9" * 64, original_source_path="ra.jpg", vault_file="vault/ra.jpg",
            orientation=EvidenceImage.Orientation.FRONT,
        )
        VehicleInstallationPair.all_accounts.create(
            registration_number_detected="UMA101A", facility_code="AGM", account_email="e.akena@itms-ug.com",
            front_image=img_a, verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED,
        )
        VehicleInstallationPair.all_accounts.create(
            registration_number_detected="UMA999Z", facility_code="EAGLE", account_email="eagle@itms-ug.com",
            verification_status=VehicleInstallationPair.VerificationStatus.FAILED, is_deleted=True,
        )

        # 1. Exact bond isolation (EAGLE must never pick up EAGLES)
        sum_eagle = monthly_report_service.get_monthly_summary(2026, 12, bond_code="EAGLE")
        self.assertEqual(sum_eagle["orders"]["total"], 1)
        self.assertEqual(sum_eagle["stock"]["opening"]["total"], 15)
        self.assertEqual(sum_eagle["stock"]["closing"]["total"], 12)

        # 2. Multi-bond ALL sums opening (40+15=55) and closing (35+12=47) without overwriting per day
        sum_all = monthly_report_service.get_monthly_summary(2026, 12, bond_code="")
        self.assertEqual(sum_all["orders"]["total"], 4)
        self.assertEqual(sum_all["stock"]["opening"]["total"], 55)
        self.assertEqual(sum_all["stock"]["closing"]["total"], 47)
        day_row = [r for r in sum_all["daily_rows"] if r["date"] == "2026-12-18"][0]
        self.assertEqual(day_row["stock_opening"], 55)
        self.assertEqual(day_row["stock_closing"], 47)

        # 3. ITMS account filter isolates e.akena@itms-ug.com inside AGM (1 order, 1 pair, 1 batch)
        sum_akena = monthly_report_service.get_monthly_summary(2026, 12, bond_code="AGM", account_email="e.akena@itms-ug.com")
        self.assertEqual(sum_akena["orders"]["total"], 1)
        self.assertEqual(sum_akena["pairs"]["total"], 1)
        self.assertEqual(sum_akena["ingestion"]["batches"], 1)

        # 4. Backoffice /backoffice/reports/ populates options even with empty Warehouse and filters top + monthly tables cleanly
        r_page = self.c.get("/backoffice/reports/?month=2026-12&bond=AGM&account=e.akena@itms-ug.com")
        self.assertEqual(r_page.status_code, 200)
        self.assertContains(r_page, "e.akena@itms-ug.com")
        self.assertContains(r_page, "EAGLES")
        # Deleted EAGLE pair must not show in top table (filter links or <td><strong>EAGLE</strong></td>)
        self.assertNotContains(r_page, "<td><strong>EAGLE</strong></td>")

        r_csv = self.c.get("/backoffice/reports/monthly.csv?month=2026-12&bond=AGM&account=e.akena@itms-ug.com&section=orders")
        self.assertEqual(r_csv.status_code, 200)
        body = r_csv.content.decode("utf-8")
        self.assertIn("UMA101A", body)
        self.assertNotIn("UMA102B", body)


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class SecuritySuiteTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner_sec", "os2@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.op = User.objects.create_user("op_sec", "op.sec@gmail.com", "Op-pass-123!",
                                           first_name="Grace", last_name="Opio")
        BondMembership.objects.create(user=self.op, bond_code="AGM", role=Role.TEAM_LEADER)
        CompanyEmailLink.objects.create(user=self.op, email="op.sec@itms-ug.com", status="VERIFIED")

    def test_devices_requester_fallback_and_ineligible_device_blocked(self):
        from core.models import AuthorizedDevice
        from core.services import device_access_service
        from governance.models import SecurityEvent

        # Device created via login must backfill request_name, request_email, os_name, browser
        rf_req = self.c.request().wsgi_request
        rf_req.META["HTTP_USER_AGENT"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0"
        dev_ok, _, _ = device_access_service.register_or_refresh_authorized_device(
            rf_req, user=self.op, linked_via=AuthorizedDevice.LinkedVia.DIRECT_LOGIN
        )
        self.assertEqual(dev_ok.request_name, "Grace Opio")
        self.assertEqual(dev_ok.request_email, "op.sec@gmail.com")
        self.assertEqual(dev_ok.os_name, "Windows")
        self.assertEqual(dev_ok.browser, "Chrome")

        # Empty OS/browser/hardware browser device must be flagged ineligible and refused on approve
        dev_bad = AuthorizedDevice.objects.create(
            device_id="DEV-EMPTY-HW-1", device_type=AuthorizedDevice.DeviceType.DESKTOP,
            linked_via=AuthorizedDevice.LinkedVia.QR_PAIRING,
            status=AuthorizedDevice.Status.PENDING, user=self.op, authorized_email="op.sec@gmail.com",
        )
        r_list = self.c.get("/backoffice/devices/?status=PENDING")
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, "Device not eligible to use CLOSE Copilot")
        self.assertContains(r_list, "Grace Opio")

        r_app = self.c.post("/backoffice/devices/?status=PENDING", {
            "device_pk": str(dev_bad.pk), "action": "approve_device", "user_pk": str(self.op.pk),
        })
        self.assertEqual(r_app.status_code, 302)
        dev_bad.refresh_from_db()
        self.assertEqual(dev_bad.status, AuthorizedDevice.Status.PENDING)
        self.assertTrue(SecurityEvent.objects.filter(event_type="DEVICE_INELIGIBLE", device_id="DEV-EMPTY-HW-1").exists())
        self.assertTrue(AdminAuditLog.objects.filter(action="device.approve_rejected", target_id="DEV-EMPTY-HW-1").exists())

    @override_settings(CLOSE_DEVICE_ADMISSION=False)
    def test_resumed_cookie_signins_and_expanded_security_events_and_audit(self):
        from governance.models import LoginAttempt, SecurityEvent

        # Operator resumes via existing session cookie (not password POST) -> recorded as SESSION_RESUMED
        op_c = Client(HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0")
        op_c.force_login(self.op)
        sess = op_c.session
        sess.pop("_last_signin_logged_at", None)
        sess.save()

        r_dash = op_c.get("/")
        self.assertEqual(r_dash.status_code, 200)
        self.assertTrue(LoginAttempt.objects.filter(username="op_sec", success=True, reason="SESSION_RESUMED").exists())

        # Hitting admin-only backoffice URL emits PERMISSION_DENIED security event
        self.assertEqual(op_c.get("/backoffice/").status_code, 403)
        self.assertTrue(SecurityEvent.objects.filter(event_type="PERMISSION_DENIED", username="op_sec").exists())

        # Admin setting update via /api/settings/ writes AdminAuditLog
        res_set = self.c.post("/api/settings/", '{"vision.confidence_threshold": 0.44}', content_type="application/json")
        self.assertEqual(res_set.status_code, 200)
        self.assertTrue(AdminAuditLog.objects.filter(action="settings.update", target_id="vision.confidence_threshold").exists())

        # Sign-ins & Security Events page filters cleanly by event_type
        r_sec = self.c.get("/backoffice/signins/?event_type=PERMISSION_DENIED")
        self.assertEqual(r_sec.status_code, 200)
        self.assertContains(r_sec, "Unauthorized access denied")

        r_aud = self.c.get("/backoffice/audit/?target_type=setting&who=vision")
        self.assertEqual(r_aud.status_code, 200)
        self.assertContains(r_aud, "settings.update")


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
@patch("core.services.email_service.send_2fa_verification_code", return_value=(True, "sent"))
@patch("core.services.email_service.send_access_request_admin_alert", return_value=(True, "sent"))
class PeopleRolesAndAccessRequestsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner_pr", "opr@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.op = User.objects.create_user("op_pr", "op.pr@gmail.com", "Op-pass-123!",
                                           first_name="Grace", last_name="Opio")
        BondMembership.objects.create(user=self.op, bond_code="AGM", role=Role.HELPER)

    def tearDown(self):
        from governance import capabilities as C
        from governance.services import groups
        for r, caps in C.ROLE_CAPABILITIES.items():
            groups.set_role_capabilities(r, caps, self.admin)

    def test_people_profile_update_and_django_group_permissions(self, *_):
        from django.contrib.auth.models import Group, Permission
        from core.models import OperatorProfile
        from governance import capabilities as C
        from governance.services import authz

        # Create a custom Django Group granting reports.view
        auditor_grp = Group.objects.create(name="Bond Auditor")
        perm = Permission.objects.get(content_type__app_label="governance", codename="reports_view")
        auditor_grp.permissions.add(perm)

        # People list filters by Django group & renders group pills
        r_list = self.c.get("/backoffice/people/?group=Helper")
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, "op_pr")

        # Update person's profile + custom Django group via person_detail
        url = f"/backoffice/people/{self.op.pk}/"
        r_prof = self.c.post(url, {
            "action": "update_profile", "first_name": "Grace", "last_name": "Auma",
            "email": "grace.auma@gmail.com", "active_facility": "EAGLE",
            "reason": "Profile correction", "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(r_prof.status_code, 302)
        self.op.refresh_from_db()
        self.assertEqual(self.op.last_name, "Auma")
        self.assertEqual(self.op.email, "grace.auma@gmail.com")
        self.assertEqual(OperatorProfile.objects.get(user=self.op).active_facility, "EAGLE")
        self.assertTrue(AdminAuditLog.objects.filter(action="person.profile_updated", target_id=str(self.op.pk)).exists())

        r_grp = self.c.post(url, {
            "action": "set_custom_groups", "custom_groups": [str(auditor_grp.pk)],
            "reason": "Temporary report access", "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(r_grp.status_code, 302)
        self.assertTrue(authz.has_capability(self.op, C.REPORTS_VIEW, "AGM"))
        self.assertFalse(authz.has_capability(self.op, C.REPORTS_VIEW, "EAGLE"))

        r_page = self.c.get(url)
        self.assertEqual(r_page.status_code, 200)
        self.assertContains(r_page, "Bond Auditor")
        self.assertContains(r_page, "governance.reports_view")

    def test_roles_assign_all_roles_for_permission_and_matrix(self, *_):
        from governance import capabilities as C
        from governance.services import groups

        # Set all roles for a single permission (reports.view -> HELPER + QUALITY_INSPECTOR only)
        r_cap = self.c.post("/backoffice/roles/", {
            "action": "save_capability", "cap": C.REPORTS_VIEW,
            "roles": [Role.HELPER, Role.QUALITY_INSPECTOR],
            "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(r_cap.status_code, 302)
        rc = groups.role_capabilities()
        self.assertIn(C.REPORTS_VIEW, rc[Role.HELPER])
        self.assertIn(C.REPORTS_VIEW, rc[Role.QUALITY_INSPECTOR])
        self.assertNotIn(C.REPORTS_VIEW, rc[Role.TEAM_LEADER])
        self.assertNotIn(C.REPORTS_VIEW, rc[Role.SUPERVISOR])

        # Matrix save updates all role Django groups cleanly
        r_mat = self.c.post("/backoffice/roles/", {
            "action": "save_matrix",
            f"matrix:{Role.HELPER}:{C.CAPTURE_UPLOAD}": "on",
            f"matrix:{Role.TEAM_LEADER}:{C.QUEUE_APPROVE}": "on",
            "confirm_password": "Owner-pass-1",
        })
        self.assertEqual(r_mat.status_code, 302)
        rc2 = groups.role_capabilities()
        self.assertEqual(rc2[Role.HELPER], frozenset({C.CAPTURE_UPLOAD}))
        self.assertEqual(rc2[Role.TEAM_LEADER], frozenset({C.QUEUE_APPROVE}))

        r_sync = self.c.post("/backoffice/roles/", {"action": "sync_all_groups", "confirm_password": "Owner-pass-1"})
        self.assertEqual(r_sync.status_code, 302)

    def test_access_requests_all_statuses_revoke_and_suspend(self, *_):
        from datetime import timedelta
        from django.utils import timezone
        from governance.models import AccessRequest, SecurityEvent
        from governance.services import onboarding

        # Create PENDING, EXPIRED (stale GRANTED invite), REJECTED, and USED requests
        req_pend = onboarding.submit_request(
            "Peter Okello", "peter@gmail.com", Role.HELPER, "AGM",
            phone="+256700000001", message="New helper at AGM",
        )
        req_exp_raw = onboarding.submit_request(
            "Sarah Namono", "sarah@gmail.com", Role.HELPER, "AGM",
            phone="+256700000002", message="Expired invite case",
        )
        onboarding.grant(req_exp_raw, self.admin)
        AccessRequest.objects.filter(pk=req_exp_raw.pk).update(invite_expires_at=timezone.now() - timedelta(hours=2))

        req_rej = onboarding.submit_request(
            "John Kato", "john@gmail.com", Role.HELPER, "AGM",
            phone="+256700000003", message="Unrecognized user",
        )
        onboarding.reject(req_rej, self.admin, "Not on roster")

        req_used = onboarding.submit_request(
            "Alice Nambi", "alice@gmail.com", Role.HELPER, "AGM",
            phone="+256700000004", message="Active helper onboarding",
        )
        _, tok, code = onboarding.grant(req_used, self.admin)
        alice_user = onboarding.redeem_invite(tok, code, "alice.nambi", "Strong-pass-9", "Strong-pass-9")

        # Default /backoffice/access/ shows ALL statuses & auto-expires stale GRANTED invite
        r_all = self.c.get("/backoffice/access/")
        self.assertEqual(r_all.status_code, 200)
        self.assertContains(r_all, "Peter Okello")
        self.assertContains(r_all, "Sarah Namono")
        self.assertContains(r_all, "John Kato")
        self.assertContains(r_all, "Alice Nambi")
        req_exp_raw.refresh_from_db()
        self.assertEqual(req_exp_raw.status, AccessRequest.Status.EXPIRED)

        # APPROVED filter shows USED & GRANTED
        r_app = self.c.get("/backoffice/access/?status=APPROVED")
        self.assertEqual(r_app.status_code, 200)
        self.assertContains(r_app, "Alice Nambi")
        self.assertNotContains(r_app, "John Kato")

        # Suspend & reinstate Alice's account from access_detail
        det_url = f"/backoffice/access/{req_used.pk}/"
        self.c.post(det_url, {
            "action": "suspend_account", "reason": "Shift check", "confirm_password": "Owner-pass-1",
        })
        alice_user.refresh_from_db()
        self.assertEqual(alice_user.account_state.status, "SUSPENDED")

        self.c.post(det_url, {
            "action": "reinstate_account", "reason": "Cleared", "confirm_password": "Owner-pass-1",
        })
        alice_user.refresh_from_db()
        self.assertEqual(alice_user.account_state.status, "ACTIVE")

        # Revoke USED access request + suspend account
        self.c.post(det_url, {
            "action": "revoke", "reason": "Left team", "suspend_user": "on", "confirm_password": "Owner-pass-1",
        })
        req_used.refresh_from_db()
        alice_user.refresh_from_db()
        self.assertEqual(req_used.status, AccessRequest.Status.REVOKED)
        self.assertEqual(alice_user.account_state.status, "SUSPENDED")
        self.assertFalse(BondMembership.objects.filter(user=alice_user, status="ACTIVE").exists())
        self.assertTrue(SecurityEvent.objects.filter(event_type="ACCESS_REVOKED", username="alice@gmail.com").exists())
        self.assertTrue(AdminAuditLog.objects.filter(action="onboarding.revoke", target_id=str(req_used.pk)).exists())


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class InboxAndDevicePolicyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner_dev", "od@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.tl = User.objects.create_user("tl_dev", "tl.dev@gmail.com", "Tl-pass-123!", first_name="Mark")
        BondMembership.objects.create(user=self.tl, bond_code="AGM", role=Role.TEAM_LEADER)
        CompanyEmailLink.objects.create(user=self.tl, email="tl.dev@itms-ug.com", status="VERIFIED")
        self.helper = User.objects.create_user("helper_dev", "helper.dev@gmail.com", "He-pass-123!", first_name="Dan")
        BondMembership.objects.create(user=self.helper, bond_code="AGM", role=Role.HELPER)

    def tearDown(self):
        from governance.models import FeatureFlag
        FeatureFlag.objects.filter(key__startswith="security.").delete()

    def test_default_2_device_slot_limit_tablet_qr_and_admin_override(self):
        from django.test import RequestFactory
        from core.models import AuthorizedDevice
        from core.services import device_access_service as das, device_service
        from governance.models import SecurityEvent
        from governance.services import device_admission

        cfg = das.get_security_access_config()
        self.assertEqual(cfg["max_devices_per_account"], 2)
        self.assertEqual(cfg["max_desktop_devices"], 1)
        self.assertEqual(cfg["max_mobile_devices"], 1)
        self.assertEqual(cfg["helper_access_hours"], 12)

        # iPad / tablet must count as a MOBILE slot (not desktop)
        rf = RequestFactory()
        ipad_req = rf.get("/", HTTP_USER_AGENT="Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1")
        self.assertTrue(device_service.is_mobile_device(ipad_req))

        # Approve 1 laptop + 1 tablet -> 2/2 slots used
        d_lap = AuthorizedDevice.objects.create(
            device_id="DEV-LAP-1", user=self.tl, device_type=AuthorizedDevice.DeviceType.DESKTOP,
            os_name="Windows", browser="Chrome", status=AuthorizedDevice.Status.PENDING,
        )
        d_tab = AuthorizedDevice.objects.create(
            device_id="DEV-TAB-1", user=self.tl, device_type=AuthorizedDevice.DeviceType.MOBILE,
            os_name="iPadOS", browser="Safari", status=AuthorizedDevice.Status.PENDING,
        )
        device_admission.approve(d_lap, self.admin, user=self.tl)
        device_admission.approve(d_tab, self.admin, user=self.tl)

        # 2nd phone (via QR or direct request) must fail slot limit until replaced or policy changed
        d_phone2 = AuthorizedDevice.objects.create(
            device_id="DEV-MOB-2", user=self.tl, device_type=AuthorizedDevice.DeviceType.MOBILE,
            linked_via=AuthorizedDevice.LinkedVia.QR_PAIRING,
            os_name="Android", browser="Chrome", status=AuthorizedDevice.Status.PENDING,
        )
        r_refuse = self.c.post("/backoffice/devices/?status=PENDING", {
            "device_pk": str(d_phone2.pk), "action": "approve_device", "user_pk": str(self.tl.pk),
        })
        self.assertEqual(r_refuse.status_code, 302)
        d_phone2.refresh_from_db()
        self.assertEqual(d_phone2.status, AuthorizedDevice.Status.PENDING)
        self.assertTrue(SecurityEvent.objects.filter(event_type="DEVICE_LIMIT_REACHED", device_id="DEV-MOB-2").exists())

        # Ungated QR scan must NOT bypass the 1/1 phone limit either
        with override_settings(CLOSE_DEVICE_ADMISSION=False):
            tok = das.generate_qr_pairing_token(user=self.tl)
            qr_req = rf.get(f"/mobile/?pair_token={tok}", REMOTE_ADDR="10.1.1.55",
                            HTTP_USER_AGENT="Mozilla/5.0 (Linux; Android 14; Pixel 8) Mobile Chrome/131.0")
            ev = das.evaluate_request_access(qr_req)
            self.assertFalse(ev["allowed"])
            self.assertEqual(ev["code"], "DEVICE_LIMIT_REACHED")

        # Approving with replace_existing revokes old tablet & approves new phone
        self.c.post("/backoffice/devices/?status=PENDING", {
            "device_pk": str(d_phone2.pk), "action": "approve_device", "user_pk": str(self.tl.pk),
            "replace_existing": "on",
        })
        d_phone2.refresh_from_db()
        d_tab.refresh_from_db()
        self.assertEqual(d_phone2.status, AuthorizedDevice.Status.APPROVED)
        self.assertEqual(d_tab.status, AuthorizedDevice.Status.REVOKED)

        # Admin changes policy limits in Backoffice Controls (3 total, 2 phones)
        self.c.post("/backoffice/controls/", {
            "action": "policy", "key": "security.max_devices_per_account", "value": "3",
            "confirm_password": "Owner-pass-1",
        })
        self.c.post("/backoffice/controls/", {
            "action": "policy", "key": "security.max_mobile_devices", "value": "2",
            "confirm_password": "Owner-pass-1",
        })
        cfg2 = das.get_security_access_config()
        self.assertEqual(cfg2["max_devices_per_account"], 3)
        self.assertEqual(cfg2["max_mobile_devices"], 2)

    def test_helper_time_limited_device_and_account_expiry(self):
        from datetime import timedelta
        from django.test import RequestFactory
        from django.utils import timezone
        from core.models import AuthorizedDevice
        from core.services import device_access_service as das
        from governance.models import SecurityEvent
        from governance.services import authz, device_admission

        d_help = AuthorizedDevice.objects.create(
            device_id="DEV-HELP-1", user=self.helper, device_type=AuthorizedDevice.DeviceType.MOBILE,
            linked_via=AuthorizedDevice.LinkedVia.QR_PAIRING,
            os_name="Android", browser="Chrome", status=AuthorizedDevice.Status.PENDING,
        )
        device_admission.approve(d_help, self.admin, user=self.helper)
        d_help.refresh_from_db()
        self.assertIsNotNone(d_help.expires_at)

        # Once device expires, admitted_device flips status to EXPIRED & emits DEVICE_EXPIRED
        AuthorizedDevice.objects.filter(pk=d_help.pk).update(expires_at=timezone.now() - timedelta(minutes=5))
        cookie = das.sign_device_trust_token(d_help.device_id, self.helper.email)
        rf = RequestFactory()
        req = rf.get("/mobile/")
        req.COOKIES[das.DEVICE_TRUST_COOKIE_NAME] = cookie
        self.assertIsNone(device_admission.admitted_device(req))
        d_help.refresh_from_db()
        self.assertEqual(d_help.status, AuthorizedDevice.Status.EXPIRED)
        self.assertTrue(SecurityEvent.objects.filter(event_type="DEVICE_EXPIRED", device_id="DEV-HELP-1").exists())

        # Extend via Backoffice devices -> APPROVED again
        self.c.post("/backoffice/devices/?status=EXPIRED", {
            "device_pk": str(d_help.pk), "action": "extend_device", "duration_hours": "24",
        })
        d_help.refresh_from_db()
        self.assertEqual(d_help.status, AuthorizedDevice.Status.APPROVED)

        # Helper account-level temporary access expiry enforces authz.account_ok
        self.c.post(f"/backoffice/people/{self.helper.pk}/", {
            "action": "set_temp_access", "duration_hours": "12",
            "reason": "1-day shift", "confirm_password": "Owner-pass-1",
        })
        self.assertTrue(authz.account_ok(self.helper))
        AccountState.objects.filter(user=self.helper).update(access_expires_at=timezone.now() - timedelta(minutes=2))
        self.assertFalse(authz.account_ok(self.helper))

    def test_inbox_surfaces_all_attention_items(self):
        from datetime import timedelta
        from django.utils import timezone
        from core.models import AuthorizedDevice, EmailOutbox, EvidenceImage, IngestionBatch, VehicleInstallationPair
        from governance.models import InstallRegistration, SecurityEvent

        b = IngestionBatch.objects.create(batch_id="B-INBOX-1", facility_code="AGM", operator=self.tl)
        EvidenceImage.objects.create(
            batch=b, vault_file="vault/test.jpg", status=EvidenceImage.Status.FAILED, is_file_pruned=False
        )
        VehicleInstallationPair.objects.create(
            operator=self.tl, facility_code="AGM", registration_number_detected="UMA999Z",
            verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT,
        )
        VehicleInstallationPair.objects.create(
            operator=self.tl, facility_code="AGM", registration_number_detected="UMA888Y",
            verification_status=VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
        )
        InstallRegistration.objects.create(name="Gate-PC", install_id="INST-PEND-1", status="PENDING")
        EmailOutbox.objects.create(kind="alert", payload={"to": ["x@example.com"]}, status=EmailOutbox.Status.FAILED)
        AuthorizedDevice.objects.create(
            device_id="DEV-EXP-INBOX", user=self.helper, status=AuthorizedDevice.Status.EXPIRED,
            expires_at=timezone.now() - timedelta(hours=1),
        )
        SecurityEvent.objects.create(event_type="DEVICE_LIMIT_REACHED", username="tl_dev", reason="limit test")

        r = self.c.get("/backoffice/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "offline outbox")
        self.assertContains(r, "conflict")
        self.assertContains(r, "security alert")
        self.assertContains(r, "temporary device")
        self.assertContains(r, "awaiting enrollment")
        self.assertContains(r, "email notification")


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class EmailServiceAndOutboxTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner_mail", "om@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)

    def test_html_escaping_and_safe_url_in_email_templates(self):
        from types import SimpleNamespace
        from core.services import email_service as es

        captured = {}

        def _fake_send(payload, timeout=10, retry=False, kind=""):
            captured[kind or "msg"] = payload
            return True, "em_test_1"

        with patch.object(es, "get_resend_api_key", return_value="re_test_live"), \
                patch.object(es, "_send_via_resend", side_effect=_fake_send):
            es.send_2fa_verification_code(
                "op@example.com", "123456", username="<script>alert(1)</script>",
                verify_url="javascript:alert(1)",
            )
            p_2fa = captured["2fa_code"]
            self.assertNotIn("<script>alert(1)</script>", p_2fa["html"])
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", p_2fa["html"])
            self.assertNotIn("javascript:alert(1)", p_2fa["html"])

            es.send_access_request_admin_alert(
                ["admin@example.com"], requester_email="u@example.com",
                requester_name='<img src=x onerror="evil()">', approve_url="https://close.kirex.online/ok",
            )
            p_alt = captured["access_request_alert"]
            self.assertNotIn("<img src=x", p_alt["html"])
            self.assertIn("&lt;img src=x", p_alt["html"])
            self.assertIn("https://close.kirex.online/ok", p_alt["html"])

    def test_backoffice_services_test_email_and_retry_failed_outbox(self):
        from core.models import EmailOutbox
        from core.services import email_service as es

        failed = EmailOutbox.objects.create(
            kind="notice",
            payload={"from": "CLOSE Copilot <notifications@info.kirex.online>", "to": ["tl@itms-ug.com"],
                     "subject": "Shift notice", "html": "<p>hi</p>", "text": "hi"},
            status=EmailOutbox.Status.FAILED,
            attempts=8,
            last_error="Timeout",
        )

        # Test email + retry failed outbox via Backoffice Services
        with patch.object(es, "get_resend_api_key", return_value="re_test_live"), \
                patch.object(es, "_send_via_resend", return_value=(True, "em_ok_1")) as send_mock:
            r_test = self.c.post("/backoffice/services/", {
                "kind": "email", "action": "test_email", "to_email": "ops@itms-ug.com",
                "confirm_password": "Owner-pass-1",
            })
            self.assertEqual(r_test.status_code, 302)
            self.assertTrue(send_mock.called)
            self.assertTrue(AdminAuditLog.objects.filter(action="email.test", target_label="ops@itms-ug.com").exists())

            r_retry = self.c.post("/backoffice/services/", {
                "kind": "email", "action": "retry_failed", "confirm_password": "Owner-pass-1",
            })
            self.assertEqual(r_retry.status_code, 302)
            failed.refresh_from_db()
            self.assertEqual(failed.status, EmailOutbox.Status.SENT)
            self.assertTrue(AdminAuditLog.objects.filter(action="email.retry_failed").exists())
