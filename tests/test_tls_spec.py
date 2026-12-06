"""TLS configuration contract checks (certificate fixture is generated locally)."""
import datetime
import os
import tempfile
import unittest

from tests import _bootstrap  # noqa: F401
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from gateway_service.server import make_ssl_context


class TestTLSSpec(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(minutes=1))
                .not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                .sign(key, hashes.SHA256()))
        self.cert = os.path.join(self.tmp.name, "cert.pem")
        self.key = os.path.join(self.tmp.name, "key.pem")
        with open(self.cert, "wb") as fh:
            fh.write(cert.public_bytes(serialization.Encoding.PEM))
        with open(self.key, "wb") as fh:
            fh.write(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))

    def tearDown(self):
        self.tmp.cleanup()

    def test_tls12_minimum(self):
        ctx = make_ssl_context(self.cert, self.key)
        self.assertEqual(ctx.minimum_version, __import__("ssl").TLSVersion.TLSv1_2)
        self.assertEqual(ctx.verify_mode, __import__("ssl").CERT_NONE)

    def test_mutual_tls_requires_client_certificate(self):
        ctx = make_ssl_context(self.cert, self.key, ca=self.cert, require_client_cert=True)
        self.assertEqual(ctx.verify_mode, __import__("ssl").CERT_REQUIRED)


if __name__ == "__main__":
    unittest.main()
