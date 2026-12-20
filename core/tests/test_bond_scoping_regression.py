"""Regression tests for multi-bond scoping, pair ownership, order sync, and auto-rematch."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.matcher import association
from core.models import (
    EvidenceImage,
    IngestionBatch,
    InstallationKit,
    InstallationOrder,
    OperatorITMSSession,
    OperatorProfile,
    VehicleInstallationPair,
    Warehouse,
)
from core.services import bond_service, order_sync
from core.services.itms_web_client import ITMSWebClient

User = get_user_model()


@override_settings(CLOSE_DEVICE_ADMISSION=False)
class MultiBondScopingRegressionTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        # Warehouses
        self.wh_agm = Warehouse.objects.create(
            warehouse_uuid="8c59352a-41a6-4548-adb1-e79ca80b6a15",
            code="AGM",
            name="AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION",
            is_active_bond=True,
        )
        self.wh_eagle = Warehouse.objects.create(
            warehouse_uuid="4ecb69dd-e8d5-434e-be0e-f85cb84b8cb4",
            code="EAGLE",
            name="EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION",
            is_active_bond=False,
        )

        # Operator at EAGLE
        self.eagle_user = User.objects.create_user(
            username="atine_test",
            email="kirex314@gmail.com",
            password="test-password-123",
        )
        OperatorProfile.objects.create(
            user=self.eagle_user,
            active_facility="EAGLE",
            allowed_facilities=["EAGLE", "EAGLE_STORAGE"],
        )
        OperatorITMSSession.objects.create(
            user=self.eagle_user,
            itms_email="a.gerrad@itms-ug.com",
            itms_user_uuid="eagle-uuid-1",
            cookies={"_identity-frontend": "valid-cookie"},
            is_authenticated=True,
            expires_at=self.now + timedelta(days=7),
            active_bond_code="EAGLE",
            active_bond_name=self.wh_eagle.name,
            active_warehouse=self.wh_eagle,
            active_warehouse_uuid=self.wh_eagle.warehouse_uuid,
        )

        # Operator at AGM
        self.agm_user = User.objects.create_user(
            username="agm_test",
            email="agm@example.com",
            password="test-password-123",
        )
        OperatorProfile.objects.create(
            user=self.agm_user,
            active_facility="AGM",
            allowed_facilities=["AGM"],
        )
        OperatorITMSSession.objects.create(
            user=self.agm_user,
            itms_email="e.akena@itms-ug.com",
            itms_user_uuid="agm-uuid-1",
            cookies={"_identity-frontend": "valid-cookie-agm"},
            is_authenticated=True,
            expires_at=self.now + timedelta(days=7),
            active_bond_code="AGM",
            active_bond_name=self.wh_agm.name,
            active_warehouse=self.wh_agm,
            active_warehouse_uuid=self.wh_agm.warehouse_uuid,
        )

    def _make_batch(self, batch_id: str, user, facility: str, email: str, label: str, ingested: int = 0, offset_min: int = 0):
        return IngestionBatch.objects.create(
            batch_id=batch_id,
            source_type=IngestionBatch.SourceType.MOBILE,
            source_label=label,
            operator=user,
            facility_code=facility,
            account_email=email,
            total_files=ingested,
            ingested_count=ingested,
            created_at=self.now + timedelta(minutes=offset_min),
        )

    def _make_image(self, batch, hash_suffix: str, plate: str, orientation: str, offset_sec: int = 0):
        return EvidenceImage.objects.create(
            batch=batch,
            file_hash=f"{hash_suffix:0<64}",
            original_source_path=f"/tmp/uturn_{orientation.lower()}_{hash_suffix}.jpg",
            vault_file=f"vault/test/{hash_suffix}.jpg",
            detected_plate=plate,
            orientation=orientation,
            captured_at=self.now + timedelta(seconds=offset_sec),
            ingested_at=self.now + timedelta(seconds=offset_sec),
        )

    def test_derive_facility_code_prefers_specific_bond_over_installation(self):
        self.assertEqual(
            bond_service.derive_facility_code_from_name("EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION"),
            "EAGLE",
        )
        self.assertEqual(
            bond_service.derive_facility_code_from_name("EAGLE GENERAL TRADERS (HAOJUE) - STORAGE"),
            "EAGLE_STORAGE",
        )
        self.assertEqual(
            bond_service.derive_facility_code_from_name("AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION"),
            "AGM",
        )
        self.assertEqual(
            bond_service.derive_facility_code_from_name("AGM SOLUTIONS UGANDA LIMITED (SPIRO) - STORAGE"),
            "AGM_STORAGE",
        )

    def test_association_inherits_batch_facility_and_account(self):
        order = InstallationOrder.objects.create(
            order_number="PO-UMA123RS-191226",
            registration_number="UMA123RS",
            warehouse_name=self.wh_eagle.name,
            warehouse_id=self.wh_eagle.warehouse_uuid,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
            status=InstallationOrder.Status.PENDING,
            is_active_on_itms=True,
            is_archived=False,
        )
        batch = self._make_batch(
            "BATCH-20261219-105607-eagle1",
            self.eagle_user,
            "EAGLE",
            "a.gerrad@itms-ug.com",
            "Walk Batch #1 (191226) [UTURN-TEST-1]",
            ingested=2,
        )
        self._make_image(batch, "r1", "UMA123RS", EvidenceImage.Orientation.REAR, 0)
        self._make_image(batch, "f1", "UMA123RS", EvidenceImage.Orientation.FRONT, 10)

        with patch("core.services.itms_web_client.get_current_itms_account", return_value="e.akena@itms-ug.com"):
            association.run_association(batch_id=batch.batch_id)

        pair = VehicleInstallationPair.objects.get(registration_number_detected="UMA123RS")
        self.assertEqual(pair.facility_code, "EAGLE")
        self.assertEqual(pair.account_email, "a.gerrad@itms-ug.com")
        self.assertEqual(pair.operator, self.eagle_user)
        self.assertEqual(pair.order, order)
        self.assertEqual(pair.verification_status, VehicleInstallationPair.VerificationStatus.PENDING_REVIEW)

    def test_queue_prefers_non_empty_batch_and_includes_stale_facility_pair_via_batch(self):
        walk_batch = self._make_batch(
            "BATCH-20261219-111020-walk2",
            self.eagle_user,
            "EAGLE",
            "a.gerrad@itms-ug.com",
            "Walk Batch #2 (191226)",
            ingested=2,
            offset_min=0,
        )
        # Newer empty mobile session opened later
        self._make_batch(
            "BATCH-20261219-113000-empty",
            self.eagle_user,
            "EAGLE",
            "a.gerrad@itms-ug.com",
            "Mobile Camera Session #1",
            ingested=0,
            offset_min=20,
        )
        f_img = self._make_image(walk_batch, "wf1", "UMA966RR", EvidenceImage.Orientation.FRONT, 0)
        r_img = self._make_image(walk_batch, "wr1", "UMA966RR", EvidenceImage.Orientation.REAR, 5)
        # Simulate historical bug: pair stamped 'AGM' even though batch is 'EAGLE'
        VehicleInstallationPair.objects.create(
            registration_number_detected="UMA966RR",
            front_image=f_img,
            rear_image=r_img,
            facility_code="AGM",
            operator=self.eagle_user,
            account_email="a.gerrad@itms-ug.com",
            is_complete=True,
            verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT,
        )
        # Separate AGM pair belonging to AGM batch must NOT appear for EAGLE user
        agm_batch = self._make_batch(
            "BATCH-20261219-111500-agm1",
            self.agm_user,
            "AGM",
            "e.akena@itms-ug.com",
            "AGM Walk Batch #1",
            ingested=2,
            offset_min=5,
        )
        af_img = self._make_image(agm_batch, "af1", "UMA555AA", EvidenceImage.Orientation.FRONT, 0)
        ar_img = self._make_image(agm_batch, "ar1", "UMA555AA", EvidenceImage.Orientation.REAR, 5)
        VehicleInstallationPair.objects.create(
            registration_number_detected="UMA555AA",
            front_image=af_img,
            rear_image=ar_img,
            facility_code="AGM",
            operator=self.agm_user,
            account_email="e.akena@itms-ug.com",
            is_complete=True,
            verification_status=VehicleInstallationPair.VerificationStatus.APPROVED,
        )

        client = Client()
        client.force_login(self.eagle_user)

        resp = client.get("/api/pairs/?batch=ACTIVE&status=ALL")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["active_batch_id"], walk_batch.batch_id)
        self.assertEqual([p["registration_number_detected"] for p in data["pairs"]], ["UMA966RR"])

        # /api/stats/ must be scoped to EAGLE and NOT show AGM's approved pair
        stats_resp = client.get("/api/stats/")
        self.assertEqual(stats_resp.status_code, 200)
        stats = stats_resp.json()["stats"]
        self.assertEqual(stats["approved"], 0)
        self.assertEqual(stats["total_pairs"], 1)

        # /api/history/ must also exclude AGM's pair
        hist_resp = client.get("/api/history/?date_scope=ALL")
        self.assertEqual(hist_resp.status_code, 200)
        plates = [item["plate"] for item in hist_resp.json()["items"]]
        self.assertIn("UMA966RR", plates)
        self.assertNotIn("UMA555AA", plates)

    def test_order_and_kit_sync_resolve_eagle_facility_code(self):
        fake_session = MagicMock()
        fake_session.user_email = "a.gerrad@itms-ug.com"
        fake_session.user_uuid = "eagle-uuid-1"
        fake_store = MagicMock()
        fake_store.session = fake_session
        client = ITMSWebClient(session_store=fake_store, user=self.eagle_user)

        with patch("core.services.config_service.get_active_bond", return_value={"code": "AGM", "name": "AGM"}):
            client.sync_orders_to_local_db([
                {
                    "order_number": "PO-UMA700RS-191226",
                    "registration_number": "UMA 700RS",
                    "warehouse": self.wh_eagle.name,
                    "warehouse_id": self.wh_eagle.warehouse_uuid,
                    "order_status": "Ready for installation",
                    "action_url": "/installation-orders/installation?id=u1",
                    "is_archived": False,
                }
            ])
            client.sync_kits_to_local_db([
                {
                    "kit_code": "IK-UMA700RS",
                    "registration_number": "UMA 700RS",
                    "warehouse": self.wh_eagle.name,
                    "status": "New",
                }
            ])

        ord_obj = InstallationOrder.objects.get(order_number="PO-UMA700RS-191226")
        self.assertEqual(ord_obj.facility_code, "EAGLE")
        kit_obj = InstallationKit.objects.get(kit_code="IK-UMA700RS")
        self.assertEqual(kit_obj.facility_code, "EAGLE")

        # EAGLE operator sees it in Link Order dropdown
        http_client = Client()
        http_client.force_login(self.eagle_user)
        resp = http_client.get("/api/orders/?for_linking=1")
        self.assertEqual(resp.status_code, 200)
        order_nums = [o["order_number"] for o in resp.json()["orders"]]
        self.assertIn("PO-UMA700RS-191226", order_nums)

    def test_rematch_unlinked_conflict_pairs_moves_to_pending_review_not_approved(self):
        batch = self._make_batch(
            "BATCH-20261219-105607-rematch",
            self.eagle_user,
            "EAGLE",
            "a.gerrad@itms-ug.com",
            "Walk Batch #1",
            ingested=2,
        )
        f_img = self._make_image(batch, "rmf1", "UMA964RR", EvidenceImage.Orientation.FRONT, 0)
        r_img = self._make_image(batch, "rmr1", "UMA964RR", EvidenceImage.Orientation.REAR, 5)
        pair = VehicleInstallationPair.objects.create(
            registration_number_detected="UMA964RR",
            front_image=f_img,
            rear_image=r_img,
            facility_code="EAGLE",
            operator=self.eagle_user,
            account_email="a.gerrad@itms-ug.com",
            is_complete=True,
            verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT,
            order=None,
        )
        order = InstallationOrder.objects.create(
            order_number="PO-UMA964RR-191226",
            registration_number="UMA964RR",
            warehouse_name=self.wh_eagle.name,
            warehouse_id=self.wh_eagle.warehouse_uuid,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
            status=InstallationOrder.Status.PENDING,
            is_active_on_itms=True,
            is_archived=False,
        )

        resolved = order_sync.rematch_unlinked_conflict_pairs()
        self.assertEqual(resolved, 1)

        pair.refresh_from_db()
        self.assertEqual(pair.order, order)
        self.assertEqual(pair.verification_status, VehicleInstallationPair.VerificationStatus.PENDING_REVIEW)
        self.assertNotEqual(pair.verification_status, VehicleInstallationPair.VerificationStatus.APPROVED)
