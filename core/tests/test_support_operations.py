"""
Tests for Tier 1 Backoffice Support Triage/Repair and Tier 2 Audited Support Sessions.
"""
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from backoffice import support_ops
from core.models import (
    EvidenceImage,
    IngestionBatch,
    InstallationOrder,
    OperatorITMSSession,
    OperatorProfile,
    SubmissionAuditLog,
    VehicleInstallationPair,
    Warehouse,
)
from governance import support_session
from governance.capabilities import Role
from governance.models import AdminAuditLog, BondMembership


class SupportOperationsTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("sup_admin", "sup_admin@kirex.online", "pw-Strong-123")
        self.other_admin = User.objects.create_superuser("other_admin", "other@kirex.online", "pw-Strong-123")

        Warehouse.objects.create(warehouse_uuid="wh-agm", code="AGM", name="AGM Bonded Warehouse")
        Warehouse.objects.create(warehouse_uuid="wh-eag", code="EAGLES", name="EAGLES Bonded Warehouse")

        self.eagles_tl = User.objects.create_user("eagles_tl_sup", "eagles_sup@kirex.online", "pw-Strong-123")
        OperatorProfile.objects.create(user=self.eagles_tl, active_facility="EAGLES", allowed_facilities=["EAGLES"])
        BondMembership.objects.create(
            user=self.eagles_tl,
            bond_code="EAGLES",
            role=Role.TEAM_LEADER,
            status=BondMembership.Status.ACTIVE,
        )
        OperatorITMSSession.objects.create(
            user=self.eagles_tl,
            itms_email="tl.eagles@itms-ug.com",
            is_authenticated=True,
            cookies={"_identity-frontend": "secret_encrypted_cookie"},
            active_bond_code="EAGLES",
            active_bond_name="EAGLES Bonded Warehouse",
        )

        self.batch = IngestionBatch.objects.create(batch_id="BATCH-SUP-EAG-1", facility_code="EAGLES", operator=self.eagles_tl)
        self.f_img = EvidenceImage.objects.create(
            batch=self.batch, file_hash="f" * 64, original_source_path="f.jpg", vault_file="vault/f.jpg",
            orientation=EvidenceImage.Orientation.FRONT, detected_plate="UMA777EE",
        )
        self.r_img = EvidenceImage.objects.create(
            batch=self.batch, file_hash="r" * 64, original_source_path="r.jpg", vault_file="vault/r.jpg",
            orientation=EvidenceImage.Orientation.REAR, detected_plate="UMA777EE",
        )
        self.eag_order = InstallationOrder.objects.create(
            order_number="PO-UMA777EE-081226",
            registration_number="UMA777EE",
            status=InstallationOrder.Status.PENDING,
            facility_code="EAGLES",
            warehouse_name="EAGLES Bonded Warehouse",
        )
        self.failed_pair = VehicleInstallationPair.objects.create(
            registration_number_detected="UMA777EE",
            order=self.eag_order,
            front_image=self.f_img,
            rear_image=self.r_img,
            is_complete=True,
            verification_status=VehicleInstallationPair.VerificationStatus.FAILED,
            facility_code="EAGLES",
            operator=self.eagles_tl,
        )
        SubmissionAuditLog.objects.create(
            pair=self.failed_pair,
            action="SUBMIT",
            result="FAILURE",
            message="ITMS timeout on step 2 photo upload",
        )

        # AGM pair that must NOT appear in Eagles triage or support session
        self.agm_pair = VehicleInstallationPair.objects.create(
            registration_number_detected="UMA111AA",
            is_complete=True,
            verification_status=VehicleInstallationPair.VerificationStatus.FAILED,
            facility_code="AGM",
        )

    def test_tier1_triage_diagnoses_without_exposing_cookies_and_retries_with_dual_audit(self):
        triage = support_ops.get_person_triage(self.eagles_tl)
        self.assertEqual(triage["bonds"], ["EAGLES"])
        self.assertTrue(triage["itms"]["cookie_valid"])
        self.assertNotIn("cookies", triage["itms"])
        self.assertEqual(triage["counts"]["failed"], 1)
        self.assertEqual(len(triage["problem_pairs"]), 1)
        self.assertEqual(triage["problem_pairs"][0]["plate"], "UMA777EE")
        self.assertIn("ITMS timeout", triage["problem_pairs"][0]["note"])

        with patch("core.services.config_service.get_setting", side_effect=lambda k, default=None, base_dir=None: "mock" if k == "submission.backend" else True):
            res = support_ops.retry_failed_submissions(
                self.eagles_tl,
                actor=self.admin,
                reason="TL called: step 2 photo timeout",
            )
        self.assertTrue(res["ok"])
        self.assertEqual(res["succeeded"], 1)
        self.failed_pair.refresh_from_db()
        self.assertEqual(self.failed_pair.verification_status, VehicleInstallationPair.VerificationStatus.SUBMITTED)

        latest_log = SubmissionAuditLog.objects.filter(pair=self.failed_pair).order_by("-id").first()
        self.assertIsNotNone(latest_log)
        self.assertIn("sup_admin (assisting eagles_tl_sup)", latest_log.operator_username)
        self.assertIn("TL called: step 2 photo timeout", latest_log.message)

    @override_settings(DEPLOYMENT_ROLE="central", GOVERNANCE_ENFORCE=True)
    def test_tier2_support_session_guardrails_read_only_assist_and_exit(self):
        self.client.force_login(self.admin)

        # Without support session, central admin hitting '/' is sent to /backoffice/
        resp_root = self.client.get("/")
        self.assertEqual(resp_root.status_code, 302)
        self.assertEqual(resp_root["Location"], "/backoffice/")

        # Cannot target another superuser or omit reason
        req = self.client.request().wsgi_request
        req.user = self.admin
        req.session = self.client.session
        with self.assertRaises(ValueError):
            support_session.start_support_session(req, actor=self.admin, target=self.other_admin, reason="valid reason")
        with self.assertRaises(ValueError):
            support_session.start_support_session(req, actor=self.admin, target=self.eagles_tl, reason="abc")

        # 1. Start Read-Only (Inspect) session
        sess = self.client.session
        req.session = sess
        support_session.start_support_session(
            req,
            actor=self.admin,
            target=self.eagles_tl,
            mode="read_only",
            reason="Inspecting Eagles failed pair",
        )
        sess.save()

        # Central admin can now open '/' without being bounced to /backoffice/
        dash_resp = self.client.get("/")
        self.assertEqual(dash_resp.status_code, 200)

        # Pairs list is strictly scoped to EAGLES (never AGM)
        pairs_resp = self.client.get("/api/pairs/?batch=ALL&date=ALL")
        self.assertEqual(pairs_resp.status_code, 200)
        plates = [p["registration_number_detected"] for p in pairs_resp.json()["pairs"]]
        self.assertEqual(plates, ["UMA777EE"])

        # Mutations are blocked in Read-Only mode
        mut_resp = self.client.post(
            f"/api/pairs/{self.failed_pair.id}/action/",
            data=json.dumps({"action": "approve"}),
            content_type="application/json",
        )
        self.assertEqual(mut_resp.status_code, 403)
        self.assertEqual(mut_resp.json()["code"], "SUPPORT_READ_ONLY")

        # 2. Switch to Assist mode: mutations work & audit-log, while credential endpoints stay blocked
        sess = self.client.session
        req.session = sess
        support_session.start_support_session(
            req,
            actor=self.admin,
            target=self.eagles_tl,
            mode="assist",
            reason="Approving pair on behalf of Eagles TL",
        )
        sess.save()

        cred_resp = self.client.post("/api/itms/disconnect/")
        self.assertEqual(cred_resp.status_code, 403)
        self.assertEqual(cred_resp.json()["code"], "SUPPORT_RESTRICTED_ENDPOINT")

        ok_mut = self.client.post(
            f"/api/pairs/{self.failed_pair.id}/action/",
            data=json.dumps({"action": "approve"}),
            content_type="application/json",
        )
        self.assertEqual(ok_mut.status_code, 200)
        self.assertTrue(ok_mut.json()["success"])
        self.assertTrue(
            AdminAuditLog.objects.filter(
                actor=self.admin,
                action="support.assist_action",
                target_label="eagles_tl_sup",
            ).exists()
        )

        # 3. Stop session via /api/support/stop/
        stop_resp = self.client.post("/api/support/stop/")
        self.assertEqual(stop_resp.status_code, 200)
        self.assertTrue(stop_resp.json()["ended"])

        status_resp = self.client.get("/api/support/status/")
        self.assertFalse(status_resp.json()["active"])
