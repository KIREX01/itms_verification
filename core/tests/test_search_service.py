"""Unit and integration tests for centralized SearchService and bond/day scoping."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from core.models import (
    EvidenceImage,
    IngestionBatch,
    InstallationKit,
    InstallationOrder,
    OperatorITMSSession,
    OperatorProfile,
    SubmissionAuditLog,
    VehicleInstallationPair,
    Warehouse,
)
from core.services import date_service, search_service

User = get_user_model()


@override_settings(CLOSE_DEVICE_ADMISSION=False)
class SearchServiceUnitAndApiTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.today = date_service.today_kampala()
        self.today_sfx = date_service.format_date_suffix(self.today)
        self.old_day = self.today - timedelta(days=3)
        self.old_sfx = date_service.format_date_suffix(self.old_day)

        self.wh_eagle = Warehouse.objects.create(
            warehouse_uuid="4ecb69dd-e8d5-434e-be0e-f85cb84b8cb4",
            code="EAGLE",
            name="EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION",
            is_active_bond=True,
        )
        self.wh_agm = Warehouse.objects.create(
            warehouse_uuid="8c59352a-41a6-4548-adb1-e79ca80b6a15",
            code="AGM",
            name="AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION",
            is_active_bond=False,
        )

        self.eagle_user = User.objects.create_user(
            username="eagle_search_op",
            email="eagle.op@itms-ug.com",
            password="test-password-123",
        )
        OperatorProfile.objects.create(
            user=self.eagle_user,
            active_facility="EAGLE",
            allowed_facilities=["EAGLE"],
        )
        OperatorITMSSession.objects.create(
            user=self.eagle_user,
            itms_email="a.gerrad@itms-ug.com",
            itms_user_uuid="eagle-search-uuid",
            cookies={"_identity-frontend": "valid-cookie"},
            is_authenticated=True,
            expires_at=self.now + timedelta(days=7),
            active_bond_code="EAGLE",
            active_bond_name=self.wh_eagle.name,
            active_warehouse=self.wh_eagle,
            active_warehouse_uuid=self.wh_eagle.warehouse_uuid,
        )

        self.agm_user = User.objects.create_user(
            username="agm_search_op",
            email="agm.op@itms-ug.com",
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
            itms_user_uuid="agm-search-uuid",
            cookies={"_identity-frontend": "valid-cookie-agm"},
            is_authenticated=True,
            expires_at=self.now + timedelta(days=7),
            active_bond_code="AGM",
            active_bond_name=self.wh_agm.name,
            active_warehouse=self.wh_agm,
            active_warehouse_uuid=self.wh_agm.warehouse_uuid,
        )

        self.client = Client()
        self.client.force_login(self.eagle_user)

    def test_parse_search_query_variants(self):
        sq_suffix = search_service.parse_search_query("598RU")
        self.assertEqual(sq_suffix.kind, "PLATE")
        self.assertEqual(sq_suffix.compact, "598RU")
        self.assertEqual(sq_suffix.plate_canonical, "598RU")
        self.assertFalse(sq_suffix.allow_vin_serial)

        sq_spaced = search_service.parse_search_query("uma 598ru")
        self.assertEqual(sq_spaced.kind, "PLATE")
        self.assertEqual(sq_spaced.plate_canonical, "UMA598RU")
        self.assertEqual(sq_spaced.spaced_plate, "UMA 598RU")

        sq_po = search_service.parse_search_query("PO-UMA598RU-241226")
        self.assertEqual(sq_po.kind, "ORDER_NUMBER")
        self.assertEqual(sq_po.plate_canonical, "UMA598RU")
        self.assertEqual(sq_po.spaced_plate, "UMA 598RU")

        sq_kit = search_service.parse_search_query("IK-UMA598RU")
        self.assertEqual(sq_kit.kind, "KIT_CODE")
        self.assertEqual(sq_kit.compact, "IKUMA598RU")

        sq_num = search_service.parse_search_query("600")
        self.assertEqual(sq_num.kind, "SHORT_NUMERIC")
        self.assertTrue(sq_num.is_short_numeric)
        self.assertFalse(sq_num.allow_vin_serial)

        sq_vin = search_service.parse_search_query("9284716600")
        self.assertEqual(sq_vin.kind, "VIN_OR_TEXT")
        self.assertTrue(sq_vin.allow_vin_serial)

    def test_linking_strict_day_excludes_unrelated_old_archived_claimed_and_other_bond(self):
        today_open = InstallationOrder.objects.create(
            order_number=f"PO-UMA598RU-{self.today_sfx}",
            registration_number="UMA598RU",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            is_active_on_itms=True,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        InstallationOrder.objects.create(
            order_number=f"PO-UMA887RU-{self.today_sfx}",
            registration_number="UMA887RU",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            is_active_on_itms=True,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        InstallationOrder.objects.create(
            order_number=f"PO-UMA955RU-{self.today_sfx}",
            registration_number="UMA955RU",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            is_active_on_itms=True,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        # Past-day open order with same plate
        InstallationOrder.objects.create(
            order_number=f"PO-UMA598RU-{self.old_sfx}",
            registration_number="UMA598RU",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            is_active_on_itms=True,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        # Archived / installed today order with same plate variant
        InstallationOrder.objects.create(
            order_number=f"PO-UMB598RU-{self.today_sfx}",
            registration_number="UMB598RU",
            status=InstallationOrder.Status.INSTALLED,
            order_status="Installed",
            is_archived=True,
            is_active_on_itms=False,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        # Cross-bond AGM order with same plate
        InstallationOrder.objects.create(
            order_number=f"PO-UMA598RU-X-{self.today_sfx}",
            registration_number="UMC598RU",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            is_active_on_itms=True,
            facility_code="AGM",
            account_email="e.akena@itms-ug.com",
        )
        # Claimed open order today
        claimed_today = InstallationOrder.objects.create(
            order_number=f"PO-UMD598RU-{self.today_sfx}",
            registration_number="UMD598RU",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            is_active_on_itms=True,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        VehicleInstallationPair.objects.create(
            registration_number_detected="UMD598RU",
            order=claimed_today,
            verification_status=VehicleInstallationPair.VerificationStatus.PENDING_REVIEW,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )

        # Search 598RU via strict endpoint: returns ONLY today's open unclaimed EAGLE order
        with patch("core.services.itms_web_client.ITMSWebClient.fetch_installation_orders", return_value={"success": False, "orders": []}), \
             patch("core.services.itms_web_client.ITMSWebClient.fetch_order_info", return_value={"success": False}):
            resp = self.client.get("/api/orders/?search=598RU&strict_day=1&include_archived=0&limit=50")
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            order_numbers = [o["order_number"] for o in data["orders"]]
            self.assertEqual(order_numbers, [today_open.order_number])

            # Searching spaced plate variant matches canonical plate
            resp_spaced = self.client.get("/api/orders/?search=UMA%20598RU&strict_day=1&include_archived=0")
            self.assertEqual([o["order_number"] for o in resp_spaced.json()["orders"]], [today_open.order_number])

            # Nonexistent plate MUST return [] (never dump 887RU/955RU)
            resp_miss = self.client.get("/api/orders/?search=999ZZ&strict_day=1&include_archived=0&limit=50")
            self.assertEqual(resp_miss.status_code, 200)
            self.assertEqual(resp_miss.json()["orders"], [])

            # for_linking=1&strict_day=1 returns all unclaimed open today EAGLE orders (NOT UMD598RU, NOT old/archived/AGM)
            resp_link = self.client.get("/api/orders/?for_linking=1&strict_day=1&include_archived=0&limit=50")
            self.assertEqual(resp_link.status_code, 200)
            link_nums = set(o["order_number"] for o in resp_link.json()["orders"])
            self.assertEqual(
                link_nums,
                {
                    today_open.order_number,
                    f"PO-UMA887RU-{self.today_sfx}",
                    f"PO-UMA955RU-{self.today_sfx}",
                },
            )

    def test_explorer_kits_detail_stock_inspect_and_lifecycle_enforce_bond_scope(self):
        eagle_kit = InstallationKit.objects.create(
            kit_code="IK-UMA598RU",
            registration_number="UMA 598RU",
            warehouse=self.wh_eagle.name,
            facility_code="EAGLE",
            status="NEW",
        )
        agm_kit = InstallationKit.objects.create(
            kit_code="IK-UMA599RU",
            registration_number="UMA 599RU",
            warehouse=self.wh_agm.name,
            facility_code="AGM",
            status="NEW",
        )
        agm_order = InstallationOrder.objects.create(
            order_number=f"PO-UMA599RU-{self.today_sfx}",
            registration_number="UMA599RU",
            status=InstallationOrder.Status.PENDING,
            is_archived=False,
            is_active_on_itms=True,
            facility_code="AGM",
            account_email="e.akena@itms-ug.com",
        )

        with patch("core.services.itms_web_client.ITMSWebClient.fetch_order_info", return_value={"success": False}):
            # Explorer kits local search as EAGLE operator must only see EAGLE kit
            exp_resp = self.client.get("/api/itms/orders/?tab=kits&source=local&search=59")
            self.assertEqual(exp_resp.status_code, 200)
            exp_orders = exp_resp.json()["orders"]
            self.assertEqual([k["kit_code"] for k in exp_orders], [eagle_kit.kit_code])

            # Detail endpoint on EAGLE kit succeeds, AGM kit/order returns 404
            ok_detail = self.client.get(f"/api/itms/orders/{eagle_kit.kit_code}/")
            self.assertEqual(ok_detail.status_code, 200)
            self.assertEqual(ok_detail.json()["order"]["kit_code"], eagle_kit.kit_code)

            blocked_kit = self.client.get(f"/api/itms/orders/{agm_kit.kit_code}/")
            self.assertEqual(blocked_kit.status_code, 404)

            blocked_order = self.client.get(f"/api/itms/orders/{agm_order.order_number}/")
            self.assertEqual(blocked_order.status_code, 404)

            # Stock inspect endpoint respects bond scope
            ok_inspect = self.client.get("/api/stock/inspect/?plate=UMA%20598RU&check_itms_live=0")
            self.assertEqual(ok_inspect.status_code, 200)
            ok_inspect_data = ok_inspect.json()
            self.assertEqual(ok_inspect_data["stock_status"]["code"], "ON_STOCK")
            self.assertEqual(ok_inspect_data["kit_profile"]["id"], eagle_kit.id)

            blocked_inspect = self.client.get("/api/stock/inspect/?plate=UMA599RU&check_itms_live=0&record_blocked=0")
            self.assertEqual(blocked_inspect.status_code, 200)
            blocked_data = blocked_inspect.json()
            self.assertEqual(blocked_data["stock_status"]["code"], "NOT_ON_STOCK")
            self.assertIsNone(blocked_data["kit_profile"]["id"])

            # Plate lifecycle respects bond scope
            ok_lc = self.client.get("/api/itms/plate-lifecycle/?plate=UMA%20598RU&live=false")
            self.assertEqual(ok_lc.status_code, 200)
            self.assertEqual(ok_lc.json()["result"]["lifecycle_state"], "UNALLOCATED_KIT")

            blocked_lc = self.client.get("/api/itms/plate-lifecycle/?plate=UMA599RU&live=false")
            self.assertEqual(blocked_lc.status_code, 200)
            self.assertEqual(blocked_lc.json()["result"]["lifecycle_state"], "UNREGISTERED")

    def test_pairs_images_and_history_server_search(self):
        batch = IngestionBatch.objects.create(
            batch_id="search_test_batch_1",
            source_type=IngestionBatch.SourceType.MOBILE,
            source_label="Search Test",
            operator=self.eagle_user,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        img_target = EvidenceImage.objects.create(
            batch=batch,
            file_hash="a" * 64,
            original_source_path="front_598ru.jpg",
            vault_file="vault/2026-12-24/front_598ru.jpg",
            orientation=EvidenceImage.Orientation.FRONT,
            detected_plate="UMA598RU",
            status=EvidenceImage.Status.NEEDS_REVIEW,
        )
        img_other = EvidenceImage.objects.create(
            batch=batch,
            file_hash="b" * 64,
            original_source_path="front_887ru.jpg",
            vault_file="vault/2026-12-24/front_887ru.jpg",
            orientation=EvidenceImage.Orientation.FRONT,
            detected_plate="UMA887RU",
            status=EvidenceImage.Status.NEEDS_REVIEW,
        )
        pair_target = VehicleInstallationPair.objects.create(
            registration_number_detected="UMA598RU",
            front_image=img_target,
            verification_status=VehicleInstallationPair.VerificationStatus.PENDING_REVIEW,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        VehicleInstallationPair.objects.create(
            registration_number_detected="UMA887RU",
            front_image=img_other,
            verification_status=VehicleInstallationPair.VerificationStatus.PENDING_REVIEW,
            facility_code="EAGLE",
            account_email="a.gerrad@itms-ug.com",
        )
        SubmissionAuditLog.objects.create(
            pair=pair_target,
            operator=self.eagle_user,
            operator_username=self.eagle_user.username,
            action=SubmissionAuditLog.Action.OPERATOR_APPROVE,
            result=SubmissionAuditLog.ResultStatus.SUCCESS,
            message="Approved UMA598RU",
        )

        # Pairs search supports spaced plate -> compact plate
        pairs_resp = self.client.get("/api/pairs/?search=UMA%20598RU")
        self.assertEqual(pairs_resp.status_code, 200)
        self.assertEqual([p["registration_number_detected"] for p in pairs_resp.json()["pairs"]], ["UMA598RU"])

        # Images search supports spaced plate -> compact OCR text
        imgs_resp = self.client.get("/api/images/?q=UMA%20598RU")
        self.assertEqual(imgs_resp.status_code, 200)
        self.assertEqual([i["detected_plate"] for i in imgs_resp.json()["data"]["images"]], ["UMA598RU"])

        # History endpoint supports ?search= filtering both logs and pairs
        hist_resp = self.client.get("/api/history/?search=UMA%20598RU")
        self.assertEqual(hist_resp.status_code, 200)
        hist_data = hist_resp.json()
        plates = {item["plate"] for item in hist_data["items"]}
        self.assertEqual(plates, {"UMA598RU"})
        self.assertGreaterEqual(len(hist_data["items"]), 2)
