#!/usr/bin/env python3
"""Air-gapped offline PKI & key generator for KAVACH AIP.

Generates (zero internet dependency):
  - Self-signed Root CA (ca.crt / ca.key)
  - mTLS service certificates signed by Root CA (gateway, fusion, ontology, ingestion, edge)
  - JWT signing secret (jwt.secret)
  - Base32 TOTP seed (totp.seed)
  - Manifest JSON documenting fingerprints and validity

Usage:
  python scripts/gen_airgapped_certs.py --out .airgapped-pki --days 365
"""
from __future__ import annotations

import argparse
import base64
import datetime
import ipaddress
import json
import os
import secrets
from typing import Dict, List

DEFAULT_SERVICES = ["gateway-service", "fusion-service", "ontology-engine", "ingestion-service", "edge-node-1"]


def _generate_with_cryptography(out_dir: str, services: List[str], days: int) -> Dict[str, object]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_subject = x509.Name([
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "KAVACH-AIP Air-Gapped CA"),
        x509.NameAttribute(NameOID.COMMON_NAME, "kavach-root-ca.local"),
    ])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                          data_encipherment=False, key_agreement=False, key_cert_sign=True,
                          crl_sign=True, encipher_only=False, decipher_only=False),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_key_path = os.path.join(out_dir, "ca.key")
    ca_crt_path = os.path.join(out_dir, "ca.crt")
    with open(ca_key_path, "wb") as f:
        f.write(ca_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with open(ca_crt_path, "wb") as f:
        f.write(ca_cert.public_bytes(serialization.Encoding.PEM))

    issued: Dict[str, Dict[str, str]] = {}
    for svc in services:
        s_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "KAVACH-AIP"),
            x509.NameAttribute(NameOID.COMMON_NAME, svc),
        ])
        san = x509.SubjectAlternativeName([
            x509.DNSName(svc),
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
        ])
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_subject)
            .public_key(s_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(san, critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(ca_key, hashes.SHA256())
        )
        kp = os.path.join(out_dir, f"{svc}.key")
        cp = os.path.join(out_dir, f"{svc}.crt")
        with open(kp, "wb") as f:
            f.write(s_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        with open(cp, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))
        issued[svc] = {
            "cert": os.path.basename(cp),
            "key": os.path.basename(kp),
            "sha256": cert.fingerprint(hashes.SHA256()).hex(),
        }

    return {
        "mode": "x509-cryptography",
        "ca_cert": "ca.crt",
        "ca_sha256": ca_cert.fingerprint(hashes.SHA256()).hex(),
        "valid_days": days,
        "services": issued,
    }


def generate_airgapped_pki(out_dir: str, services: List[str] | None = None, days: int = 365) -> Dict[str, object]:
    os.makedirs(out_dir, exist_ok=True)
    svcs = list(services or DEFAULT_SERVICES)
    manifest = _generate_with_cryptography(out_dir, svcs, days)

    jwt_secret = secrets.token_urlsafe(48)
    totp_seed = base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")
    with open(os.path.join(out_dir, "jwt.secret"), "w", encoding="ascii") as f:
        f.write(jwt_secret + "\n")
    with open(os.path.join(out_dir, "totp.seed"), "w", encoding="ascii") as f:
        f.write(totp_seed + "\n")

    manifest["jwt_secret_file"] = "jwt.secret"
    manifest["totp_seed_file"] = "totp.seed"
    manifest["generated_at_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate offline Root CA, mTLS certs, JWT & TOTP keys.")
    ap.add_argument("--out", default=".airgapped-pki")
    ap.add_argument("--days", type=int, default=365)
    ap.add_argument("--services", nargs="*", default=DEFAULT_SERVICES)
    args = ap.parse_args()
    manifest = generate_airgapped_pki(args.out, args.services, args.days)
    print(f"Generated offline PKI in {args.out}: CA={manifest['ca_cert']} ({len(manifest['services'])} service certs, JWT, TOTP).")


if __name__ == "__main__":
    main()
