"""Uploads land under the uploader's own bond, so the Review list (scoped by that bond) shows them.

Regression: a team leader bound to NMV uploaded photos; the batch and every pair were stamped
with the global default bond (AGM), and the Review list, which only shows the user's bond, stayed empty.
"""
from django.contrib.auth.models import User
from django.test import TestCase

from core.models import EvidenceImage, IngestionBatch, VehicleInstallationPair
from core.services import vault_service
from governance.capabilities import Role
from governance.models import BondMembership


class UploadBondScopingTests(TestCase):
    def setUp(self):
        self.tl = User.objects.create_user("nmv_tl_upload", "nmv_tl_upload@kirex.online", "pw-Strong-123")
        BondMembership.objects.create(user=self.tl, bond_code="NMV", role=Role.TEAM_LEADER,
                                      status=BondMembership.Status.ACTIVE)

    def _batch(self):
        return vault_service.create_ingestion_batch(
            source_type=IngestionBatch.SourceType.API, source_label="Web upload", user=self.tl)

    def _pair(self, batch):
        f = EvidenceImage.objects.create(batch=batch, file_hash="f" * 64, original_source_path="f.jpg",
                                         vault_file="vault/f.jpg", orientation=EvidenceImage.Orientation.FRONT)
        r = EvidenceImage.objects.create(batch=batch, file_hash="r" * 64, original_source_path="r.jpg",
                                         vault_file="vault/r.jpg", orientation=EvidenceImage.Orientation.REAR)
        return VehicleInstallationPair.objects.create(front_image=f, rear_image=r, operator=self.tl)

    def test_batch_takes_the_uploaders_bond(self):
        self.assertEqual(self._batch().facility_code, "NMV")

    def test_new_pair_takes_its_batch_bond(self):
        self.assertEqual(self._pair(self._batch()).facility_code, "NMV")

    def test_explicit_pair_bond_is_kept(self):
        batch = self._batch()
        f = EvidenceImage.objects.create(batch=batch, file_hash="g" * 64, original_source_path="g.jpg",
                                         vault_file="vault/g.jpg", orientation=EvidenceImage.Orientation.FRONT)
        p = VehicleInstallationPair.objects.create(front_image=f, facility_code="EAGLES")
        self.assertEqual(p.facility_code, "EAGLES")

    def test_review_list_shows_the_upload(self):
        pair = self._pair(self._batch())
        self.client.force_login(self.tl)
        data = self.client.get("/api/pairs/?batch=ALL&status=ALL&date=ALL").json()
        self.assertIn(pair.id, [p["id"] for p in data.get("pairs", [])])
