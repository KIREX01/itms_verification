"""Installs parked while offline (OFFLINE_OUTBOX) get sent once ITMS is back, exactly once.

Regression: only the terminal app resent the outbox; the web server never did, and the app's
"Submit approved" skipped parked pairs, so they waited forever.
"""
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase

from core.models import EvidenceImage, IngestionBatch, InstallationOrder, VehicleInstallationPair
from core.services import submission_worker
from core.services.outbox_daemon import OfflineOutboxDaemon
from core.services.submission_worker import SubmissionOutcome

OUTBOX = VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX
APPROVED = VehicleInstallationPair.VerificationStatus.APPROVED


class OfflineOutboxSenderTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("outbox_tl", "outbox_tl@kirex.online", "pw-Strong-123")
        batch = IngestionBatch.objects.create(batch_id="BATCH-OUTBOX-1", facility_code="AGM", operator=self.user)
        f = EvidenceImage.objects.create(batch=batch, file_hash="a" * 64, original_source_path="f.jpg",
                                         vault_file="vault/f.jpg", orientation=EvidenceImage.Orientation.FRONT)
        r = EvidenceImage.objects.create(batch=batch, file_hash="b" * 64, original_source_path="r.jpg",
                                         vault_file="vault/r.jpg", orientation=EvidenceImage.Orientation.REAR)
        order = InstallationOrder.objects.create(order_number="PO-UMA100AA-081226", registration_number="UMA100AA",
                                                 status=InstallationOrder.Status.PENDING, facility_code="AGM")
        self.pair = VehicleInstallationPair.objects.create(
            front_image=f, rear_image=r, order=order, operator=self.user, is_complete=True,
            registration_number_detected="UMA100AA", verification_status=OUTBOX)

    # --- claiming -----------------------------------------------------------------------------
    def test_a_parked_pair_can_be_claimed_only_once(self):
        self.assertTrue(submission_worker.claim_outbox_pair(self.pair.id))
        self.assertFalse(submission_worker.claim_outbox_pair(self.pair.id))
        self.pair.refresh_from_db()
        self.assertEqual(self.pair.verification_status, APPROVED)

    # --- background sender --------------------------------------------------------------------
    def _ok(self, pair, **kw):
        VehicleInstallationPair.objects.filter(pk=pair.pk).update(
            verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED)
        return SubmissionOutcome(pair_id=pair.id, success=True, backend="web", dry_run=True)

    @patch("core.services.submission_worker.submit_pair")
    @patch("core.services.itms_web_client.get_web_client")
    def test_sender_sends_parked_installs_when_itms_is_reachable(self, get_client, submit):
        get_client.return_value = MagicMock(test_connection=MagicMock(return_value={"success": True}))
        submit.side_effect = self._ok
        result = OfflineOutboxDaemon().tick()
        self.assertEqual(result, "sent 1 of 1")
        submit.assert_called_once()
        self.pair.refresh_from_db()
        self.assertEqual(self.pair.verification_status, VehicleInstallationPair.VerificationStatus.SUBMITTED)

    @patch("core.services.submission_worker.submit_pair")
    @patch("core.services.itms_web_client.get_web_client")
    def test_sender_waits_while_itms_is_unreachable(self, get_client, submit):
        get_client.return_value = MagicMock(test_connection=MagicMock(return_value={"success": False}))
        self.assertEqual(OfflineOutboxDaemon().tick(), "itms unreachable")
        submit.assert_not_called()
        self.pair.refresh_from_db()
        self.assertEqual(self.pair.verification_status, OUTBOX)

    @patch("core.services.submission_worker.submit_pair")
    def test_sender_skips_a_pair_someone_else_claimed(self, submit):
        submission_worker.claim_outbox_pair(self.pair.id)  # e.g. "Submit approved" got it first
        VehicleInstallationPair.objects.filter(pk=self.pair.pk).update(verification_status=OUTBOX)
        with patch.object(submission_worker, "claim_outbox_pair", return_value=False):
            outcomes = submission_worker.drain_offline_outbox(backend="web", dry_run=True)
        self.assertEqual(outcomes, [])
        submit.assert_not_called()

    # --- the app's "Submit approved" list -----------------------------------------------------
    def test_submit_list_includes_parked_installs(self):
        self.client.force_login(self.user)
        other = VehicleInstallationPair.objects.create(
            registration_number_detected="UMA200BB", operator=self.user,
            verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT)
        data = self.client.get("/api/pairs/?batch=ALL&status=SENDABLE&date=ALL").json()
        ids = [p["id"] for p in data.get("pairs", [])]
        self.assertIn(self.pair.id, ids)
        self.assertNotIn(other.id, ids)

    def test_single_submit_refuses_a_pair_already_being_sent(self):
        self.client.force_login(self.user)
        with patch.object(submission_worker, "claim_outbox_pair", return_value=False):
            resp = self.client.post(f"/api/pairs/{self.pair.id}/action/", {"action": "submit"})
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json().get("code"), "ALREADY_SENDING")

    def test_outbox_daemon_recovers_from_closed_db_connection(self):
        from django.db import InterfaceError

        daemon = OfflineOutboxDaemon()
        with patch.object(daemon, "_tick", side_effect=[InterfaceError("connection already closed"), "empty"]) as mock_tick, \
             patch("django.db.connection.close") as mock_close:
            res = daemon.tick()
        self.assertEqual(res, "empty")
        self.assertGreaterEqual(mock_close.call_count, 1)
        self.assertEqual(mock_tick.call_count, 2)

    def test_fetch_installation_orders_surfaces_ssl_error_cleanly(self):
        import requests
        from core.services.itms_web_client import ITMSWebClient

        client = ITMSWebClient()
        mock_sess = MagicMock(is_cookie_valid=MagicMock(return_value=True))
        with patch.object(client.session_store, "_session", mock_sess, create=True), \
             patch.object(type(client.session_store), "session", new=mock_sess), \
             patch.object(
                 client,
                 "_request_with_retry",
                 side_effect=requests.exceptions.SSLError("certificate has expired"),
             ):
            res = client.fetch_installation_orders(page=1)
        self.assertFalse(res["success"])
        self.assertIn("SSL certificate verification failed", res["error"])
        self.assertNotIn("WinError 10054", res["error"])
