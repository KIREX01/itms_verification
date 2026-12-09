"""MUST_FIX 5 and 6 (2026-12-09): Reports totals and stock rows stay inside one account / bond."""
import threading
from datetime import date

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import Client, RequestFactory, TestCase

from core.models import (DailyStockLedger, EvidenceImage, IngestionBatch, InstallationOrder, OperatorITMSSession,
                         StockDispatchScan, Warehouse)
from core.services import bond_scope, bond_service, report_service
from core.services.itms_web_client import facility_code_for_warehouse_name


class StockRowsStayInTheirBondTests(TestCase):
    def test_rows_are_stamped_and_read_per_bond(self):
        with bond_scope.bond_scope("EAGLE"):
            StockDispatchScan.objects.create(registration_number="UMA001EA", work_date_suffix="091226")
        with bond_scope.bond_scope("AGM"):
            StockDispatchScan.objects.create(registration_number="UMA002AG", work_date_suffix="091226")
            self.assertEqual(list(StockDispatchScan.objects.values_list("registration_number", flat=True)), ["UMA002AG"])
        with bond_scope.bond_scope("EAGLE"):
            self.assertEqual(StockDispatchScan.objects.get().facility_code, "EAGLE")
            self.assertEqual(StockDispatchScan.objects.filter(work_date_suffix="091226").count(), 1)
        # Outside a request (terminal app, jobs) every bond is visible; all_bonds is always cross-bond.
        self.assertEqual(StockDispatchScan.objects.count(), 2)
        with bond_scope.bond_scope("AGM"):
            self.assertEqual(StockDispatchScan.all_bonds.count(), 2)

    def test_no_bond_means_agm_like_before(self):
        self.assertEqual(StockDispatchScan.objects.create(registration_number="UMA003AG").facility_code, "AGM")

    def test_one_ledger_per_bond_per_day(self):
        day = date(2026, 12, 9)
        for code in ("AGM", "EAGLE"):
            with bond_scope.bond_scope(code):
                DailyStockLedger.objects.create(work_date=day, work_date_suffix="091226")
        with bond_scope.bond_scope("EAGLE"):
            self.assertEqual(DailyStockLedger.objects.get(work_date=day).facility_code, "EAGLE")
            with self.assertRaises(IntegrityError), transaction.atomic():
                DailyStockLedger.objects.create(work_date=day, work_date_suffix="091226")

    def test_background_threads_keep_the_request_bond(self):
        seen = []
        with bond_scope.bond_scope("EAGLE"):
            t = threading.Thread(target=bond_scope.carry(lambda: seen.append(bond_scope.current_bond())))
        t.start(); t.join()
        self.assertEqual(seen, ["EAGLE"])

    def test_active_bond_follows_the_request(self):
        Warehouse.objects.create(warehouse_uuid="wh-eagle", code="EAGLE", name="EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION")
        with bond_scope.bond_scope("EAGLE"):
            self.assertEqual(bond_service.get_active_bond(),
                             {"code": "EAGLE", "name": "EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION"})


class RequestBondTests(TestCase):
    def setUp(self):
        from governance.capabilities import Role
        from governance.models import BondMembership, CompanyEmailLink
        self.user = User.objects.create_user("eagle_tl", "eagle.tl@gmail.com", "pw-Strong-123")
        BondMembership.objects.create(user=self.user, bond_code="EAGLE", role=Role.TEAM_LEADER)
        CompanyEmailLink.objects.create(user=self.user, email="a.gerrad@itms-ug.com", status="VERIFIED")

    def _req(self, path):
        r = RequestFactory().get(path)
        r.user = self.user
        return r

    def test_operator_pages_work_in_the_persons_bond(self):
        self.assertEqual(bond_scope.bond_for_request(self._req("/api/stock/ledger/")), "EAGLE")

    def test_admin_and_backoffice_see_every_bond(self):
        self.assertEqual(bond_scope.bond_for_request(self._req("/backoffice/photos/")), "")
        self.assertEqual(bond_scope.bond_for_request(self._req("/admin/core/stockdispatchscan/")), "")


