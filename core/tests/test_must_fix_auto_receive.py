"""MUST_FIX 7 (auto-receive only): kits that newly appear in a bond on ITMS kit sync are recorded as received."""
from django.test import TestCase

from core.models import InstallationKit, StockDelivery, StockDeliveryItem
from core.services import bond_scope
from core.services.itms_web_client import ITMSWebClient

EAGLE_STORE = "EAGLE GENERAL TRADERS (HAOJUE) - STORAGE"
EAGLE_INST = "EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION"
SPIRO_INST = "AGM SOLUTIONS UGANDA LIMITED (SPIRO) - INSTALLATION"


def kit(code, plate, wh, status="New"):
    return {"kit_code": code, "registration_number": plate, "warehouse": wh, "status": status}


class AutoReceiveTests(TestCase):
    def setUp(self):
        self.client_itms = ITMSWebClient()

    def sync(self, *kits):
        return self.client_itms.sync_kits_to_local_db(list(kits))

    def received(self, bond):
        with bond_scope.bond_scope(bond):
            return sorted(StockDeliveryItem.objects.filter(delivery__in=StockDelivery.objects.all())
                          .values_list("registration_number", flat=True))

    def test_first_sync_is_starting_stock_not_a_delivery(self):
        res = self.sync(kit("IK-UMA100EA", "UMA100EA", EAGLE_STORE))
        self.assertEqual(res["auto_received"], {})
        self.assertEqual(StockDelivery.all_bonds.count(), 0)

    def test_new_kits_are_received_once_in_their_own_bond(self):
        self.sync(kit("IK-UMA100EA", "UMA100EA", EAGLE_STORE), kit("IK-UMA100SP", "UMA100SP", SPIRO_INST))
        res = self.sync(kit("IK-UMA101EA", "UMA 101EA", EAGLE_STORE), kit("IK-UMA102EA", "UMA102EA", EAGLE_STORE),
                        kit("IK-UMA103EA", "UMA103EA", EAGLE_STORE, status="Installed"))
        self.assertEqual(res["auto_received"], {"EAGLE": 2})
        self.assertEqual(self.received("EAGLE"), ["UMA101EA", "UMA102EA"])
        self.assertEqual(self.received("AGM"), [])
        d = StockDelivery.all_bonds.get()
        self.assertEqual((d.facility_code, d.total_plates_count, d.supplier), ("EAGLE", 2, "ITMS kit sync"))
        self.assertTrue(d.delivery_number.startswith("ITMS-EAGLE-"))
        # The same kits again (or moving storage -> installation) are not counted twice.
        res = self.sync(kit("IK-UMA101EA", "UMA101EA", EAGLE_INST))
        self.assertEqual(res["auto_received"], {})
        self.assertEqual(StockDeliveryItem.objects.count(), 2)

    def test_kit_leaving_the_store_counts_if_never_received(self):
        InstallationKit.objects.create(kit_code="IK-UMA200EA", registration_number="UMA200EA",
                                       warehouse=EAGLE_STORE, facility_code="EAGLE_STORAGE")
        res = self.sync(kit("IK-UMA200EA", "UMA200EA", EAGLE_INST))
        self.assertEqual(res["auto_received"], {"EAGLE": 1})

    def test_a_bond_correction_is_not_a_delivery(self):
        InstallationKit.objects.create(kit_code="IK-UMA300EA", registration_number="UMA300EA",
                                       warehouse=EAGLE_INST, facility_code="AGM")  # filed under the wrong bond
        InstallationKit.objects.create(kit_code="IK-UMA301EA", registration_number="UMA301EA",
                                       warehouse=EAGLE_INST, facility_code="EAGLE")
        res = self.sync(kit("IK-UMA300EA", "UMA300EA", EAGLE_INST))
        self.assertEqual(res["auto_received"], {})
        self.assertEqual(InstallationKit.objects.get(kit_code="IK-UMA300EA").facility_code, "EAGLE")

    def test_ledger_counts_auto_received_kits(self):
        from core.services import date_service, stock_monitoring_service as sms
        self.sync(kit("IK-UMA400EA", "UMA400EA", EAGLE_STORE))
        self.sync(kit("IK-UMA401EA", "UMA401EA", EAGLE_STORE), kit("IK-UMA402EA", "UMA402EA", EAGLE_STORE))
        with bond_scope.bond_scope("EAGLE"):
            sms.compute_daily_reconciliation(date_service.format_date_suffix(date_service.today_kampala()))
        with bond_scope.bond_scope("EAGLE"):
            from core.models import DailyStockLedger
            led = DailyStockLedger.objects.get()
        self.assertEqual(led.delivered_count, 2)
        self.assertEqual(led.facility_code, "EAGLE")


class AutoReceiveSpacedPlateTests(TestCase):
    def test_hand_entered_plate_with_a_space_is_not_received_again(self):
        client = ITMSWebClient()
        client.sync_kits_to_local_db([kit("IK-UMA100EA", "UMA100EA", EAGLE_STORE)])   # bond known
        with bond_scope.bond_scope("EAGLE"):
            d = StockDelivery.objects.create(delivery_number="MANUAL-1", facility_code="EAGLE")
            StockDeliveryItem.objects.create(delivery=d, registration_number="UMA 387RN")
        res = client.sync_kits_to_local_db([kit("IK-UMA387RN", "UMA387RN", EAGLE_STORE)])
        self.assertEqual(res["auto_received"], {})
        self.assertEqual(StockDeliveryItem.objects.count(), 1)
