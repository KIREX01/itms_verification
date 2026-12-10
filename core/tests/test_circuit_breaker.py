"""Circuit breakers: ITMS (and later email / central) fail fast after repeated outages."""
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings

from core.services import circuit_breaker as cb
from core.services.circuit_breaker import CircuitBreaker, CircuitOpenError


def _fresh(name="t", threshold=3, reset=60):
    return CircuitBreaker(name, "Test service", threshold, reset)


class BreakerStateTests(SimpleTestCase):
    def setUp(self):
        cb._enabled_cache.update(value=True, at=10**12)  # flag on, no DB read

    def tearDown(self):
        cb._enabled_cache.update(value=True, at=0.0)

    def test_opens_after_threshold_then_half_open_lets_one_test_through(self):
        b = _fresh()
        with mock.patch("core.services.circuit_breaker.time.time", return_value=1000.0):
            b.record_failure("timeout"); b.record_failure("timeout")
            self.assertTrue(b.allow())
            b.record_failure("timeout")
            self.assertFalse(b.allow())
            self.assertEqual(b.status()["state"], "OPEN")
            with self.assertRaises(CircuitOpenError) as ctx:
                b.check()
            self.assertIsInstance(ctx.exception, requests.exceptions.ConnectionError)
            self.assertIn("try again in 60 s", str(ctx.exception))
        with mock.patch("core.services.circuit_breaker.time.time", return_value=1061.0):
            self.assertTrue(b.allow())        # the one test call
            self.assertFalse(b.allow())       # everyone else still waits
            b.record_success()
            self.assertTrue(b.allow())
            self.assertEqual((b.state, b.failures, b.trips), ("CLOSED", 0, 1))

    def test_failed_test_call_reopens_at_once(self):
        b = _fresh(threshold=3)
        with mock.patch("core.services.circuit_breaker.time.time", return_value=1000.0):
            for _ in range(3):
                b.record_failure("x")
        with mock.patch("core.services.circuit_breaker.time.time", return_value=1061.0):
            self.assertTrue(b.allow())
            b.record_failure("still down")
            self.assertFalse(b.allow())
            self.assertEqual(b.seconds_until_retry(), 60)

    def test_released_test_slot_goes_to_the_next_caller(self):
        b = _fresh(threshold=1)
        with mock.patch("core.services.circuit_breaker.time.time", return_value=1000.0):
            b.record_failure("x")
        with mock.patch("core.services.circuit_breaker.time.time", return_value=1061.0):
            self.assertTrue(b.allow())
            b.release_probe()
            self.assertTrue(b.allow())

    def test_force_open_and_reset(self):
        b = _fresh()
        b.force_open(5, "ITMS maintenance tonight")
        self.assertFalse(b.allow())
        self.assertEqual(b.status()["state"], "FORCED_OPEN")
        self.assertIn("switched off by the administrator", b.message())
        b.reset()
        self.assertTrue(b.allow())

    def test_flag_off_lets_everything_through(self):
        b = _fresh(threshold=1)
        b.record_failure("x")
        cb._enabled_cache.update(value=False, at=10**12)
        self.assertTrue(b.allow())
        self.assertFalse(b.is_open())


