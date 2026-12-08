"""The web upload answers as soon as the photos are saved; reading and matching run in the pipeline.

Regression: /api/upload/ read the plate on every photo and ran matching before answering, so a phone
sat on "100% sent" for minutes, the operator tapped Upload again, and a second batch raced the first.
The web app sends defer_processing=1 and then starts the pipeline for the batch. Other clients keep
the old behaviour.
"""
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image


class UploadDeferProcessingTests(TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.media_root = Path(self.temp_dir) / "media"
        (self.media_root / "vault").mkdir(parents=True, exist_ok=True)
        self.user = User.objects.create_user(username="defer_tl", password="password123")
        self.client.login(username="defer_tl", password="password123")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _photo(self, name, color):
        p = Path(self.temp_dir) / name
        Image.new("RGB", (64, 48), color=color).save(p, format="JPEG")
        return SimpleUploadedFile(name, p.read_bytes(), content_type="image/jpeg")

    def _post(self, **extra):
        data = {"front_photos": [self._photo("f.jpg", "red")], "rear_photos": [self._photo("r.jpg", "blue")]}
        data.update(extra)
        with override_settings(MEDIA_ROOT=self.media_root, VAULT_ROOT=self.media_root / "vault"):
            return self.client.post("/api/upload/", data)

    @patch("core.matcher.association.run_association")
    @patch("core.services.vault_service.process_single_image_vision")
    def test_deferred_upload_skips_reading_and_matching(self, vision, assoc):
        resp = self._post(defer_processing="1")
        self.assertEqual(resp.status_code, 201, resp.content)
        body = resp.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["ingested_count"], 2)
        self.assertTrue(body.get("processing_deferred"))
        vision.assert_not_called()
        assoc.assert_not_called()

    @patch("core.matcher.association.run_association")
    @patch("core.services.vault_service.process_single_image_vision")
    def test_upload_without_flag_still_reads_plates(self, vision, assoc):
        resp = self._post()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(vision.call_count, 2)
        assoc.assert_called_once()
