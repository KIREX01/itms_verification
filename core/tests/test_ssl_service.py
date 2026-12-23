"""
Unit tests for the self-signed SSL/TLS certificate service and HTTPS mobile pairing.
"""
import ssl
from pathlib import Path
import pytest
from django.test import Client, TestCase
from django.urls import reverse

from core.services import network_service, ssl_service


class TestSslService:

    def test_ensure_ssl_certificates_generates_valid_pem(self, tmp_path):
        """Verifies that dynamically generated certificates and keys contain standard PEM headers."""
        cert_file = tmp_path / "cert.pem"
        key_file = tmp_path / "key.pem"
        out_cert, out_key = ssl_service.ensure_ssl_certificates(
            cert_path=cert_file,
            key_path=key_file,
        )
        cert_text = out_cert.read_text(encoding="utf-8")
        key_text = out_key.read_text(encoding="utf-8")
        assert "BEGIN CERTIFICATE" in cert_text
        assert "END CERTIFICATE" in cert_text
        assert "PRIVATE KEY" in key_text

    def test_ensure_ssl_certificates(self, tmp_path):
        """Tests that ensure_ssl_certificates writes usable cert.pem and key.pem files."""
        cert_file = tmp_path / "cert.pem"
        key_file = tmp_path / "key.pem"

        assert not cert_file.exists()
        assert not key_file.exists()

        out_cert, out_key = ssl_service.ensure_ssl_certificates(
            cert_path=cert_file,
            key_path=key_file,
            san_ips=["192.168.8.182", "192.168.137.1"],
        )

        assert out_cert.exists()
        assert out_key.exists()
        assert out_cert.stat().st_size > 100
        assert out_key.stat().st_size > 100

        # Verify is_ssl_configured returns True
        assert ssl_service.is_ssl_configured(cert_path=out_cert, key_path=out_key) is True

    def test_get_ssl_context(self, tmp_path):
        """Verifies that get_ssl_context returns a valid Python TLS server SSLContext."""
        cert_file = tmp_path / "cert.pem"
        key_file = tmp_path / "key.pem"

        ctx = ssl_service.get_ssl_context(
            cert_path=cert_file,
            key_path=key_file,
            san_ips=["127.0.0.1", "192.168.137.1"],
        )

        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.protocol == ssl.PROTOCOL_TLS_SERVER
        if hasattr(ssl, "TLSVersion"):
            assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2

    def test_network_service_defaults_to_https(self):
        """Ensures network_service.get_mobile_connection_info defaults to HTTPS and port 443."""
        info = network_service.get_mobile_connection_info(port=8000, ssl_port=443)
        assert info["success"] is True
        assert info["use_https"] is True
        assert info["scheme"] == "https"
        assert info["active_port"] == 443
        assert info["primary_url"].startswith("https://")
        assert ":443/mobile/" in info["primary_url"]

    @pytest.mark.django_db
    def test_api_network_info_endpoint_returns_https(self):
        """Tests that /api/network/info/ returns HTTPS pairing URL by default."""
        from django.contrib.auth.models import User
        client = Client()
        # API endpoints require a signed-in Copilot user (ApiAuthMiddleware).
        client.force_login(User.objects.create_user(username="ssl_op", password="pw12345!"))
        url = reverse("core:api_network_info")
        resp = client.get(url)
        assert resp.status_code == 200
        data = resp.json()

        assert data["success"] is True
        assert data["primary_url"].startswith("https://")
        assert "/mobile/" in data["primary_url"]
        assert "https_primary_url" in data
        assert "http_primary_url" in data


class LeakedKeyRotationTests(TestCase):
    """Keys once committed to the public repository are never reused."""

    def test_leaked_key_is_detected_and_regenerated(self):
        import hashlib
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from core.services import ssl_service

        tmp = Path(tempfile.mkdtemp())
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        key_file, cert_file = tmp / "key.pem", tmp / "cert.pem"
        key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                               serialization.NoEncryption()))
        cert_file.write_text("x" * 200)
        pub = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        leaked = frozenset({hashlib.sha256(pub).hexdigest()})
        with patch.object(ssl_service, "LEAKED_PUBLIC_KEY_SHA256", leaked), \
             patch.object(ssl_service, "ROOT_KEY_FILE", tmp / "root.key"), \
             patch.object(ssl_service, "ROOT_CERT_FILE", tmp / "root.crt"):
            self.assertTrue(ssl_service.key_is_leaked(key_file))
            ssl_service.ensure_ssl_certificates(cert_path=cert_file, key_path=key_file)
            self.assertFalse(ssl_service.key_is_leaked(key_file))


