"""Fixes from the 2026-12-10 review of sign-in and device activation."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, RequestFactory, TestCase, override_settings
from django.utils import timezone

from core.models import AuthorizedDevice, EmailAccessRequest
from core.services import device_access_service as das
from governance.models import AccessRequest, BondMembership
from governance.services import device_admission, onboarding


@override_settings(DEPLOYMENT_ROLE="central")
class OlderFlowRetiredTests(TestCase):
    def test_old_request_and_activation_pages_lead_to_device_page(self):
        for path in ("/access/device-request/", "/access/activate/"):
            self.assertRedirects(Client().get(path), "/device/", fetch_redirect_response=False)
            self.assertRedirects(Client().post(path, {"email": "a@b.c", "activation_code": "123456"}),
                                 "/device/", fetch_redirect_response=False)

    def test_code_for_a_request_nobody_approved_unlocks_nothing(self):
        req = EmailAccessRequest.objects.create(email="victim@example.com", activation_code="424242",
                                                status=EmailAccessRequest.Status.PENDING)
        ok, msg, dev = das.activate_with_code(RequestFactory().post("/"), "victim@example.com", "424242")
        self.assertFalse(ok)
        self.assertIsNone(dev)
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")

    def test_activation_never_lifts_a_block(self):
        user = User.objects.create_user("op", "op@example.com", "Str0ng-pass!")
        EmailAccessRequest.objects.create(email="op@example.com", activation_code="111222",
                                          status=EmailAccessRequest.Status.APPROVED)
        rf = RequestFactory()
        request = rf.post("/", REMOTE_ADDR="203.0.113.9", HTTP_USER_AGENT="X")
        ident = das.extract_device_identity(request)
        AuthorizedDevice.objects.create(device_id=ident["device_id"], user=user, status="BLOCKED")
        ok, _msg, dev = das.activate_with_code(request, "op@example.com", "111222")
        self.assertEqual(AuthorizedDevice.objects.get(device_id=ident["device_id"]).status, "BLOCKED")

    def test_wrong_activation_codes_counted_atomically(self):
        cache.clear()
        for _ in range(das.ACTIVATION_CODE_MAX_FAILURES):
            das.activate_with_code(None, "someone@example.com", "000000")
        ok, msg, _ = das.activate_with_code(None, "someone@example.com", "000001")
        self.assertIn("Too many", msg)


class ClientSentIdentityIgnoredTests(TestCase):
    def test_device_id_and_mac_from_the_client_are_ignored(self):
        approved = AuthorizedDevice.objects.create(device_id="DEV-APPROVED1", status="APPROVED",
                                                   mac_address="AA:BB:CC:DD:EE:FF")
        rf = RequestFactory()
        req = rf.get("/?device_id=DEV-APPROVED1&device_mac=AA:BB:CC:DD:EE:FF", REMOTE_ADDR="203.0.113.7",
                     HTTP_X_DEVICE_ID="DEV-APPROVED1", HTTP_X_DEVICE_MAC="AA:BB:CC:DD:EE:FF")
        ident = das.extract_device_identity(req)
        self.assertNotEqual(ident["device_id"], approved.device_id)
        self.assertEqual(ident["mac_address"], "")


@override_settings(DEPLOYMENT_ROLE="central", CLOSE_DEVICE_ADMISSION=True)
class QrNeverSignsInWhereTheGateIsOnTests(TestCase):
    def test_qr_link_on_an_approved_device_does_not_sign_in_as_its_owner(self):
        owner = User.objects.create_user("tl", "tl@example.com", "Str0ng-pass!")
        other = User.objects.create_user("helper", "helper@example.com", "Str0ng-pass!")
        dev = AuthorizedDevice.objects.create(device_id="DEV-HELPER1", status="APPROVED", user=other)
        c = Client()
        c.cookies["itms_device_trust"] = das.sign_device_trust_token(dev.device_id, "helper@example.com")
        token = das.generate_qr_pairing_token(user=owner)
        c.get(f"/mobile/?pair_token={token}")
        self.assertNotEqual(c.session.get("_auth_user_id"), str(owner.pk))


@override_settings(DEPLOYMENT_ROLE="central", CLOSE_DEVICE_ADMISSION=False)
class SignInMessageTests(TestCase):
    def setUp(self):
        User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")
        self.u = User.objects.create_user("sleeper", "secret.person@example.com", "Str0ng-pass!", is_active=False)

    def test_wrong_password_on_an_inactive_account_reveals_nothing(self):
        r = Client().post("/login/", {"username": "sleeper", "password": "guess"}, secure=True)
        self.assertNotContains(r, "secret.person@example.com")
        self.assertNotContains(r, "awaiting")
        self.assertContains(r, "Incorrect username or password")

    def test_right_password_says_waiting_for_activation_without_the_email(self):
        r = Client().post("/login/", {"username": "sleeper", "password": "Str0ng-pass!"}, secure=True)
        self.assertContains(r, "waiting for the administrator to activate")
        self.assertNotContains(r, "secret.person@example.com")


@override_settings(DEPLOYMENT_ROLE="central")
class DeviceCodeAndSignupTests(TestCase):
    def test_wrong_guesses_count_even_from_a_stale_copy(self):
        dev = AuthorizedDevice.objects.create(device_id="DEV-X", status="PENDING")
        dev.access_code_hash, dev.access_code_email = "0" * 64, "a@example.com"
        dev.access_code_expires_at = timezone.now() + timedelta(minutes=10)
        dev.save()
        stale = [AuthorizedDevice.objects.get(pk=dev.pk) for _ in range(device_admission.CODE_MAX_ATTEMPTS)]
        req = RequestFactory().post("/device/")
        for copy in stale:   # all loaded before any guess, like parallel requests
            with self.assertRaises(ValueError):
                device_admission.verify_device_code(req, copy, "123456")
        dev.refresh_from_db()
        self.assertEqual(dev.access_code_attempts, device_admission.CODE_MAX_ATTEMPTS)
        with self.assertRaisesMessage(ValueError, "Too many wrong codes"):
            device_admission.verify_device_code(req, AuthorizedDevice.objects.get(pk=dev.pk), "123456")

    def _signup(self, email="new.person@example.com"):
        req = RequestFactory().post("/signup/")
        from django.contrib.sessions.backends.db import SessionStore
        req.session = SessionStore()
        onboarding.start_verified_signup(req, email, "New", "Person", "DEV-SIGNUP")
        with mock.patch("governance.services.onboarding._alert_admins_new_signup"):
            return onboarding.self_signup(req, "new.person", "Kampala-Kits-2026", "Kampala-Kits-2026", "New", "Person")

    def test_only_devices_that_proved_the_email_join_the_new_account(self):
        claimed = AuthorizedDevice.objects.create(device_id="DEV-CLAIM", request_email="new.person@example.com",
                                                  access_code_email="new.person@example.com")
        proven = AuthorizedDevice.objects.create(device_id="DEV-PROVEN", authorized_email="new.person@example.com")
        user = self._signup()
        claimed.refresh_from_db(); proven.refresh_from_db()
        self.assertIsNone(claimed.user)
        self.assertEqual(proven.user, user)

    def test_expired_invite_gives_no_role(self):
        admin = User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")
        AccessRequest.objects.create(full_name="New Person", email="new.person@example.com", requested_role="TEAM_LEADER",
                                     bond_code="EAGLE", status=AccessRequest.Status.GRANTED, granted_role="TEAM_LEADER",
                                     granted_bond="EAGLE", reviewed_by=admin, reviewed_at=timezone.now(),
                                     invite_expires_at=timezone.now() - timedelta(hours=1))
        user = self._signup()
        self.assertFalse(BondMembership.objects.filter(user=user).exists())

    def test_second_account_for_the_same_email_is_refused(self):
        User.objects.create_user("first", "new.person@example.com", "x")
        with self.assertRaises(onboarding.OnboardingError):
            self._signup()
        self.assertEqual(User.objects.filter(email__iexact="new.person@example.com").count(), 1)
