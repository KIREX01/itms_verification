"""MUST_FIX (2026-12-09): production incidents that must not come back in the redesign.

1. Phone/walk uploads belong to the signed-in operator and their own ITMS account, never the shared session.
2. Warehouse codes: named companies before role words; EAGLE (HAOJUE) never filed under AGM (SPIRO).
3. Photos: /backoffice/photos/ for admins; /api/images/ limited to the caller's bonds.
4. Quality flag gate does not crash on an unsaved pair.
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings

from core.models import (EvidenceImage, IngestionBatch, InstallationOrder, OperatorITMSSession, QualityFlag,
                         VehicleInstallationPair)
from core.services import vault_service
from core.services.itms_web_client import _derive_facility_code


class MobileBatchOwnershipTests(TestCase):
    def setUp(self):
        self.akena = User.objects.create_user("akena", "kiregeyafrancis@gmail.com", "pw-Strong-123")
        self.gerrad = User.objects.create_user("gerrad", "kirex314@gmail.com", "pw-Strong-123")
        OperatorITMSSession.objects.create(user=self.akena, itms_email="e.akena@itms-ug.com")
        OperatorITMSSession.objects.create(user=self.gerrad, itms_email="a.gerrad@itms-ug.com")

    @patch("core.services.itms_web_client.get_current_itms_account", return_value="a.gerrad@itms-ug.com")
    def test_each_operator_gets_their_own_batch_and_itms_account(self, _global):
        a = vault_service.get_or_create_mobile_batch(user=self.akena)
        g = vault_service.get_or_create_mobile_batch(user=self.gerrad)
        self.assertNotEqual(a.pk, g.pk)
        self.assertEqual(a.operator, self.akena)
        self.assertEqual(a.account_email, "e.akena@itms-ug.com")  # ITMS login, not the shared session
        self.assertEqual(g.account_email, "a.gerrad@itms-ug.com")
        self.assertEqual(vault_service.get_or_create_mobile_batch(user=self.akena).pk, a.pk)

    def test_walk_batches_stay_with_their_operator(self):
        a = vault_service.get_or_create_uturn_batch(uturn_session_id="walk-1", user=self.akena)
        self.assertNotEqual(vault_service.get_or_create_uturn_batch(uturn_session_id="walk-1", user=self.gerrad).pk, a.pk)
        self.assertEqual(vault_service.get_or_create_uturn_batch(uturn_session_id="walk-1", user=self.akena).pk, a.pk)

    def test_itms_session_email_beats_the_local_email(self):
        self.assertEqual(vault_service._resolve_batch_email("", self.akena), "e.akena@itms-ug.com")


class OrderMatcherAccountTests(TestCase):
    def test_pair_without_email_takes_its_batch_account(self):
        from core.matcher.order_matcher import _resolve_pair_account_email
        batch = IngestionBatch.objects.create(batch_id="BATCH-MF-1", facility_code="AGM", account_email="e.akena@itms-ug.com")
        f = EvidenceImage.objects.create(batch=batch, file_hash="c" * 64, original_source_path="f.jpg", vault_file="v/f.jpg",
                                         orientation=EvidenceImage.Orientation.FRONT)
        pair = VehicleInstallationPair.objects.create(front_image=f, registration_number_detected="UMA011RP", account_email="")
        self.assertEqual(_resolve_pair_account_email(pair), "e.akena@itms-ug.com")


class FacilityCodeTests(TestCase):
    def test_spiro_and_eagle_never_share_a_code(self):
        seen = []
        names = ["AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION", "AGM SOLUTIONS UGANDA LIMITED (SPIRO) - STORAGE",
                 "EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION", "EAGLE GENERAL TRADERS (HAOJUE) - STORAGE"]
        for n in names:
            seen.append(_derive_facility_code(n, seen))
        self.assertEqual(seen, ["AGM", "AGM_STORAGE", "EAGLE", "EAGLE_STORAGE"])

    def test_a_similar_name_is_a_different_company(self):
        self.assertEqual(_derive_facility_code("EAGLES (INSTALLATION) UGANDA LTD", []), "EAGLES")

    def test_other_bonds_keep_store_beside_parent(self):
        seen = [_derive_facility_code("NAGURU MOTORS - INSTALLATION", [])]
        self.assertEqual(_derive_facility_code("NAGURU MOTORS - STORAGE", seen), f"{seen[0]}_STORAGE")


class QualityGateTests(TestCase):
    def test_unsaved_pair_does_not_crash_and_order_flag_still_blocks(self):
        from core.services.quality_flag_service import blocking_flags_for_pair
        order = InstallationOrder.objects.create(order_number="PO-UMA011RP-091226", registration_number="UMA011RP",
                                                 status=InstallationOrder.Status.PENDING, facility_code="AGM")
        self.assertEqual(list(blocking_flags_for_pair(VehicleInstallationPair())), [])
        flag = QualityFlag.objects.create(target_type="ORDER", order=order, bond_code="AGM", status="OPEN",
                                          reason_code=QualityFlag._meta.get_field("reason_code").choices[0][0])
        self.assertEqual(list(blocking_flags_for_pair(VehicleInstallationPair(order=order))), [flag])


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class PhotoVisibilityTests(TestCase):
    def setUp(self):
        for code, mail, h in (("AGM", "e.akena@itms-ug.com", "d"), ("EAGLE", "a.gerrad@itms-ug.com", "e")):
            b = IngestionBatch.objects.create(batch_id=f"BATCH-PH-{code}", facility_code=code, account_email=mail)
            EvidenceImage.objects.create(batch=b, file_hash=h * 64, original_source_path=f"{code}.jpg",
                                         vault_file=f"v/{code}.jpg", orientation=EvidenceImage.Orientation.FRONT)

    def test_admin_sees_every_account_in_backoffice_photos(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        c = admin_client_with_2fa(User.objects.create_superuser("owner_ph", "o@example.com", "Owner-pass-1"))
        r = c.get("/backoffice/photos/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "e.akena@itms-ug.com")
        self.assertContains(r, "a.gerrad@itms-ug.com")
        r = c.get("/backoffice/photos/?facility=EAGLE")
        self.assertContains(r, "BATCH-PH-EAGLE")
        self.assertNotContains(r, "BATCH-PH-AGM")

    def test_api_images_only_shows_the_callers_bonds(self):
        from governance.capabilities import Role
        from governance.models import BondMembership
        user = User.objects.create_user("tl_ph", "tl.ph@gmail.com", "pw-Strong-123")
        BondMembership.objects.create(user=user, bond_code="AGM", role=Role.TEAM_LEADER)
        from governance.models import CompanyEmailLink
        CompanyEmailLink.objects.create(user=user, email="tl.ph@itms-ug.com", status="VERIFIED")
        from core.models import OperatorITMSSession   # their connected ITMS account sees the AGM batch
        OperatorITMSSession.objects.create(user=user, itms_email="e.akena@itms-ug.com")
        c = Client()
        c.force_login(user)
        with patch("core.services.bond_service.get_user_allowed_bond_codes", return_value={"AGM"}):
            resp = c.get("/api/images/")
        self.assertEqual(resp.status_code, 200, resp.content[:300])
        data = resp.json()["data"]
        self.assertEqual([i["batch_id"] for i in data["images"]], ["BATCH-PH-AGM"])
        self.assertEqual(data["facilities"], ["AGM"])

    def test_operator_cannot_see_other_itms_accounts_even_within_same_bond(self):
        from governance.capabilities import Role
        from governance.models import BondMembership, CompanyEmailLink
        from core.models import OperatorITMSSession

        other_b = IngestionBatch.objects.create(
            batch_id="BATCH-PH-AGM-OTHER", facility_code="AGM", account_email="other.tl@itms-ug.com"
        )
        EvidenceImage.objects.create(
            batch=other_b, file_hash="f" * 64, original_source_path="other.jpg",
            vault_file="v/other.jpg", orientation=EvidenceImage.Orientation.FRONT,
        )
        user = User.objects.create_user("tl_ph2", "tl.ph2@gmail.com", "pw-Strong-123")
        BondMembership.objects.create(user=user, bond_code="AGM", role=Role.TEAM_LEADER)
        CompanyEmailLink.objects.create(user=user, email="tl.ph2@itms-ug.com", status="VERIFIED")
        OperatorITMSSession.objects.create(user=user, itms_email="e.akena@itms-ug.com", active_bond_code="AGM")
        c = Client()
        c.force_login(user)
        resp = c.get("/api/images/")
        self.assertEqual(resp.status_code, 200)
        batch_ids = [i["batch_id"] for i in resp.json()["data"]["images"]]
        self.assertIn("BATCH-PH-AGM", batch_ids)
        self.assertNotIn("BATCH-PH-AGM-OTHER", batch_ids)
        self.assertNotIn("BATCH-PH-EAGLE", batch_ids)