class ITMSExpiredCertPinningTests(TestCase):
    def test_expired_cert_rejected_by_default_and_allowed_only_with_exact_sha256_pin(self):
        import datetime
        import http.server
        import ipaddress
        import ssl
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import patch

        import requests
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from core.services.itms_web_client import ITMSWebClient
        from governance.services import service_control

        tmp = Path(tempfile.mkdtemp())
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=10))
            .not_valid_after(now - datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256())
        )
        cert_file = tmp / "expired.pem"
        key_file = tmp / "expired.key"
        cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                               serialization.NoEncryption()))
        real_fp = cert.fingerprint(hashes.SHA256()).hex()
        colon_fp = ":".join(real_fp[i:i + 2].upper() for i in range(0, len(real_fp), 2))
        wrong_fp = ("0" * 63) + "1"

        class _OkHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"OK-PINNED"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), _OkHandler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with patch.dict("os.environ", {"REQUESTS_CA_BUNDLE": str(cert_file)}):
                # 1. Default (empty pin): must reject expired cert
                c1 = ITMSWebClient(base_url=f"https://127.0.0.1:{port}", timeout=5)
                with patch("core.services.config_service.get_itms_ssl_pin_sha256", return_value=""):
                    with self.assertRaises(requests.exceptions.SSLError):
                        c1._request_with_retry("GET", f"https://127.0.0.1:{port}/site/login")

                # 2. Wrong fingerprint: must still reject
                c2 = ITMSWebClient(base_url=f"https://127.0.0.1:{port}", timeout=5)
                with patch("core.services.config_service.get_itms_ssl_pin_sha256", return_value=wrong_fp):
                    with self.assertRaises(requests.exceptions.SSLError):
                        c2._request_with_retry("GET", f"https://127.0.0.1:{port}/site/login")

                # 3. Exact pinned SHA-256 fingerprint: succeeds cleanly
                c3 = ITMSWebClient(base_url=f"https://127.0.0.1:{port}", timeout=5)
                with patch("core.services.config_service.get_itms_ssl_pin_sha256", return_value=real_fp):
                    resp = c3._request_with_retry("GET", f"https://127.0.0.1:{port}/site/login")
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.text, "OK-PINNED")

            # Verify CENTRAL_SETTINGS validation normalizes colons & rejects malformed pins
            self.assertEqual(service_control.parse_setting("network.itms_ssl_pin_sha256", colon_fp), real_fp)
            self.assertEqual(service_control.parse_setting("network.itms_ssl_pin_sha256", ""), "")
            with self.assertRaises(ValueError):
                service_control.parse_setting("network.itms_ssl_pin_sha256", "not-a-sha256")
        finally:
            server.shutdown()
            server.server_close()

    def test_pinned_session_automatically_reverts_when_server_renews_to_valid_ca_cert(self):
        import datetime
        import http.server
        import ipaddress
        import ssl
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import patch

        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from core.services.itms_web_client import ITMSWebClient, _PinnedFingerprintHTTPAdapter, SCHEME_HTTPS

        tmp = Path(tempfile.mkdtemp())
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
        now = datetime.datetime.now(datetime.timezone.utc)
        valid_cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=90))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256())
        )
        cert_file = tmp / "renewed.pem"
        key_file = tmp / "renewed.key"
        cert_file.write_bytes(valid_cert.public_bytes(serialization.Encoding.PEM))
        key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                               serialization.NoEncryption()))
        old_pin = "da0330c279614811755fdc3f8401b8207571a79f4811c3b6dd31e97d528ffcb4"

        class _OkHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"RENEWED-OK"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), _OkHandler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cert_file), keyfile=str(key_file))
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with patch.dict("os.environ", {"REQUESTS_CA_BUNDLE": str(cert_file)}), \
                 patch("core.services.itms_web_client.ITMSWebClient._clear_expired_ssl_pin") as mock_clear:
                client = ITMSWebClient(base_url=f"https://127.0.0.1:{port}", timeout=5)
                sess = client.get_session()
                # Simulate an existing in-memory pooled session pinned to yesterday's expired cert.
                sess.mount(SCHEME_HTTPS, _PinnedFingerprintHTTPAdapter(old_pin, "127.0.0.1"))
                resp = client._request_with_retry("GET", f"https://127.0.0.1:{port}/installation-orders/index")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.text, "RENEWED-OK")
                self.assertNotIsInstance(sess.adapters.get(SCHEME_HTTPS), _PinnedFingerprintHTTPAdapter)
                mock_clear.assert_called_once()
        finally:
            server.shutdown()
            server.server_close()
