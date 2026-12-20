"""
Tests for Monthly Operational & Stock Summary Query and CSV Export APIs.
"""
from datetime import date

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.models import (
    DailyStockLedger,
    IngestionBatch,
    InstallationOrder,
    PlateCategory,
    StockBondTransfer,
    StockDelivery,
    StockDispatchScan,
    StockReturnScan,
    VehicleInstallationPair,
)
from governance.capabilities import Role
from governance.models import BondMembership


class MonthlyReportsApiTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("m_admin", "admin@kirex.online", "pw-Strong-123")
        self.eagles_tl = User.objects.create_user("m_eagles", "eagles@kirex.online", "pw-Strong-123")
        BondMembership.objects.create(
            user=self.eagles_tl,
            bond_code="EAGLES",
            role=Role.TEAM_LEADER,
            status=BondMembership.Status.ACTIVE,
        )

        # Seed Dec 2026 orders across EAGLES and AGM
        self.ord_eag_inst = InstallationOrder.objects.create(
            order_number="PO-UMA301AA-081226",
            registration_number="UMA301AA",
            status=InstallationOrder.Status.INSTALLED,
            order_status="Installed",
            is_archived=True,
            service_type="First Time Registration",
            installation_officer="Officer Jane",
            facility_code="EAGLES",
            warehouse_name="EAGLES Bonded Warehouse",
        )
        self.ord_eag_pend = InstallationOrder.objects.create(
            order_number="PO-UMA302BB-091226",
            registration_number="UMA302BB",
            status=InstallationOrder.Status.PENDING,
            order_status="Under installation",
            is_archived=False,
            service_type="Replacement",
            facility_code="EAGLES",
            warehouse_name="EAGLES Bonded Warehouse",
        )
        self.ord_agm_inst = InstallationOrder.objects.create(
            order_number="PO-UMA901ZZ-081226",
            registration_number="UMA901ZZ",
            status=InstallationOrder.Status.INSTALLED,
            order_status="Installed",
            is_archived=True,
            facility_code="AGM",
            warehouse_name="AGM Bonded Warehouse",
        )

        # Seed pairs
        IngestionBatch.objects.create(batch_id="BATCH-20261208-EAG", facility_code="EAGLES")
        VehicleInstallationPair.objects.create(
            registration_number_detected="UMA301AA",
            order=self.ord_eag_inst,
            verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED,
            facility_code="EAGLES",
            is_complete=True,
        )
        VehicleInstallationPair.objects.create(
            registration_number_detected="UMA901ZZ",
            order=self.ord_agm_inst,
            verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED,
            facility_code="AGM",
            is_complete=True,
        )

        # Seed stock ledger & movements for Dec 2026
        DailyStockLedger.objects.create(
            facility_code="EAGLES",  # stock rows belong to a bond (MUST_FIX 6)
            work_date=date(2026, 12, 8),
            work_date_suffix="081226",
            warehouse_name="EAGLES Bonded Warehouse",
            opening_stock=100,
            opening_balance_psv=70,
            opening_balance_pmo=30,
            delivered_count=50,
            kits_received_psv=40,
            kits_received_pmo=10,
            installed_count=1,
            closing_stock=149,
            closing_balance_psv=109,
            closing_balance_pmo=40,
        )
        StockDelivery.objects.create(
            facility_code="EAGLES",  # stock rows belong to a bond (MUST_FIX 6)
            delivery_number="DN-20261208-01",
            supplier="EAGLES Central Depot",
            plate_category=PlateCategory.PSV,
            delivery_date=date(2026, 12, 8),
            total_plates_count=40,
            notes="EAGLES intake",
        )
        StockBondTransfer.objects.create(
            facility_code="EAGLES",  # stock rows belong to a bond (MUST_FIX 6)
            transfer_number="TRF-IN-20261208-01",
            transfer_type=StockBondTransfer.TransferType.TRANSFER_IN,
            plate_category=PlateCategory.PMO,
            other_bond_name="EAGLES Partner",
            transfer_date=date(2026, 12, 8),
            plates_count=5,
            notes="EAGLES transfer",
        )
        StockDispatchScan.objects.create(
            facility_code="EAGLES",  # stock rows belong to a bond (MUST_FIX 6)
            registration_number="UMA301AA",
            bond_code="EAGLES",
            plate_category=PlateCategory.PSV,
            work_date=date(2026, 12, 8),
            work_date_suffix="081226",
        )
        StockReturnScan.objects.create(
            facility_code="EAGLES",  # stock rows belong to a bond (MUST_FIX 6)
            registration_number="UMA302BB",
            plate_category=PlateCategory.PSV,
            work_date=date(2026, 12, 8),
            work_date_suffix="081226",
            notes="EAGLES return",
        )

    def test_monthly_summary_scoped_to_eagles_team_leader(self):
        self.client.force_login(self.eagles_tl)
        # Even if Eagles TL tries requesting ?bond=AGM, they remain scoped to EAGLES
        resp = self.client.get(reverse("core:api_reports_monthly"), {"month": "2026-12", "bond": "AGM"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["month"], "2026-12")
        self.assertEqual(data["bond_code"], "EAGLES")
        self.assertEqual(data["orders"]["total"], 2)
        self.assertEqual(data["orders"]["installed"], 1)
        self.assertEqual(data["orders"]["pending"], 1)
        self.assertEqual(data["pairs"]["total"], 1)
        self.assertEqual(data["pairs"]["submitted"], 1)
        self.assertEqual(data["stock"]["opening"]["total"], 100)
        self.assertEqual(data["stock"]["received"]["total"], 50)
        self.assertEqual(data["stock"]["transfer_in"]["total"], 5)
        self.assertEqual(data["stock"]["dispatched"]["total"], 1)
        self.assertEqual(data["stock"]["returned"]["total"], 1)
        self.assertEqual(data["stock"]["closing"]["total"], 149)
        self.assertGreaterEqual(len(data["daily_rows"]), 1)

    def test_admin_monthly_summary_all_bonds_and_csv_export(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:api_reports_monthly"), {"month": "2026-12", "bond": "ALL"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["bond_code"], "ALL")
        self.assertEqual(data["orders"]["total"], 3)
        self.assertEqual(data["orders"]["installed"], 2)

        csv_resp = self.client.get(
            reverse("core:api_reports_monthly_export"),
            {"month": "2026-12", "bond": "EAGLES", "section": "all"},
        )
        self.assertEqual(csv_resp.status_code, 200)
        self.assertTrue(csv_resp["Content-Type"].startswith("text/csv"))
        self.assertIn("CLOSE_Monthly_Report_EAGLES_2026-12.csv", csv_resp["Content-Disposition"])
        body = csv_resp.content.decode("utf-8")
        self.assertIn("EXECUTIVE MONTHLY TOTALS", body)
        self.assertIn("DAILY SHIFT BREAKDOWN", body)
        self.assertIn("INSTALLATION ORDERS", body)
        self.assertIn("VERIFICATION PAIRS & SUBMISSIONS", body)
        self.assertIn("STOCK MOVEMENTS", body)
        self.assertIn("PO-UMA301AA-081226", body)
        self.assertNotIn("PO-UMA901ZZ-081226", body)

    def test_invalid_month_returns_400(self):
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("core:api_reports_monthly"), {"month": "not-a-month"})
        self.assertEqual(resp.status_code, 400)
