"""Photos reach the screen without tying up the server."""
import os
from unittest import mock

from django.contrib.auth.models import User
from django.test import Client, TestCase

from core.models import EvidenceImage, IngestionBatch
from core.services import vault_service


class PhotoDeliveryTests(TestCase):
    def setUp(self):
        self.client = Client()
        User.objects.create_superuser(username="photo_admin", email="p@example.com", password="pw-123456")
        self.client.login(username="photo_admin", password="pw-123456")
        root = vault_service.get_vault_root().resolve()
        root.mkdir(parents=True, exist_ok=True)
        self.file = root / "photo delivery test.jpg"
        self.file.write_bytes(b"\xff\xd8\xff\xe0 test")
        self.addCleanup(lambda: self.file.exists() and self.file.unlink())

    def test_nginx_sends_the_file_when_switched_on(self):
        with mock.patch.dict(os.environ, {"CLOSE_MEDIA_X_ACCEL": "1"}):
            resp = self.client.get("/media/vault/photo%20delivery%20test.jpg")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["X-Accel-Redirect"], "/_close_vault/photo%20delivery%20test.jpg")
        self.assertEqual(resp.content, b"")
        self.assertIn("ETag", resp)

    def test_django_streams_it_by_default(self):
        with mock.patch.dict(os.environ, {"CLOSE_MEDIA_X_ACCEL": ""}):
            resp = self.client.get("/media/vault/photo%20delivery%20test.jpg")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("X-Accel-Redirect", resp)
        self.assertEqual(b"".join(resp.streaming_content), b"\xff\xd8\xff\xe0 test")

    def test_signed_out_gets_nothing(self):
        resp = Client().get("/media/vault/photo%20delivery%20test.jpg")
        self.assertEqual(resp.status_code, 401)


class ReplaceListPreviewTests(TestCase):
    def test_only_a_few_previews_are_made_inside_the_request(self):
        User.objects.create_superuser(username="prev_admin", email="v@example.com", password="pw-123456")
        c = Client()
        c.login(username="prev_admin", password="pw-123456")
        batch = IngestionBatch.objects.create(batch_id="B-PREV", source_type=IngestionBatch.SourceType.WEB)
        for i in range(10):
            EvidenceImage.objects.create(batch=batch, file_hash=f"prev{i}", original_source_path=f"/x/{i}.jpg",
                                         vault_file=f"vault/prev{i}.jpg", orientation="FRONT")
        from core.views import upload
        with mock.patch.object(vault_service, "ensure_image_thumbnails") as make, \
                mock.patch.object(upload, "_make_previews_later") as later:
            resp = c.get("/api/batches/B-PREV/candidates/")
        self.assertEqual(resp.status_code, 200, resp.content[:200])
        self.assertEqual(make.call_count, 6)
        self.assertEqual(len(later.call_args.args[0]), 4)
        self.assertEqual(len(resp.json()["candidates"]), 10)
