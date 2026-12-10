"""Expired ITMS sign-ins are noticed on any call, shown to the person and in Backoffice, and skipped."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from core.models import OperatorITMSSession
from core.services import account_scope
from core.services.itms_web_client import URL_PATH_LOGIN, background_sync_clients, get_web_client


class ExpiryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("tl_exp", password="x")
        OperatorITMSSession.objects.create(
            user=self.user, itms_email="exp@itms.ug", is_authenticated=True,
            cookies={"_identity-frontend": "abc"}, expires_at=timezone.now() + timedelta(days=5))

    def test_landing_on_login_page_marks_the_sign_in_expired(self):
        client = get_web_client(user=self.user)
        resp = mock.Mock(url=f"https://stock.itms.ug{URL_PATH_LOGIN}", status_code=200)
        client._note_if_signed_out("https://stock.itms.ug/installation-orders", resp)
        sess = OperatorITMSSession.objects.get(user=self.user)
        self.assertFalse(sess.is_authenticated)
        self.assertIn("expired", sess.last_status_message.lower())
        status = get_web_client(user=self.user).get_status()
        self.assertTrue(status["expired"])
        rows = account_scope.expired_itms_signins()
        self.assertEqual([r["email"] for r in rows], ["exp@itms.ug"])

    def test_signing_in_itself_is_not_an_expiry(self):
        client = get_web_client(user=self.user)
        resp = mock.Mock(url=f"https://stock.itms.ug{URL_PATH_LOGIN}", status_code=200)
        client._note_if_signed_out(f"https://stock.itms.ug{URL_PATH_LOGIN}", resp)
        self.assertTrue(OperatorITMSSession.objects.get(user=self.user).is_authenticated)

    def test_deliberate_sign_out_is_not_listed(self):
        OperatorITMSSession.objects.filter(user=self.user).update(is_authenticated=False,
                                                                 last_status_message="Logged out")
        self.assertEqual(account_scope.expired_itms_signins(), [])

    @override_settings(DEPLOYMENT_ROLE="central")
    def test_background_sync_skips_sessions_past_expiry(self):
        self.assertEqual(len(background_sync_clients()), 1)
        OperatorITMSSession.objects.filter(user=self.user).update(expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(background_sync_clients(), [])
        self.assertEqual(len(account_scope.expired_itms_signins()), 1)


class PageBudgetTests(TestCase):
    def _client(self):
        from core.services.itms_web_client import ITMSWebClient
        c = ITMSWebClient()
        c._breaker_active = lambda: False
        return c

    def test_page_reads_get_two_short_attempts_writes_keep_full_retries(self):
        from core.services import itms_web_client as w
        c = self._client()
        seen = []
        c._send_with_retries = lambda method, url, attempts, key, **kw: seen.append((method, attempts, kw.get("timeout"))) or mock.Mock(status_code=200, url=url)
        token = w.set_page_request(True)
        try:
            c._request_with_retry("GET", "https://stock.itms.ug/x", max_attempts=4, timeout=30)
            c._request_with_retry("POST", "https://stock.itms.ug/y", max_attempts=4, timeout=30)
        finally:
            w.reset_page_request(token)
        c._request_with_retry("GET", "https://stock.itms.ug/z", max_attempts=4, timeout=30)
        self.assertEqual(seen, [("GET", 2, 12.0), ("POST", 4, 30), ("GET", 4, 30)])

    def test_page_read_does_not_wait_out_a_slow_down(self):
        from core.services import itms_web_client as w
        c = self._client()
        busy = mock.Mock(status_code=429, headers={"Retry-After": "40"}, url="https://stock.itms.ug/x")
        session = mock.Mock()
        session.get.return_value = busy
        c.get_session = lambda: session
        token = w.set_page_request(True)
        try:
            with mock.patch("time.sleep") as slept:
                resp = c._send_with_retries("GET", "https://stock.itms.ug/x", 2, None)
        finally:
            w.reset_page_request(token)
        self.assertEqual(resp.status_code, 429)
        slept.assert_not_called()
        self.assertEqual(session.get.call_count, 1)

    def test_background_threads_get_full_retries(self):
        from core.services import bond_scope
        from core.services import itms_web_client as w
        token = w.set_page_request(True)
        try:
            self.assertFalse(bond_scope.carry(w.in_page_request)())
        finally:
            w.reset_page_request(token)
