"""Backoffice switches: Device sign-up and Request access can be turned off."""
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from governance.models import AccessRequest
from governance.services import flags, switches

DETAILS = {"action": "send", "first_name": "akello", "last_name": "Grace", "email": "Akello.Grace@Gmail.com"}


def _off(key):
    flags.set_flag(f"switch.{key}", False)


@override_settings(DEPLOYMENT_ROLE="central", CLOSE_DEVICE_ADMISSION=True)
class SignupSwitchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = Client()

    def _send(self, data=None):
        with mock.patch("core.services.email_service.send_device_code_email", return_value=(True, "")) as send:
            return self.c.post("/device/", data or DETAILS), send

    def test_both_switches_are_on_by_default_and_listed(self):
        keys = {s["key"]: s["value"] for s in switches.all_switches()}
        self.assertTrue(keys["signup.device_enabled"])
        self.assertTrue(keys["access.requests_enabled"])

    def test_device_signup_off_refuses_new_people(self):
        _off("signup.device_enabled")
        r, send = self._send()
        self.assertContains(r, "New accounts can&#x27;t be created here right now", status_code=403)
        send.assert_not_called()

    def test_device_signup_off_still_unlocks_existing_people(self):
        _off("signup.device_enabled")
        User.objects.create_user("akello", "akello.grace@gmail.com", "Str0ng-pass!x")
        r, send = self._send()
        self.assertRedirects(r, "/device/?step=code", fetch_redirect_response=False)
        r = self.c.post("/device/", {"action": "verify", "code": send.call_args.kwargs["code"]})
        self.assertRedirects(r, "/login/?unlocked=1", fetch_redirect_response=False)

    def test_turning_signup_off_after_the_code_stops_the_signup(self):
        r, send = self._send()
        _off("signup.device_enabled")
        r = self.c.post("/device/", {"action": "verify", "code": send.call_args.kwargs["code"]})
        self.assertContains(r, "New accounts can&#x27;t be created here right now", status_code=403)
        self.assertFalse(User.objects.exists())


@override_settings(DEPLOYMENT_ROLE="central", CLOSE_DEVICE_ADMISSION=False)
class RequestAccessSwitchTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        # Flipping a switch from Backoffice also writes this machine's config file: put it back.
        from core.services import config_service
        config_service.set_setting("access.requests_enabled", True)

    def test_requests_off_closes_the_form_and_hides_the_link(self):
        User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")  # not first run
        r = Client().get("/login/", secure=True)
        self.assertEqual(r.status_code, 200, r.get("Location"))
        self.assertContains(r, "Request access")
        _off("access.requests_enabled")
        page = Client().get("/access/request/")
        self.assertContains(page, "Access requests are closed right now")
        self.assertNotContains(page, 'name="full_name"')
        Client().post("/access/request/", {"full_name": "Akello Grace", "email": "a@gmail.com",
                                           "requested_role": "HELPER", "bond_code": "AGM"})
        self.assertFalse(AccessRequest.objects.exists())
        self.assertNotContains(Client().get("/login/", secure=True), "Request access")

    def test_backoffice_can_flip_the_switch(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        admin = User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")
        c = admin_client_with_2fa(admin)
        with override_settings(GOVERNANCE_ENFORCE=True):
            c.get("/backoffice/controls/")
            c.post("/backoffice/controls/", {"action": "switch", "key": "access.requests_enabled",
                                             "value": "off", "reason": "closing sign-ups",
                                             "confirm_password": "Owner-pass-1"})
        self.assertFalse(switches.is_on("access.requests_enabled"))
