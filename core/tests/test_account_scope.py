"""Each person sees only their ITMS account's orders, kits, captures (decisions of 2026-12-10)."""
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from core.models import (IngestionBatch, InstallationKit, InstallationOrder, KitAccess, OperatorITMSSession,
                         OrderAccess)
from core.services import account_scope
from governance.models import BondMembership


def _member(role, bond="AGM", team_leader_id=None):
    return SimpleNamespace(role=role, bond_code=bond, team_leader_id=team_leader_id)


class AccountScopeTests(TestCase):
    def setUp(self):
        self.tl_a = User.objects.create_user("tl_a", password="x")
        self.tl_b = User.objects.create_user("tl_b", password="x")
        self.helper = User.objects.create_user("helper", password="x")
        self.sup = User.objects.create_user("sup", password="x")
        OperatorITMSSession.objects.create(user=self.tl_a, itms_email="A@itms.ug", is_authenticated=True)
        OperatorITMSSession.objects.create(user=self.tl_b, itms_email="b@itms.ug", is_authenticated=True)
        self.memberships = {
            self.tl_a.pk: [_member("TEAM_LEADER")], self.tl_b.pk: [_member("TEAM_LEADER")],
            self.helper.pk: [_member("HELPER", team_leader_id=self.tl_a.pk)],
            self.sup.pk: [_member("SUPERVISOR")],
        }
        patches = [
            mock.patch("governance.services.authz.enforcement_enabled", return_value=True),
            mock.patch("governance.services.authz.effective_memberships",
                       side_effect=lambda u: self.memberships.get(u.pk, [])),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        with account_scope.unscoped():
            self.o_a = InstallationOrder.objects.create(order_number="ORD-A", registration_number="UAA111A",
                                                        account_email="a@itms.ug")
            self.o_b = InstallationOrder.objects.create(order_number="ORD-B", registration_number="UBB222B",
                                                        account_email="b@itms.ug")
            self.k_a = InstallationKit.objects.create(kit_code="IK-A", registration_number="UAA111A")
            self.k_b = InstallationKit.objects.create(kit_code="IK-B", registration_number="UBB222B")
        account_scope.grant_orders(["ORD-A"], "a@itms.ug")
        account_scope.grant_orders(["ORD-B"], "b@itms.ug")
        account_scope.grant_kits(["IK-A"], "a@itms.ug")
        account_scope.grant_kits(["IK-B"], "b@itms.ug")

    def _orders(self, user):
        with account_scope.scope_of(user):
            return set(InstallationOrder.objects.values_list("order_number", flat=True))

    def _kits(self, user):
        with account_scope.scope_of(user):
            return set(InstallationKit.objects.values_list("kit_code", flat=True))

    def test_team_leader_sees_only_own_account(self):
        self.assertEqual(self._orders(self.tl_a), {"ORD-A"})
        self.assertEqual(self._kits(self.tl_b), {"IK-B"})

    def test_helper_sees_assigned_team_leaders_account(self):
        self.assertEqual(self._orders(self.helper), {"ORD-A"})
        self.assertEqual(self._kits(self.helper), {"IK-A"})
        self.assertEqual(account_scope.capture_account_for(self.helper), "")  # no real membership row yet
        BondMembership.objects.create(user=self.helper, bond_code="AGM", role="HELPER", team_leader=self.tl_a)
        self.assertEqual(account_scope.capture_account_for(self.helper, "AGM"), "a@itms.ug")

    def test_supervisor_and_superuser_see_whole_bond(self):
        self.assertEqual(self._orders(self.sup), {"ORD-A", "ORD-B"})
        with account_scope.unscoped():
            InstallationOrder.objects.create(order_number="ORD-EAGLE", registration_number="UEE333E",
                                             account_email="e@itms.ug", facility_code="EAGLE")
        self.assertNotIn("ORD-EAGLE", self._orders(self.sup))     # never another bond's orders

    def test_supervisor_at_one_bond_team_leader_at_another(self):
        mixed = User.objects.create_user("mixed", password="x")
        OperatorITMSSession.objects.create(user=mixed, itms_email="m@itms.ug")
        self.memberships[mixed.pk] = [_member("SUPERVISOR", "EAGLE"), _member("TEAM_LEADER", "AGM")]
        with account_scope.unscoped():
            InstallationOrder.objects.create(order_number="ORD-EAGLE", registration_number="UEE333E",
                                             account_email="e@itms.ug", facility_code="EAGLE")
            InstallationOrder.objects.create(order_number="ORD-M", registration_number="UMM444M",
                                             account_email="m@itms.ug", facility_code="AGM")
        # Whole EAGLE; at AGM only their own account (not ORD-A / ORD-B).
        self.assertEqual(self._orders(mixed), {"ORD-EAGLE", "ORD-M"})

    def test_report_account_follows_role(self):
        BondMembership.objects.create(user=self.helper, bond_code="AGM", role="HELPER", team_leader=self.tl_a)
        self.assertEqual(account_scope.report_account_for(self.helper, "AGM"), "a@itms.ug")
        self.assertEqual(account_scope.report_account_for(self.tl_b, "AGM"), "b@itms.ug")
        self.assertIsNone(account_scope.report_account_for(self.sup, "AGM"))
        admin = User.objects.create_superuser("root", password="x")
        self.assertEqual(self._orders(admin), {"ORD-A", "ORD-B"})

    def test_person_without_itms_account_sees_nothing_but_own_captures(self):
        nobody = User.objects.create_user("nobody", password="x")
        self.memberships[nobody.pk] = [_member("TEAM_LEADER")]
        self.assertEqual(self._orders(nobody), set())
        with account_scope.unscoped():
            IngestionBatch.objects.create(batch_id="B-NOBODY", operator=nobody)
            IngestionBatch.objects.create(batch_id="B-A", operator=self.tl_a, account_email="a@itms.ug")
        with account_scope.scope_of(nobody):
            self.assertEqual(set(IngestionBatch.objects.values_list("batch_id", flat=True)), {"B-NOBODY"})
        with account_scope.scope_of(self.helper):
            self.assertEqual(set(IngestionBatch.objects.values_list("batch_id", flat=True)), {"B-A"})

    def test_shared_order_visible_to_both_and_owner_never_flips(self):
        account_scope.grant_orders(["ORD-A"], "b@itms.ug")
        self.assertEqual(self._orders(self.tl_b), {"ORD-A", "ORD-B"})
        self.assertEqual(InstallationOrder.all_accounts.get(order_number="ORD-A").account_email, "a@itms.ug")
        self.assertEqual(OrderAccess.objects.filter(order=self.o_a).count(), 2)

    def test_sync_writer_keeps_first_owner_and_records_access(self):
        from core.services.itms_web_client import ITMSWebClient
        client = ITMSWebClient.__new__(ITMSWebClient)
        client.session_store = SimpleNamespace(session=SimpleNamespace(user_email="B@itms.ug", user_uuid=""))
        with account_scope.scope_of(self.tl_b):   # started from a page: the writer still sees every row
            client.sync_orders_to_local_db([{"order_number": "ORD-A", "registration_number": "UAA111A",
                                              "status": "Pending"}])
        order = InstallationOrder.all_accounts.get(order_number="ORD-A")
        self.assertEqual(order.account_email, "a@itms.ug")
        self.assertTrue(OrderAccess.objects.filter(order=order, account_email="b@itms.ug").exists())
        self.assertEqual(InstallationOrder.all_accounts.filter(order_number="ORD-A").count(), 1)

    def test_kits_from_orders_inherit_accounts(self):
        with account_scope.unscoped():
            InstallationKit.objects.create(kit_code="IK-NEW", registration_number="UAA111A")
        account_scope.grant_kits_from_orders(["IK-NEW"])
        self.assertEqual(set(KitAccess.objects.filter(kit__kit_code="IK-NEW").values_list("account_email", flat=True)),
                         {"a@itms.ug"})

    def test_flag_off_or_enforcement_off_shows_everything(self):
        with mock.patch("governance.services.flags.feature_on", return_value=False):
            self.assertEqual(self._orders(self.tl_a), {"ORD-A", "ORD-B"})

    def test_photo_visibility_follows_batch(self):
        with account_scope.unscoped():
            batch = IngestionBatch.objects.create(batch_id="B-B", operator=self.tl_b, account_email="b@itms.ug")
        image = SimpleNamespace(batch=batch)
        self.assertFalse(account_scope.image_visible(image, self.tl_a))
        self.assertTrue(account_scope.image_visible(image, self.tl_b))
        self.assertTrue(account_scope.image_visible(image, self.sup))


@override_settings(DEPLOYMENT_ROLE="central")
class CentralSessionTests(TestCase):
    def test_background_clients_one_per_account_and_userless_never_borrows(self):
        from core.services.itms_web_client import ITMSWebSessionStore, background_sync_clients
        a = User.objects.create_user("a1", password="x")
        b = User.objects.create_user("b1", password="x")
        c = User.objects.create_user("c1", password="x")
        OperatorITMSSession.objects.create(user=a, itms_email="a@itms.ug", is_authenticated=True)
        OperatorITMSSession.objects.create(user=b, itms_email="b@itms.ug", is_authenticated=True)
        OperatorITMSSession.objects.create(user=c, itms_email="A@itms.ug", is_authenticated=True)  # same account
        clients = background_sync_clients()
        self.assertEqual(len(clients), 2)
        store = ITMSWebSessionStore()
        self.assertFalse(getattr(store.session, "user_email", ""))
