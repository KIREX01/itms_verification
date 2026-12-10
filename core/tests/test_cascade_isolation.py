"""One failure stays one failure: an account's broken sync, or a slow database, never spreads."""
import os
from unittest import mock

from django.test import SimpleTestCase, TestCase

from core.services import config_service, order_sync


class PerAccountIsolationTests(TestCase):
    def test_one_failing_account_does_not_stop_the_others(self):
        good, bad = mock.MagicMock(), mock.MagicMock()
        good.account, bad.account = "good@itms.ug", "bad@itms.ug"
        bad.sync_active_orders.side_effect = RuntimeError("session expired")
        good.sync_active_orders.return_value = {"success": True, "created": 2}
        results = {s.account: order_sync._isolated(s, "active orders", s.sync_active_orders, force=True)
                   for s in (bad, good)}
        self.assertFalse(results["bad@itms.ug"]["success"])
        self.assertEqual(results["good@itms.ug"]["created"], 2)
        good.sync_active_orders.assert_called_once_with(force=True)


class CentralDatabaseTests(SimpleTestCase):
    def _config(self, role):
        env = {"DEPLOYMENT_ROLE": role, "DB_ENGINE": "postgresql"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(config_service, "test_postgres_connection",
                                  return_value={"success": False, "error": "refused"}), \
                mock.patch("time.sleep"), mock.patch("sys.argv", ["gunicorn"]), \
                mock.patch.object(config_service, "_load_env_file", return_value=None):
            return config_service.get_database_config(config_service.Path("."))

    def test_central_refuses_to_start_on_a_fallback_database(self):
        with self.assertRaises(RuntimeError):
            self._config("central")

    def test_laptop_still_falls_back_to_its_local_database(self):
        self.assertEqual(self._config("edge")["ENGINE"], "django.db.backends.sqlite3")


class SubmissionSessionTests(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User

        from core.models import InstallationOrder, OperatorITMSSession
        from governance.models import BondMembership
        self.tl = User.objects.create_user("tl_s", password="x")
        self.helper = User.objects.create_user("helper_s", password="x")
        self.other = User.objects.create_user("other_s", password="x")
        OperatorITMSSession.objects.create(user=self.tl, itms_email="tl@itms.ug", is_authenticated=True)
        OperatorITMSSession.objects.create(user=self.other, itms_email="other@itms.ug", is_authenticated=True)
        BondMembership.objects.create(user=self.helper, bond_code="AGM", role="HELPER", team_leader=self.tl)
        self.order = InstallationOrder.all_accounts.create(order_number="ORD-S", registration_number="USS1S",
                                                           account_email="other@itms.ug")

    def test_helper_submits_with_team_leader_session_only(self):
        from core.services import account_scope
        self.assertEqual(account_scope.submission_user_for(self.helper), self.tl)
        self.assertEqual(account_scope.submission_user_for(self.tl), self.tl)
        from django.contrib.auth.models import User
        lonely = User.objects.create_user("l", password="x")
        self.assertEqual(account_scope.submission_user_for(lonely), lonely)   # never someone else's session

    def test_shared_order_is_not_blocked(self):
        from core.services import account_scope
        self.assertFalse(account_scope.account_sees_order("tl@itms.ug", self.order))
        account_scope.grant_orders(["ORD-S"], "tl@itms.ug")
        self.assertTrue(account_scope.account_sees_order("TL@itms.ug", self.order))
        self.assertTrue(account_scope.account_sees_order("other@itms.ug", self.order))


class CentralKitProvisioningTests(TestCase):
    def test_each_bond_is_provisioned_on_its_own(self):
        from django.test import override_settings

        from core.models import InstallationKit, StockDelivery, StockDeliveryItem
        from core.services import kit_provisioning_service as kps
        StockDelivery.all_bonds.create(delivery_number="D-AGM", facility_code="AGM")
        d = StockDelivery.all_bonds.create(delivery_number="D-EAGLE", facility_code="EAGLE")
        StockDeliveryItem.objects.create(delivery=d, registration_number="UEA123E")
        StockDeliveryItem.objects.create(delivery=StockDelivery.all_bonds.get(delivery_number="D-AGM"),
                                         registration_number="UAG123A")
        with override_settings(DEPLOYMENT_ROLE="central"), \
                mock.patch("core.services.itms_web_client.background_sync_clients", return_value=[]):
            res = kps.sync_and_provision_warehouse_kits(sync_itms=True)
        self.assertEqual(set(res["bonds"]), {"AGM", "EAGLE"})
        self.assertEqual(InstallationKit.all_accounts.get(registration_number="UEA123E").facility_code, "EAGLE")
        self.assertEqual(InstallationKit.all_accounts.get(registration_number="UAG123A").facility_code, "AGM")