class ITMSClientBreakerTests(TestCase):
    def setUp(self):
        from core.services.itms_web_client import ITMSWebClient
        self.Client = ITMSWebClient
        ITMSWebClient._breaker_in_tests = True
        ITMSWebClient.breaker().reset()
        ITMSWebClient.breaker().failures = 0
        cb._enabled_cache.update(value=True, at=10**12)
        self.client = ITMSWebClient(base_url="https://itms.example.test")
        self.session = mock.MagicMock()
        self.client.get_session = lambda: self.session
        self.client.reset_session = lambda: None

    def tearDown(self):
        self.Client._breaker_in_tests = False
        self.Client.breaker().reset()
        cb._enabled_cache.update(value=True, at=0.0)

    def test_one_failure_per_call_then_fail_fast_without_network(self):
        self.session.get.side_effect = requests.exceptions.ConnectTimeout("slow")
        with mock.patch("core.services.itms_web_client.time.sleep"):
            for _ in range(3):
                with self.assertRaises(requests.exceptions.ConnectTimeout):
                    self.client._request_with_retry("GET", "https://itms.example.test/x", max_attempts=2)
        self.assertEqual(self.Client.breaker().trips, 1)
        calls = self.session.get.call_count
        with self.assertRaises(CircuitOpenError):
            self.client._request_with_retry("GET", "https://itms.example.test/x")
        self.assertEqual(self.session.get.call_count, calls)   # no network call while open
        self.assertTrue(self.Client.is_circuit_open())

    def test_server_errors_count_but_a_404_does_not(self):
        bad = mock.MagicMock(status_code=503, headers={})
        ok = mock.MagicMock(status_code=404, headers={})
        self.session.get.return_value = bad
        with mock.patch("core.services.itms_web_client.time.sleep"):
            self.client._request_with_retry("GET", "https://itms.example.test/x", max_attempts=1)
        self.assertEqual(self.Client.breaker().failures, 1)
        self.session.get.return_value = ok
        self.client._request_with_retry("GET", "https://itms.example.test/x", max_attempts=1)
        self.assertEqual(self.Client.breaker().failures, 0)


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class BackofficeConnectionsTests(TestCase):
    def setUp(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        self.admin = User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")
        self.c = admin_client_with_2fa(self.admin)
        cb.get("itms").reset()

    def tearDown(self):
        cb.get("itms").reset()

    def test_services_page_lists_connections_and_admin_can_hold_and_reset(self):
        from governance.models import AdminAuditLog
        page = self.c.get("/backoffice/services/")
        self.assertContains(page, "Connections")
        self.assertContains(page, "ITMS portal")
        self.c.post("/backoffice/services/", {"kind": "breaker", "name": "itms", "action": "force_open",
                                              "minutes": "10", "reason": "ITMS maintenance",
                                              "confirm_password": "Owner-pass-1"})
        self.assertEqual(cb.get("itms").status()["state"], "FORCED_OPEN")
        self.assertContains(self.c.get("/backoffice/services/"), "held by administrator")
        self.c.post("/backoffice/services/", {"kind": "breaker", "name": "itms", "action": "reset"})
        self.assertEqual(cb.get("itms").status()["state"], "CLOSED")
        self.assertEqual(AdminAuditLog.objects.filter(action="service.breaker").count(), 2)


class SharedAccountFallbackTests(TestCase):
    def test_central_server_never_guesses_the_account_from_its_shared_session(self):
        from core.services import itms_web_client as w
        with mock.patch.object(w, "get_current_itms_account", return_value="someone.else@itms-ug.com"):
            with override_settings(DEPLOYMENT_ROLE="central"):
                self.assertEqual(w.fallback_itms_account(), "")
            with override_settings(DEPLOYMENT_ROLE="edge"):
                self.assertEqual(w.fallback_itms_account(), "someone.else@itms-ug.com")

    @override_settings(DEPLOYMENT_ROLE="central")
    def test_new_pair_takes_the_uploaders_batch_account(self):
        from core.matcher import association
        from core.models import EvidenceImage, IngestionBatch
        batch = IngestionBatch.objects.create(batch_id="B-ACC-1", account_email="tl.one@itms-ug.com")
        imgs = [EvidenceImage.objects.create(batch=batch, file_hash=f"h{i}", orientation=o, detected_plate="UGA123B")
                for i, o in enumerate(("FRONT", "REAR"))]
        with mock.patch("core.services.itms_web_client.get_current_itms_account", return_value="other@itms-ug.com"), \
                mock.patch("core.matcher.order_matcher.match_pair_to_order"):
            pair = association._resolve_group("UGA123B", imgs)
        self.assertEqual(pair.account_email, "tl.one@itms-ug.com")


class EmailBreakerAndQueueTests(TestCase):
    def setUp(self):
        cb.get("email").reset()
        cb.get("email").failures = 0
        cb._enabled_cache.update(value=True, at=10**12)
        self.key = mock.patch("core.services.email_service.get_resend_api_key", return_value="re_test")
        self.key.start()

    def tearDown(self):
        self.key.stop()
        cb.get("email").reset()
        cb._enabled_cache.update(value=True, at=0.0)

    def _resp(self, code):
        r = mock.MagicMock(status_code=code, text="x")
        r.json.return_value = {"id": "em_1"}
        return r

    def test_alert_is_queued_when_resend_is_down_and_sent_later(self):
        from core.models import EmailOutbox
        from core.services import email_service as es
        with mock.patch("core.services.email_service.requests.post",
                        side_effect=requests.exceptions.ConnectTimeout("down")):
            ok, msg = es._simple_email("tl@itms-ug.com", "New sign-up", "New sign-up", "<p>x</p>", "x")
        self.assertFalse(ok)
        self.assertIn("queued", msg)
        row = EmailOutbox.objects.get()
        self.assertEqual((row.status, row.payload["to"]), ("PENDING", ["tl@itms-ug.com"]))
        with mock.patch("core.services.email_service.requests.post", return_value=self._resp(200)) as post:
            self.assertEqual(es.flush_email_outbox()["sent"], 1)
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer re_test")
        row.refresh_from_db()
        self.assertEqual(row.status, "SENT")

    def test_codes_are_never_queued_and_breaker_fails_fast(self):
        from core.models import EmailOutbox
        from core.services import email_service as es
        with mock.patch("core.services.email_service.requests.post", return_value=self._resp(503)) as post:
            for _ in range(3):
                ok, _msg = es.send_device_code_email("a@gmail.com", "123456")
                self.assertFalse(ok)
            ok, msg = es.send_device_code_email("a@gmail.com", "123456")
        self.assertEqual(post.call_count, 3)            # the 4th never reached Resend
        self.assertIn("not responding", msg)
        self.assertFalse(EmailOutbox.objects.exists())

    def test_queued_email_backs_off_then_gives_up(self):
        from core.models import EmailOutbox
        from core.services import email_service as es
        row = EmailOutbox.objects.create(kind="notice", payload={"to": ["x@y.z"]})
        with mock.patch("core.services.email_service.requests.post", return_value=self._resp(422)):
            for _ in range(len(es._RETRY_DELAYS_MINUTES)):
                EmailOutbox.objects.filter(pk=row.pk).update(next_attempt_at=row.created_at)
                es.flush_email_outbox()
        row.refresh_from_db()
        self.assertEqual((row.status, row.attempts), ("FAILED", len(es._RETRY_DELAYS_MINUTES)))


class CentralBreakerTests(SimpleTestCase):
    def setUp(self):
        cb.get("central").reset()
        cb.get("central").failures = 0
        cb._enabled_cache.update(value=True, at=10**12)

    def tearDown(self):
        cb.get("central").reset()
        cb._enabled_cache.update(value=True, at=0.0)

    def test_checkins_fail_fast_but_enrollment_still_tries(self):
        from governance.services import policy_sync
        with mock.patch("requests.post", side_effect=requests.exceptions.ConnectionError("down")) as post:
            for _ in range(3):
                with self.assertRaises(requests.exceptions.ConnectionError):
                    policy_sync._http_post("https://central/x", b"{}", {})
            with self.assertRaises(CircuitOpenError):
                policy_sync._http_post("https://central/x", b"{}", {})
            self.assertEqual(post.call_count, 3)
            with self.assertRaises(requests.exceptions.ConnectionError):
                policy_sync._http_post("https://central/enroll", b"{}", {}, use_breaker=False)
            self.assertEqual(post.call_count, 4)


@override_settings(GOVERNANCE_ENFORCE=True, DEPLOYMENT_ROLE="central")
class BackofficeEmailQueueTests(TestCase):
    def test_services_page_shows_waiting_emails(self):
        from backoffice.tests.test_backoffice import admin_client_with_2fa
        from core.models import EmailOutbox
        admin = User.objects.create_superuser("owner", "o@example.com", "Owner-pass-1")
        EmailOutbox.objects.create(kind="notice", payload={"to": ["x@y.z"]})
        EmailOutbox.objects.create(kind="notice", payload={"to": ["x@y.z"]}, status="FAILED")
        page = admin_client_with_2fa(admin).get("/backoffice/services/")
        self.assertContains(page, "1 email waiting to be sent")
        self.assertContains(page, "1 given up")
