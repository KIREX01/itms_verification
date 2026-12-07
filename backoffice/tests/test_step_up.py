"""Backoffice step-up: confirm the password once, then 15 minutes without asking again.

Burning an account (permanent) always asks for the password. Passing 2-step sign-in counts as a confirmation.
"""
import time
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings

from backoffice import stepup
from backoffice.tests.test_backoffice import admin_client_with_2fa
from governance.capabilities import Role
from governance.models import AccountState, BondMembership


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
@patch("core.services.email_service.send_2fa_verification_code", return_value=(True, "sent"))
@patch("core.services.email_service.send_access_request_admin_alert", return_value=(True, "sent"))
class StepUpWindowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("owner", "owner@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        self.tl = User.objects.create_user("tl_su", "tl.su@gmail.com", "Tl-pass-123!")
        BondMembership.objects.create(user=self.tl, bond_code="AGM", role=Role.TEAM_LEADER)
        self.url = f"/backoffice/people/{self.tl.pk}/"

    def _status(self):
        return AccountState.objects.get(user=self.tl).status

    def test_without_a_recent_confirmation_the_password_is_required(self, *_):
        self.c.post(self.url, {"action": "suspend", "reason": "check"})
        self.assertNotEqual(self._status(), "SUSPENDED")

    def test_one_confirmation_covers_the_next_actions(self, *_):
        self.c.post(self.url, {"action": "suspend", "reason": "check", "confirm_password": "Owner-pass-1"})
        self.assertEqual(self._status(), "SUSPENDED")
        # No password this time: still inside the 15-minute window.
        self.c.post(self.url, {"action": "reinstate", "reason": "ok"})
        self.assertEqual(self._status(), "ACTIVE")

    def test_a_wrong_password_does_not_open_the_window(self, *_):
        self.c.post(self.url, {"action": "suspend", "reason": "check", "confirm_password": "wrong"})
        self.assertNotEqual(self._status(), "SUSPENDED")
        self.c.post(self.url, {"action": "suspend", "reason": "check"})
        self.assertNotEqual(self._status(), "SUSPENDED")

    def test_the_window_expires(self, *_):
        self.c.post(self.url, {"action": "suspend", "reason": "check", "confirm_password": "Owner-pass-1"})
        later = time.time() + stepup.WINDOW_SECONDS + 5
        with patch("backoffice.stepup.time.time", return_value=later):
            self.c.post(self.url, {"action": "reinstate", "reason": "ok"})
        self.assertEqual(self._status(), "SUSPENDED")

    def test_burn_always_asks_for_the_password(self, *_):
        self.c.post(self.url, {"action": "suspend", "reason": "check", "confirm_password": "Owner-pass-1"})
        self.c.post(self.url, {"action": "burn", "reason": "fraud", "confirm_username": self.tl.username})
        self.assertNotEqual(self._status(), "BURNED")
        self.c.post(self.url, {"action": "burn", "reason": "fraud", "confirm_username": self.tl.username,
                               "confirm_password": "Owner-pass-1"})
        self.assertEqual(self._status(), "BURNED")

    def test_pages_hide_the_password_field_inside_the_window(self, *_):
        self.assertContains(self.c.get(self.url), 'name="confirm_password"')
        self.c.post(self.url, {"action": "suspend", "reason": "check", "confirm_password": "Owner-pass-1"})
        page = self.c.get(self.url).content.decode()
        # Only the burn form still asks.
        self.assertEqual(page.count('name="confirm_password"'), 1)

    def test_passing_two_step_sign_in_opens_the_window(self, *_):
        from governance.services import totp
        with patch.object(totp, "verify", return_value=True):
            session = self.c.session
            session.pop(totp.SESSION_KEY, None)
            session.save()
            self.c.post("/backoffice/2fa/", {"code": "123456"})
        self.c.post(self.url, {"action": "suspend", "reason": "check"})
        self.assertEqual(self._status(), "SUSPENDED")