class KitWarehouseBondTests(TestCase):
    def test_kit_warehouse_names_map_to_their_bond(self):
        self.assertEqual(facility_code_for_warehouse_name("EAGLE GENERAL TRADERS (HAOJUE) - STORAGE"), "EAGLE_STORAGE")
        self.assertEqual(facility_code_for_warehouse_name("AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION"), "AGM")
        self.assertEqual(facility_code_for_warehouse_name(""), "")

    def test_synced_warehouse_code_wins(self):
        Warehouse.objects.create(warehouse_uuid="wh-cfao", code="CFAO", name="CFAO MOTORS")
        self.assertEqual(facility_code_for_warehouse_name("cfao motors"), "CFAO")


class ReportTotalsScopeTests(TestCase):
    def setUp(self):
        self.akena = User.objects.create_user("akena_r", "kiregeyafrancis@gmail.com", "pw-Strong-123")
        OperatorITMSSession.objects.create(user=self.akena, itms_email="e.akena@itms-ug.com", active_bond_code="AGM")
        for mail, code, h in (("e.akena@itms-ug.com", "AGM", "1"), ("a.gerrad@itms-ug.com", "EAGLE", "2")):
            b = IngestionBatch.objects.create(batch_id=f"BATCH-R-{code}", facility_code=code, account_email=mail)
            EvidenceImage.objects.create(batch=b, file_hash=h * 64, original_source_path=f"{code}.jpg",
                                         vault_file=f"v/{code}.jpg", orientation=EvidenceImage.Orientation.FRONT)
            InstallationOrder.objects.create(order_number=f"PO-UMA{h}00AA-091226", registration_number=f"UMA{h}00AA",
                                             status=InstallationOrder.Status.PENDING, facility_code=code,
                                             account_email=mail)

    def test_scope_is_the_persons_own_itms_account(self):
        self.assertEqual(report_service.report_scope_for_user(self.akena)[0], "e.akena@itms-ug.com")

    def test_totals_only_count_the_callers_account(self):
        everything = report_service.get_system_totals(scope="ALL", target_date="ALL")
        mine = report_service.get_system_totals(scope="ALL", target_date="ALL", account_email="e.akena@itms-ug.com",
                                                facility_code="AGM")
        self.assertEqual(everything["orders"]["total"], 2)
        self.assertEqual(mine["orders"]["total"], 1)
        self.assertEqual(mine["photos"]["total"], 1)

    def test_a_day_is_still_read_when_an_account_is_given(self):
        # Regression for the production patch: the account filter used to swallow the chosen day.
        dd = report_service.get_date_driven_plate_totals("091226", account_email="e.akena@itms-ug.com")
        self.assertEqual(dd["selected_date_suffix"], "091226")


class MigrationRepairTests(TestCase):
    def test_eagle_kits_and_their_scans_move_to_eagle(self):
        import importlib

        from django.apps import apps

        from core.models import InstallationKit, SafeAuditScan
        mig = importlib.import_module("core.migrations.0036_stock_rows_belong_to_a_bond")
        InstallationKit.objects.create(kit_code="IK-UMA700EA", registration_number="UMA 700EA", facility_code="AGM",
                                       warehouse="EAGLE GENERAL TRADERS (HAOJUE) - STORAGE")
        InstallationKit.objects.create(kit_code="IK-UMA701SP", registration_number="UMA701SP", facility_code="AGM",
                                       warehouse="AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION")
        StockDispatchScan.objects.create(registration_number="UMA700EA", facility_code="AGM")
        SafeAuditScan.objects.create(registration_number="UMA 700EA", facility_code="AGM")
        StockDispatchScan.objects.create(registration_number="UMA701SP", facility_code="AGM")

        mig.repair_bonds(apps, None)

        self.assertEqual(InstallationKit.objects.get(kit_code="IK-UMA700EA").facility_code, "EAGLE_STORAGE")
        self.assertEqual(InstallationKit.objects.get(kit_code="IK-UMA701SP").facility_code, "AGM")
        self.assertEqual(StockDispatchScan.objects.get(registration_number="UMA700EA").facility_code, "EAGLE")
        self.assertEqual(SafeAuditScan.objects.get().facility_code, "EAGLE")
        self.assertEqual(StockDispatchScan.objects.get(registration_number="UMA701SP").facility_code, "AGM")
