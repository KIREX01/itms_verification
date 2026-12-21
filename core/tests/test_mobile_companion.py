"""
Automated unit tests for ITMS Wireless Mobile Companion, network discovery,
heartbeat telemetry, and On-Conveyor / Off-Conveyor photo ingestion.
"""
import io
import json
import pytest
from PIL import Image, ImageDraw

from django.test import Client
from django.urls import reverse

from core.models import EvidenceImage, IngestionBatch, VehicleInstallationPair
from core.services import network_service, vault_service
from core.services.device_session_service import session_manager
from core.services.photo_quality_service import assess_photo_quality


def _create_test_image_bytes(color=(255, 0, 0), text="TEST", size=(150, 200)) -> bytes:
    img = Image.new("RGB", size, color=color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _create_sharp_test_image_bytes(size=(150, 200)) -> bytes:
    """Creates a high-contrast pattern image with sharp edges for focus testing."""
    w, h = size
    img = Image.new("RGB", (w, h), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    for x in range(0, w, 10):
        draw.line([(x, 0), (x, h)], fill=(0, 0, 0), width=2)
    for y in range(0, h, 10):
        draw.line([(0, y), (w, y)], fill=(0, 0, 0), width=2)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


@pytest.mark.django_db
class TestMobileCompanion:

    def setup_method(self):
        self.client = Client()
        session_manager._sessions.clear()
        from django.contrib.auth import get_user_model
        user_model = get_user_model()
        self.user, _ = user_model.objects.get_or_create(username="test_mobile_op")
        self.client.force_login(self.user)

    def test_network_service_discovery(self):
        """Verifies local network interface discovery and mobile URL construction."""
        ips = network_service.get_local_ipv4_addresses()
        assert len(ips) > 0
        assert "ip" in ips[0]
        assert "type" in ips[0]

        # HTTPS mode (Default for secure mobile camera access)
        info_https = network_service.get_mobile_connection_info(port=8080, ssl_port=443, use_https=True)
        assert info_https["success"] is True
        assert info_https["ssl_port"] == 443
        assert "https://" in info_https["primary_url"]
        assert ":443/mobile/" in info_https["primary_url"]
        assert len(info_https["candidate_urls"]) > 0

        # HTTP fallback mode
        info_http = network_service.get_mobile_connection_info(port=8080, use_https=False)
        assert info_http["success"] is True
        assert info_http["port"] == 8080
        assert "http://" in info_http["primary_url"]
        assert ":8080/mobile/" in info_http["primary_url"]

    def test_api_mobile_ping(self):
        """Tests the low-latency heartbeat / ping endpoint."""
        url = reverse("core:api_mobile_ping")
        resp = self.client.get(url)
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("pong") is True
        assert data.get("status") == "online"
        assert "server_time" in data

    def test_api_network_info(self):
        """Tests the network info endpoint for QR rendering."""
        url = reverse("core:api_network_info")
        resp = self.client.get(url)
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("success") is True
        assert "primary_url" in data
        assert "candidate_urls" in data

    def test_api_network_info_falls_back_to_http_when_ssl_port_unreachable(self):
        """Local HTTP requests without an active TLS listener on 443 must not hand out dead :443 QR URLs."""
        from unittest.mock import patch

        url = reverse("core:api_network_info")
        with patch("core.views_mobile._is_local_port_listening", return_value=False):
            resp = self.client.get(url, HTTP_HOST="127.0.0.1:8000")
        assert resp.status_code == 200
        data = resp.json()
        assert data["https_available"] is False
        assert data["use_https"] is False
        assert data["primary_url"].startswith("http://")
        assert ":8000/mobile/" in data["primary_url"]
        assert "pair_token=" in data["primary_url"]

    def test_api_network_info_uses_https_when_ssl_port_listening(self):
        """When local HTTPS listener (run_web on 443) is open, QR defaults to HTTPS on 443."""
        from unittest.mock import patch

        url = reverse("core:api_network_info")
        with patch("core.views_mobile._is_local_port_listening", return_value=True):
            resp = self.client.get(url, HTTP_HOST="127.0.0.1:8000")
        assert resp.status_code == 200
        data = resp.json()
        assert data["https_available"] is True
        assert data["use_https"] is True
        assert data["primary_url"].startswith("https://")
        assert ":443/mobile/" in data["primary_url"]
        assert "pair_token=" in data["primary_url"]

    def test_api_mobile_status(self):
        """Tests the active mobile session status endpoint."""
        url = reverse("core:api_mobile_status")
        resp = self.client.get(url)
        assert resp.status_code == 200
        data = resp.json()
        assert data.get("success") is True
        assert "batch_id" in data
        assert "total_photos" in data

    def test_mobile_companion_view_renders(self):
        """Verifies the mobile companion HTML view loads cleanly."""
        url = reverse("core:mobile_companion")
        resp = self.client.get(url)
        assert resp.status_code == 200
        content = resp.content.decode("utf-8")
        assert "CLOSE phone capture" in content
        assert "btn-mode-conveyor" in content
        assert "btn-mode-uturn" in content
        assert "btn-abort-uturn" in content

    def test_pwa_manifests_and_service_worker_accessible(self):
        """PWA manifests and root service worker must return 200 without auth redirects."""
        anon = Client()
        sw_resp = anon.get("/sw.js")
        assert sw_resp.status_code == 200
        assert "application/javascript" in sw_resp["Content-Type"]
        assert sw_resp["Service-Worker-Allowed"] == "/"

        app_mf = anon.get("/site.webmanifest")
        assert app_mf.status_code == 200
        app_data = json.loads(app_mf.content.decode("utf-8"))
        assert app_data["start_url"].startswith("/")
        assert app_data["display"] == "standalone"

        mob_mf = anon.get("/mobile/site.webmanifest")
        assert mob_mf.status_code == 200
        mob_data = json.loads(mob_mf.content.decode("utf-8"))
        assert mob_data["start_url"].startswith("/mobile/")
        assert mob_data["scope"] == "/"
        assert mob_data["display"] == "standalone"

    def test_on_conveyor_guided_pairing_workflow(self):
        """
        Tests the 1-by-1 On-Conveyor workflow:
        Step 1: Front photo uploaded with bike_client_id.
        Step 2: Rear photo uploaded with same bike_client_id.
        Result: Complete VehicleInstallationPair created with 1 Front + 1 Rear.
        """
        bike_id = "BIKE-TEST-CONVEYOR-001"
        upload_url = reverse("core:api_mobile_upload")

        # Step 1: Upload Front Photo
        front_bytes = _create_test_image_bytes(color=(10, 50, 200))
        front_file = io.BytesIO(front_bytes)
        front_file.name = "front_test_01.jpg"

        resp1 = self.client.post(upload_url, {
            "photo": front_file,
            "mode": "conveyor",
            "orientation": "FRONT",
            "bike_client_id": bike_id,
            "sequence_number": "1",
        })
        assert resp1.status_code == 200
        data1 = resp1.json()
        assert data1["success"] is True
        assert data1["orientation"] == "FRONT"
        assert data1["is_paired"] is False  # Awaiting Rear

        pair1 = VehicleInstallationPair.objects.get(id=data1["pair_id"])
        assert pair1.front_image is not None
        assert pair1.rear_image is None
        assert pair1.is_complete is False
        assert pair1.matched_via == VehicleInstallationPair.MatchedVia.MOBILE_CONVEYOR

        # Step 2: Upload Rear Photo for same bike
        rear_bytes = _create_test_image_bytes(color=(10, 200, 50))
        rear_file = io.BytesIO(rear_bytes)
        rear_file.name = "rear_test_01.jpg"

        resp2 = self.client.post(upload_url, {
            "photo": rear_file,
            "mode": "conveyor",
            "orientation": "REAR",
            "bike_client_id": bike_id,
            "sequence_number": "1",
        })
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["success"] is True
        assert data2["orientation"] == "REAR"
        assert data2["is_paired"] is True  # Pair now complete!

        pair2 = VehicleInstallationPair.objects.get(id=data2["pair_id"])
        assert pair2.front_image is not None
        assert pair2.rear_image is not None
        assert pair2.is_complete is True
        assert pair2.verification_status == VehicleInstallationPair.VerificationStatus.PENDING_REVIEW
        assert "1F + 1R Complete" in pair2.operator_note

    def test_off_conveyor_uturn_upload_workflow(self):
        """Tests uploading photos in U-Turn mode into a unified mobile batch."""
        upload_url = reverse("core:api_mobile_upload")

        # Upload 2 rear photos sequentially
        for i in range(1, 3):
            b = _create_test_image_bytes(color=(100 + i * 20, 20, 20))
            f = io.BytesIO(b)
            f.name = f"uturn_rear_{i}.jpg"
            resp = self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": "REAR",
                "sequence_number": str(i),
            })
            assert resp.status_code == 200
            assert resp.json()["success"] is True

        batch = vault_service.get_or_create_mobile_batch()
        assert batch.images.filter(orientation="REAR").count() >= 2

    def test_off_conveyor_rejects_landscape_photo_and_allows_exif_portrait(self):
        """Ensures off-conveyor uploads block landscape frames while honoring EXIF vertical orientation."""
        upload_url = reverse("core:api_mobile_upload")

        # 1. Explicit landscape photo (width > height, no EXIF rotation) -> rejected with 400
        landscape_file = io.BytesIO(_create_test_image_bytes(color=(12, 34, 56), size=(240, 160)))
        landscape_file.name = "uturn_rear_landscape.jpg"
        resp = self.client.post(upload_url, {
            "photo": landscape_file,
            "mode": "uturn",
            "orientation": "REAR",
            "sequence_number": "1",
            "uturn_session_id": "walk-portrait-check",
        })
        assert resp.status_code == 400
        payload = resp.json()
        assert payload["success"] is False
        assert payload["code"] == "LANDSCAPE_NOT_ALLOWED"

        # 2. Sensor landscape pixels (240x160) with EXIF Orientation=6 (90° CW => 160x240 portrait) -> accepted & transposed
        raw_img = Image.new("RGB", (240, 160), color=(44, 88, 120))
        exif = raw_img.getexif()
        exif[0x0112] = 6
        exif_buf = io.BytesIO()
        raw_img.save(exif_buf, format="JPEG", exif=exif.tobytes())
        exif_buf.seek(0)
        exif_buf.name = "uturn_rear_exif_portrait.jpg"

        resp_exif = self.client.post(upload_url, {
            "photo": exif_buf,
            "mode": "uturn",
            "orientation": "REAR",
            "sequence_number": "1",
            "uturn_session_id": "walk-portrait-check",
        })
        assert resp_exif.status_code == 200
        img_record = EvidenceImage.objects.get(id=resp_exif.json()["image_id"])
        from pathlib import Path
        from django.conf import settings
        vault_path = Path(settings.MEDIA_ROOT) / img_record.vault_file
        with Image.open(vault_path) as stored:
            assert stored.height > stored.width

    def test_uturn_pairing_aligns_turnaround_without_shutter_index_confusion(self):
        """
        Tests the 2-bike U-Turn walk session:
        Bike A: Rear 1 (10:00:00, uturn_rear_1.jpg)
        Bike B: Rear 2 (10:00:15, uturn_rear_2.jpg)
        Turnaround!
        Bike B: Front 1 (10:00:30, uturn_front_1.jpg)
        Bike A: Front 2 (10:00:45, uturn_front_2.jpg)

        Verifies:
        1. Shutter sequence numbers in filenames (1 vs 1, 2 vs 2) do NOT cause incorrect
           pairing of Front 1 with Rear 1 or Front 2 with Rear 2 in Tier 1B.
        2. U-Turn turnaround alignment pairs Bike A = (Rear 1, Front 2) and Bike B = (Rear 2, Front 1).
        3. Complete pairs are formed and verification_status is PENDING_REVIEW.
        """
        upload_url = reverse("core:api_mobile_upload")
        finish_url = reverse("core:api_mobile_uturn_finish")
        session_id = "walk-session-xyz"

        # 1. Upload Rear 1 (Bike A)
        f_r1 = io.BytesIO(_create_test_image_bytes(color=(120, 20, 20)))
        f_r1.name = "uturn_rear_1.jpg"
        resp_r1 = self.client.post(upload_url, {
            "photo": f_r1,
            "mode": "uturn",
            "orientation": "REAR",
            "sequence_number": "1",
            "uturn_session_id": session_id,
            "captured_at": "2026-10-18T10:00:00Z",
        })
        assert resp_r1.status_code == 200

        # 2. Upload Rear 2 (Bike B)
        f_r2 = io.BytesIO(_create_test_image_bytes(color=(140, 20, 20)))
        f_r2.name = "uturn_rear_2.jpg"
        resp_r2 = self.client.post(upload_url, {
            "photo": f_r2,
            "mode": "uturn",
            "orientation": "REAR",
            "sequence_number": "2",
            "uturn_session_id": session_id,
            "captured_at": "2026-10-18T10:00:15Z",
        })
        assert resp_r2.status_code == 200

        # 3. Upload Front 1 (Bike B - first bike on return walk)
        f_f1 = io.BytesIO(_create_test_image_bytes(color=(20, 20, 140)))
        f_f1.name = "uturn_front_1.jpg"
        resp_f1 = self.client.post(upload_url, {
            "photo": f_f1,
            "mode": "uturn",
            "orientation": "FRONT",
            "sequence_number": "1",
            "uturn_session_id": session_id,
            "captured_at": "2026-10-18T10:00:30Z",
        })
        assert resp_f1.status_code == 200

        # 4. Upload Front 2 (Bike A - second bike on return walk)
        f_f2 = io.BytesIO(_create_test_image_bytes(color=(20, 20, 120)))
        f_f2.name = "uturn_front_2.jpg"
        resp_f2 = self.client.post(upload_url, {
            "photo": f_f2,
            "mode": "uturn",
            "orientation": "FRONT",
            "sequence_number": "2",
            "uturn_session_id": session_id,
            "captured_at": "2026-10-18T10:00:45Z",
        })
        assert resp_f2.status_code == 200

        # Call finish walk endpoint
        resp_finish = self.client.post(finish_url, {
            "uturn_session_id": session_id,
        })
        assert resp_finish.status_code == 200

        # Retrieve images from DB
        img_r1 = EvidenceImage.objects.filter(vault_file__contains="uturn_rear_1").first() or EvidenceImage.objects.get(original_source_path__endswith="uturn_rear_1.jpg")
        img_r2 = EvidenceImage.objects.filter(vault_file__contains="uturn_rear_2").first() or EvidenceImage.objects.get(original_source_path__endswith="uturn_rear_2.jpg")
        img_f1 = EvidenceImage.objects.filter(vault_file__contains="uturn_front_1").first() or EvidenceImage.objects.get(original_source_path__endswith="uturn_front_1.jpg")
        img_f2 = EvidenceImage.objects.filter(vault_file__contains="uturn_front_2").first() or EvidenceImage.objects.get(original_source_path__endswith="uturn_front_2.jpg")

        # Verify correct pairing:
        # Bike A: Rear 1 + Front 2
        # Bike B: Rear 2 + Front 1
        pair_a = VehicleInstallationPair.objects.filter(front_image=img_f2, rear_image=img_r1).first()
        assert pair_a is not None, "Bike A (Rear 1 + Front 2) must be paired together!"
        assert pair_a.is_complete is True
        assert "U-Turn Walk" in pair_a.operator_note

        pair_b = VehicleInstallationPair.objects.filter(front_image=img_f1, rear_image=img_r2).first()
        assert pair_b is not None, "Bike B (Rear 2 + Front 1) must be paired together!"
        assert pair_b.is_complete is True
        assert "U-Turn Walk" in pair_b.operator_note

        # Verify INCORRECT pairings (Front 1 with Rear 1, or Front 2 with Rear 2) do NOT exist
        bad_pair_1 = VehicleInstallationPair.objects.filter(front_image=img_f1, rear_image=img_r1).first()
        assert bad_pair_1 is None, "Front 1 must NOT be paired with Rear 1!"

        bad_pair_2 = VehicleInstallationPair.objects.filter(front_image=img_f2, rear_image=img_r2).first()
        assert bad_pair_2 is None, "Front 2 must NOT be paired with Rear 2!"

    def test_offline_retransmission_deduplication(self):
        """
        Verifies that when a mobile client resends an already-synced photo
        due to temporary network drops, the server recognizes the SHA-256
        hash and safely marks it as DUPLICATE_SKIPPED without crashing.
        """
        upload_url = reverse("core:api_mobile_upload")
        img_bytes = _create_test_image_bytes(color=(80, 80, 80))

        # First transmission
        f1 = io.BytesIO(img_bytes)
        f1.name = "test_dup.jpg"
        resp1 = self.client.post(upload_url, {
            "photo": f1,
            "mode": "conveyor",
            "orientation": "FRONT",
            "bike_client_id": "BIKE-DUP-01",
        })
        assert resp1.status_code == 200
        assert resp1.json()["status"] == "INGESTED"

        # Re-transmission of identical image
        f2 = io.BytesIO(img_bytes)
        f2.name = "test_dup.jpg"
        resp2 = self.client.post(upload_url, {
            "photo": f2,
            "mode": "conveyor",
            "orientation": "FRONT",
            "bike_client_id": "BIKE-DUP-01",
        })
        assert resp2.status_code == 200
        assert resp2.json()["status"] == "DUPLICATE_SKIPPED"

    def test_device_session_limit_and_disconnect(self):
        """
        Verifies that maximum active smartphone companion connections are enforced:
        - 2 devices are allowed simultaneously.
        - A 3rd device receives HTTP 429 DEVICE_LIMIT_EXCEEDED.
        - Once a connected device disconnects, a new device can connect.
        """
        # Reset session manager state
        session_manager._sessions.clear()
        ping_url = reverse("core:api_mobile_ping")
        disconnect_url = reverse("core:api_mobile_disconnect")
        status_url = reverse("core:api_mobile_status")

        # 1. Device 1 connects
        resp1 = self.client.get(f"{ping_url}?device_id=dev-01&device_name=Samsung+A54&mode=conveyor")
        assert resp1.status_code == 200
        data1 = resp1.json()
        assert data1["pong"] is True
        assert data1["allowed"] is True
        assert data1["active_count"] == 1

        # 2. Device 2 connects
        resp2 = self.client.get(f"{ping_url}?device_id=dev-02&device_name=iPhone+13&mode=uturn")
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["pong"] is True
        assert data2["allowed"] is True
        assert data2["active_count"] == 2

        # 3. Device 3 attempts connection -> Exceeds max (2) -> HTTP 429
        resp3 = self.client.get(f"{ping_url}?device_id=dev-03&device_name=Redmi+Note&mode=conveyor")
        assert resp3.status_code == 429
        data3 = resp3.json()
        assert data3["pong"] is False
        assert data3["allowed"] is False
        assert data3["error"] == "DEVICE_LIMIT_EXCEEDED"

        # Check status endpoint reflects 2 active devices
        status_resp = self.client.get(status_url)
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert status_data["active_devices_count"] == 2
        assert len(status_data["active_devices"]) == 2

        # 4. Device 1 disconnects
        disc_resp = self.client.post(disconnect_url, {"device_id": "dev-01"})
        assert disc_resp.status_code == 200
        assert disc_resp.json()["success"] is True

        # 5. Device 3 can now connect successfully
        resp3_retry = self.client.get(f"{ping_url}?device_id=dev-03&device_name=Redmi+Note&mode=conveyor")
        assert resp3_retry.status_code == 200
        assert resp3_retry.json()["allowed"] is True
        assert resp3_retry.json()["active_count"] == 2

    def test_photo_quality_assessment_service(self):
        """
        Validates Laplacian blur/sharpness detection and exposure analysis:
        - Sharp grid pattern is identified as Sharp / Acceptable.
        - Flat uniform image triggers blur / defocus warning.
        - Pure black or bright white triggers underexposed/overexposed warnings.
        """
        # Test empty input
        res_empty = assess_photo_quality(b"")
        assert res_empty["is_valid"] is False
        assert res_empty["has_issues"] is True

        # Test flat blurry image (zero edges)
        flat_bytes = _create_test_image_bytes(color=(128, 128, 128))
        res_flat = assess_photo_quality(flat_bytes)
        assert res_flat["is_valid"] is True
        assert res_flat["is_blurry"] is True
        assert res_flat["quality_grade"] == "CRITICAL"
        assert len(res_flat["correction_tips"]) > 0

        # Test underexposed dark image
        dark_bytes = _create_test_image_bytes(color=(10, 10, 10))
        res_dark = assess_photo_quality(dark_bytes)
        assert res_dark["is_underexposed"] is True

        # Test overexposed bright image
        bright_bytes = _create_test_image_bytes(color=(245, 245, 245))
        res_bright = assess_photo_quality(bright_bytes)
        assert res_bright["is_overexposed"] is True

        # Test sharp high-contrast pattern image
        sharp_bytes = _create_sharp_test_image_bytes()
        res_sharp = assess_photo_quality(sharp_bytes)
        assert res_sharp["is_valid"] is True
        assert res_sharp["is_blurry"] is False
        assert res_sharp["sharpness_score"] > 60.0
        assert res_sharp["quality_grade"] in ("ACCEPTABLE", "EXCELLENT")

    def test_mobile_upload_includes_quality_report(self):
        """
        Tests that api_mobile_upload evaluates photo quality and returns
        the structured quality_report to the mobile phone.
        """
        upload_url = reverse("core:api_mobile_upload")
        sharp_bytes = _create_sharp_test_image_bytes()
        f = io.BytesIO(sharp_bytes)
        f.name = "sharp_bike_front.jpg"

        resp = self.client.post(upload_url, {
            "photo": f,
            "mode": "conveyor",
            "orientation": "FRONT",
            "bike_client_id": "BIKE-QUAL-001",
        })
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert "quality_report" in data
        assert data["quality_report"]["is_blurry"] is False
        assert data["quality_report"]["sharpness_score"] > 60.0

    def test_batch_capacity_limit_and_sequential_rollover(self):
        """
        Verifies that mobile photo ingestion is limited to 200 photos per batch
        (100 motorcycles: 100 Front + 100 Rear) and automatically creates a new
        sequential batch (Batch #2, Batch #3) once capacity is reached.
        """
        # Clean today's mobile batches
        from django.utils import timezone
        today = timezone.localdate()
        IngestionBatch.objects.filter(source_type=IngestionBatch.SourceType.MOBILE, created_at__date=today).delete()

        # Batch 1 creation
        batch1 = vault_service.get_or_create_mobile_batch()
        assert batch1.source_type == IngestionBatch.SourceType.MOBILE
        assert "#1" in batch1.source_label
        assert batch1.batch_id.startswith("BATCH-")

        # Simulate batch 1 reaching 200 photos (100 bikes)
        batch1.ingested_count = 200
        batch1.save(update_fields=["ingested_count"])

        # Requesting a mobile batch now should rollover to Batch #2
        batch2 = vault_service.get_or_create_mobile_batch()
        assert batch2.id != batch1.id
        assert batch2.batch_id != batch1.batch_id
        assert "#2" in batch2.source_label
        assert batch2.ingested_count == 0

    def test_pair_affinity_preserves_batch_across_capacity_boundary(self):
        """
        Guarantees that a motorcycle's Front and Rear photos are NEVER split across
        different batches, even if photo 199 is Front and photo 200 is Rear.
        """
        from django.utils import timezone
        today = timezone.localdate()
        IngestionBatch.objects.filter(source_type=IngestionBatch.SourceType.MOBILE, created_at__date=today).delete()

        upload_url = reverse("core:api_mobile_upload")
        bike_id = "BIKE-BOUNDARY-TEST"

        # 1. Ingest Front photo into batch 1
        front_bytes = _create_test_image_bytes(color=(30, 60, 90))
        f1 = io.BytesIO(front_bytes)
        f1.name = "front_boundary.jpg"
        resp1 = self.client.post(upload_url, {
            "photo": f1,
            "mode": "conveyor",
            "orientation": "FRONT",
            "bike_client_id": bike_id,
        })
        assert resp1.status_code == 200
        batch1_id = resp1.json()["batch_id"]

        # Simulate batch 1 hitting 200 photos after Front photo was added
        b1 = IngestionBatch.objects.get(batch_id=batch1_id)
        b1.ingested_count = 200
        b1.save(update_fields=["ingested_count"])

        # 2. Ingest Rear photo for the same motorcycle
        rear_bytes = _create_test_image_bytes(color=(90, 60, 30))
        f2 = io.BytesIO(rear_bytes)
        f2.name = "rear_boundary.jpg"
        resp2 = self.client.post(upload_url, {
            "photo": f2,
            "mode": "conveyor",
            "orientation": "REAR",
            "bike_client_id": bike_id,
        })
        assert resp2.status_code == 200
        data2 = resp2.json()

        # Both photos MUST be in the exact same batch despite the batch reaching 200 photos!
        assert data2["batch_id"] == batch1_id
        assert data2["is_paired"] is True

        pair = VehicleInstallationPair.objects.get(id=data2["pair_id"])
        assert pair.front_image.batch.id == pair.rear_image.batch.id

    def test_api_mobile_new_batch(self):
        """Tests the explicit new-batch creation endpoint."""
        url = reverse("core:api_mobile_new_batch")
        resp = self.client.post(url, {"source_label": "Line B Shift"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["batch_max_photos"] == 200
        assert "Line B Shift" in data["batch_label"]

    def test_api_mobile_status_and_ping_batch_metrics(self):
        """Verifies that api_mobile_status and api_mobile_ping return accurate batch capacity metrics."""
        status_url = reverse("core:api_mobile_status")
        resp = self.client.get(status_url)
        assert resp.status_code == 200
        data = resp.json()
        assert data["success"] is True
        assert data["batch_max_photos"] == 200
        assert data["batch_max_pairs"] == 100
        assert "batch_remaining_photos" in data
        assert "batch_is_full" in data

        ping_url = reverse("core:api_mobile_ping")
        ping_resp = self.client.get(f"{ping_url}?device_id=test-ping-device")
        assert ping_resp.status_code == 200
        ping_data = ping_resp.json()
        assert ping_data["batch_limit"] == 200
        assert "batch_photos" in ping_data

    def test_uturn_walks_maintain_isolated_batches_and_prevent_cross_walk_repairing(self):
        """
        Verifies that successive U-Turn yard walks:
        1. Create distinct IngestionBatch records per walk session (Batch #1, Batch #2).
        2. Run association within each batch's isolated scope.
        3. Never mix or re-pair photos from walk 1 with photos from walk 2.
        """
        upload_url = reverse("core:api_mobile_upload")
        finish_url = reverse("core:api_mobile_uturn_finish")

        # --- WALK 1 (Batch 1: 2 bikes: R1, R2, F2, F1) ---
        session_1 = "UTURN-SESSION-A1"
        for seq, ori, salt in [(1, "REAR", 15), (2, "REAR", 35), (2, "FRONT", 55), (1, "FRONT", 75)]:
            img_bytes = _create_test_image_bytes(color=(salt, salt + 10, salt + 20))
            f = io.BytesIO(img_bytes)
            f.name = f"w1_{ori.lower()}_{seq}.jpg"
            resp = self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": ori,
                "sequence_number": str(seq),
                "uturn_session_id": session_1,
                "uturn_batch_index": "1",
            })
            assert resp.status_code == 200
            assert resp.json()["success"] is True

        # Finish Walk 1
        finish_resp1 = self.client.post(
            finish_url,
            data=json.dumps({"uturn_session_id": session_1, "batch_index": 1}),
            content_type="application/json",
        )
        assert finish_resp1.status_code == 200
        batch1_id = finish_resp1.json()["batch_id"]
        assert batch1_id is not None

        # Verify batch 1 has 4 images
        b1 = IngestionBatch.objects.get(batch_id=batch1_id)
        assert b1.images.count() == 4
        assert "Walk Batch #1" in b1.source_label

        # Verify walk 1 pairs are formed only within batch 1
        w1_pairs = VehicleInstallationPair.objects.filter(
            front_image__batch=b1,
            rear_image__batch=b1,
        )
        assert w1_pairs.count() == 2

        # --- WALK 2 (Batch 2: 2 bikes: R3, R4, F4, F3) ---
        session_2 = "UTURN-SESSION-B2"
        for seq, ori, salt in [(3, "REAR", 105), (4, "REAR", 125), (4, "FRONT", 145), (3, "FRONT", 165)]:
            img_bytes = _create_test_image_bytes(color=(salt, salt + 10, salt + 20))
            f = io.BytesIO(img_bytes)
            f.name = f"w2_{ori.lower()}_{seq}.jpg"
            resp = self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": ori,
                "sequence_number": str(seq),
                "uturn_session_id": session_2,
                "uturn_batch_index": "2",
            })
            assert resp.status_code == 200
            assert resp.json()["success"] is True

        # Finish Walk 2
        finish_resp2 = self.client.post(
            finish_url,
            data=json.dumps({"uturn_session_id": session_2, "batch_index": 2}),
            content_type="application/json",
        )
        assert finish_resp2.status_code == 200
        batch2_id = finish_resp2.json()["batch_id"]
        assert batch2_id is not None
        assert batch2_id != batch1_id

        # Verify batch 2 has 4 images
        b2 = IngestionBatch.objects.get(batch_id=batch2_id)
        assert b2.images.count() == 4
        assert "Walk Batch #2" in b2.source_label

        # Verify walk 2 pairs are strictly within batch 2
        w2_pairs = VehicleInstallationPair.objects.filter(
            front_image__batch=b2,
            rear_image__batch=b2,
        )
        assert w2_pairs.count() == 2

        # CRITICAL TEST: Zero cross-batch pairs exist!
        cross_pairs = VehicleInstallationPair.objects.filter(
            front_image__batch=b1,
            rear_image__batch=b2,
        ) | VehicleInstallationPair.objects.filter(
            front_image__batch=b2,
            rear_image__batch=b1,
        )
        assert cross_pairs.count() == 0, "Walk 1 and Walk 2 photos must NEVER be cross-paired!"

    def test_uturn_session_status_and_abort_workflow(self):
        """
        Tests session status inquiry, abort/discarding of an in-progress walk,
        and verification that no dangling pairs or incomplete records remain.
        """
        upload_url = reverse("core:api_mobile_upload")
        status_url = reverse("core:api_mobile_uturn_status")
        abort_url = reverse("core:api_mobile_uturn_abort")
        session_id = "UTURN-ABORT-TEST-001"

        # Check status before any upload
        resp_init = self.client.get(f"{status_url}?session_id={session_id}")
        assert resp_init.status_code == 200
        assert resp_init.json()["exists"] is False

        # Upload 3 rear photos for this session
        for i in range(1, 4):
            f = io.BytesIO(_create_test_image_bytes(color=(10 * i, 20, 30)))
            f.name = f"test_rear_{i}.jpg"
            resp_up = self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": "REAR",
                "sequence_number": str(i),
                "uturn_session_id": session_id,
                "uturn_batch_index": "5",
            })
            assert resp_up.status_code == 200

        # Now check status: should report 3 rears, 0 fronts, exists=True
        resp_status = self.client.get(f"{status_url}?session_id={session_id}")
        assert resp_status.status_code == 200
        s_data = resp_status.json()
        assert s_data["exists"] is True
        assert s_data["rear_count"] == 3
        assert s_data["front_count"] == 0
        assert s_data["total_photos"] == 3

        # Abort the walk session
        resp_abort = self.client.post(
            abort_url,
            data=json.dumps({"uturn_session_id": session_id}),
            content_type="application/json",
        )
        assert resp_abort.status_code == 200
        assert resp_abort.json()["success"] is True

        # Verify no images or incomplete pairs remain for this session
        batch = IngestionBatch.objects.filter(source_label__contains=session_id).first()
        if batch:
            assert batch.images.count() == 0 or "[ABORTED]" in batch.source_label

    def test_uturn_finish_blocks_single_orientation_without_fronts(self):
        """
        Validates that finish_batch rejects sealing a U-turn walk that only has REARS and 0 FRONTS,
        preventing incomplete pairs from polluting the database.
        """
        upload_url = reverse("core:api_mobile_upload")
        finish_url = reverse("core:api_mobile_uturn_finish")
        session_id = "UTURN-INCOMPLETE-TEST-002"

        # Upload 2 rear photos only
        for i in range(1, 3):
            f = io.BytesIO(_create_test_image_bytes(color=(15 * i, 25, 35)))
            f.name = f"inc_rear_{i}.jpg"
            self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": "REAR",
                "sequence_number": str(i),
                "uturn_session_id": session_id,
                "uturn_batch_index": "3",
            })

        # Finish attempt without allow_incomplete -> Must be rejected with 400
        finish_resp = self.client.post(
            finish_url,
            data=json.dumps({"uturn_session_id": session_id, "batch_index": 3}),
            content_type="application/json",
        )
        assert finish_resp.status_code == 400
        err_data = finish_resp.json()
        assert err_data["success"] is False
        assert err_data["code"] == "MISSING_FRONT_PHOTOS"
        assert err_data["rear_count"] == 2
        assert err_data["front_count"] == 0

        # Verify zero incomplete pairs were created
        inc_pairs = VehicleInstallationPair.objects.filter(
            rear_image__batch__source_label__contains=session_id,
        )
        assert inc_pairs.count() == 0, "No premature pairs should exist for unfinished single-orientation walk!"

        # Now upload the 2 front photos in reverse order
        for i in range(1, 3):
            f = io.BytesIO(_create_test_image_bytes(color=(40 * i, 50, 60)))
            f.name = f"inc_front_{i}.jpg"
            self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": "FRONT",
                "sequence_number": str(i),
                "uturn_session_id": session_id,
                "uturn_batch_index": "3",
            })

        # Finish attempt now succeeds cleanly
        finish_success = self.client.post(
            finish_url,
            data=json.dumps({"uturn_session_id": session_id, "batch_index": 3}),
            content_type="application/json",
        )
        assert finish_success.status_code == 200
        succ_data = finish_success.json()
        assert succ_data["success"] is True
        assert succ_data["pairs_count"] == 2
        assert succ_data["rear_count"] == 2
        assert succ_data["front_count"] == 2

    def test_uturn_replace_photo_in_place(self):
        """Verify that uploading with is_replacement replaces the previous photo in-place without incrementing total photos."""
        session_id = "UTURN-REPLACE-TEST-01"
        upload_url = reverse("core:api_mobile_upload")

        # Snap photo 1 and photo 2
        for i in range(1, 3):
            f = io.BytesIO(_create_test_image_bytes(color=(10 * i, 20, 30)))
            f.name = f"uturn_rear_{i}.jpg"
            resp = self.client.post(upload_url, {
                "photo": f,
                "mode": "uturn",
                "orientation": "REAR",
                "sequence_number": str(i),
                "uturn_session_id": session_id,
                "uturn_batch_index": "1",
            })
            assert resp.status_code == 200

        batch = IngestionBatch.objects.get(source_label__contains=session_id)
        assert batch.images.count() == 2

        # Replace photo 2 in-place
        f_rep = io.BytesIO(_create_test_image_bytes(color=(200, 200, 200)))
        f_rep.name = "uturn_rear_2.jpg"
        rep_resp = self.client.post(upload_url, {
            "photo": f_rep,
            "mode": "uturn",
            "orientation": "REAR",
            "sequence_number": "2",
            "is_replacement": "true",
            "replace_sequence_number": "2",
            "uturn_session_id": session_id,
            "uturn_batch_index": "1",
        })
        assert rep_resp.status_code == 200

        # Verify batch STILL has exactly 2 photos, NOT 3
        assert batch.images.count() == 2
        rears = list(batch.images.filter(orientation="REAR"))
        assert len(rears) == 2

    def test_uturn_undo_snap(self):
        """Verify that api_mobile_uturn_undo_snap deletes the unsubmitted photo from the batch."""
        session_id = "UTURN-UNDO-TEST-02"
        upload_url = reverse("core:api_mobile_upload")
        undo_url = reverse("core:api_mobile_uturn_undo_snap")

        # Snap 1 photo
        f = io.BytesIO(_create_test_image_bytes(color=(50, 60, 70)))
        f.name = "uturn_rear_1.jpg"
        self.client.post(upload_url, {
            "photo": f,
            "mode": "uturn",
            "orientation": "REAR",
            "sequence_number": "1",
            "uturn_session_id": session_id,
            "uturn_batch_index": "1",
        })

        batch = IngestionBatch.objects.get(source_label__contains=session_id)
        assert batch.images.count() == 1

        # Undo snap
        undo_resp = self.client.post(undo_url, {
            "uturn_session_id": session_id,
            "orientation": "REAR",
            "sequence_number": "1",
        })
        assert undo_resp.status_code == 200
        undo_data = undo_resp.json()
        assert undo_data["success"] is True
        assert undo_data["deleted"] is True

        # Verify batch now has 0 photos
        assert batch.images.count() == 0
