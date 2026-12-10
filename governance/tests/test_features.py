"""Feature flags: global on/off, per-bond overrides, safe fallback, Backoffice Controls > Features."""
from unittest import mock

from django.contrib.auth.models import User
from django.db.utils import OperationalError
from django.test import TestCase, override_settings

from governance.models import AdminAuditLog, FeatureFlag
from governance.services import flags


class FeatureLookupTests(TestCase):
    def test_defaults_and_global_switch(self):
        self.assertTrue(flags.feature_on("feature.stock_auto_receive", "EAGLE"))
        flags.set_flag("feature.stock_auto_receive", False)
        self.assertFalse(flags.feature_on("feature.stock_auto_receive", "EAGLE"))

    def test_bond_override_beats_global_and_can_be_removed(self):
        flags.set_flag("feature.stock_auto_receive", False)
        flags.set_flag("feature.stock_auto_receive", True, bond_code="eagle")
        self.assertTrue(flags.feature_on("feature.stock_auto_receive", "EAGLE"))
        self.assertFalse(flags.feature_on("feature.stock_auto_receive", "AGM"))
        flags.clear_flag("feature.stock_auto_receive", "EAGLE")
        self.assertFalse(flags.feature_on("feature.stock_auto_receive", "EAGLE"))

    def test_global_only_features_ignore_the_bond(self):
        flags.set_flag("feature.backoffice_photos", True, bond_code="EAGLE")
        flags.set_flag("feature.backoffice_photos", False)
        self.assertFalse(flags.feature_on("feature.backoffice_photos", "EAGLE"))

    def test_unreadable_table_uses_the_safe_value(self):
        with mock.patch.object(FeatureFlag.objects, "filter", side_effect=OperationalError("locked")):
            self.assertTrue(flags.feature_on("feature.bond_stock_scoping"))

    def test_self_update_off_refuses_updates(self):
        from core.services.update_service import UpdateService
        flags.set_flag("feature.self_update", False)
        for res in (UpdateService.apply_update(), UpdateService.rollback_version("v1.0.0")):
            self.assertFalse(res["success"])
            self.assertIn("turned off by the administrator", res["error"])

    def test_bond_scoping_off_shows_every_bond(self):
        from core.models import StockDelivery
        from core.services import bond_scope
        StockDelivery.all_bonds.create(delivery_number="D-E", facility_code="EAGLE", supplier="x")
        StockDelivery.all_bonds.create(delivery_number="D-A", facility_code="AGM", supplier="x")
        with bond_scope.bond_scope("EAGLE"):
            self.assertEqual(StockDelivery.objects.count(), 1)
            flags.set_flag("feature.bond_stock_scoping", False)
            self.assertEqual(StockDelivery.objects.count(), 2)


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class BackofficeFeaturesTests(TestCase):
    def setUp(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        self.admin = User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)

    def _post(self, **data):
        return self.c.post("/backoffice/controls/", {"action": "feature", "reason": "pilot",
                                                     "confirm_password": "Owner-pass-1", **data})

    def test_controls_page_lists_features_and_sets_a_bond_override(self):
        page = self.c.get("/backoffice/controls/")
        self.assertContains(page, "Features")
        self.assertContains(page, "Auto-receive kits from ITMS sync")
        self._post(key="feature.stock_auto_receive", bond="EAGLE", value="off")
        self.assertFalse(flags.feature_on("feature.stock_auto_receive", "EAGLE"))
        self.assertTrue(flags.feature_on("feature.stock_auto_receive", "AGM"))
        self.assertContains(self.c.get("/backoffice/controls/"), "EAGLE: off")
        self._post(key="feature.stock_auto_receive", bond="EAGLE", value="clear")
        self.assertTrue(flags.feature_on("feature.stock_auto_receive", "EAGLE"))
        self.assertEqual(AdminAuditLog.objects.filter(action__in=["flag.set", "flag.clear"]).count(), 2)

    def test_photos_off_hides_the_page_and_link(self):
        self.assertContains(self.c.get("/backoffice/controls/"), "/backoffice/photos/")
        self._post(key="feature.backoffice_photos", value="off")
        self.assertRedirects(self.c.get("/backoffice/photos/"), "/backoffice/controls/", fetch_redirect_response=False)
        self.assertNotContains(self.c.get("/backoffice/controls/"), 'href="/backoffice/photos/"')

    def test_global_only_feature_refuses_a_bond(self):
        self._post(key="feature.backoffice_photos", bond="EAGLE", value="off")
        self.assertFalse(FeatureFlag.objects.filter(key="feature.backoffice_photos").exists())


class FeatureUsageTests(TestCase):
    def setUp(self):
        flags._usage.clear()

    def test_checks_are_counted_and_written_in_batches(self):
        from governance.models import FeatureUsageDay
        for _ in range(5):
            flags.feature_on("feature.backoffice_photos")
        self.assertFalse(FeatureUsageDay.objects.exists())     # nothing written per check
        self.assertEqual(flags.flush_usage(), 1)
        self.assertEqual(FeatureUsageDay.objects.get(key="feature.backoffice_photos").checks, 5)
        flags.feature_on("feature.backoffice_photos")
        flags.flush_usage()
        self.assertEqual(FeatureUsageDay.objects.get(key="feature.backoffice_photos").checks, 6)
        self.assertEqual(flags.usage_summary()["feature.backoffice_photos"]["checks_7d"], 6)

    def test_flag_unchecked_for_90_days_is_marked_stale(self):
        from datetime import timedelta
        from django.utils import timezone
        from governance.models import FeatureUsageDay
        old = timezone.now() - timedelta(days=120)
        FeatureUsageDay.objects.create(key="feature.self_update", day=old.date(), checks=3, last_checked_at=old)
        summary = flags.usage_summary()
        self.assertTrue(summary["feature.self_update"]["stale"])
        self.assertFalse(summary["feature.stock_auto_receive"]["stale"])   # added recently

    def test_usage_writing_never_breaks_the_caller(self):
        flags.feature_on("feature.backoffice_photos")
        with mock.patch("governance.models.FeatureUsageDay.objects.filter", side_effect=OperationalError("locked")):
            self.assertEqual(flags.flush_usage(), 0)
