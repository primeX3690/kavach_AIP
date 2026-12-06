"""Ed25519 message signing, AES-256-GCM sealing and key providers.

Every message that crosses a trust boundary (edge -> HQ, sensor -> ingestion) is wrapped in a
signed envelope. Keys come from a KeyProvider (file/env locally, Vault in production)."""
from __future__ import annotations

import base64
import json
import os
import time
from typing import Any, Dict, Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class SignatureError(Exception):
    pass


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _unb64(s: str) -> bytes:
    return base64.b64decode(s.encode())


class Signer:
    def __init__(self, key_id: str, private_key: Optional[Ed25519PrivateKey] = None):
        self.key_id = key_id
        self._sk = private_key or Ed25519PrivateKey.generate()

    @classmethod
    def from_private_bytes(cls, key_id: str, raw: bytes) -> "Signer":
        return cls(key_id, Ed25519PrivateKey.from_private_bytes(raw))

    def private_bytes(self) -> bytes:
        return self._sk.private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
        )

    def public_bytes(self) -> bytes:
        return self._sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    def sign_bytes(self, data: bytes) -> str:
        return _b64(self._sk.sign(data))

    def envelope(self, payload: Dict[str, Any], node_id: str, seq: int, ts: Optional[float] = None) -> Dict[str, Any]:
        env = {"v": 1, "node_id": node_id, "seq": seq, "ts": ts if ts is not None else time.time(),
               "key_id": self.key_id, "payload": payload}
        env["sig"] = self.sign_bytes(canonical(env))
        return env


class TrustStore:
    """Public keys HQ trusts, with revocation (compromised / captured edge device)."""

    def __init__(self):
        self._keys: Dict[str, Ed25519PublicKey] = {}
        self._revoked = set()

    def add(self, key_id: str, public_raw: bytes) -> None:
        self._keys[key_id] = Ed25519PublicKey.from_public_bytes(public_raw)

    def revoke(self, key_id: str) -> None:
        self._revoked.add(key_id)

    def verify(self, env: Dict[str, Any]) -> Dict[str, Any]:
        try:
            key_id, sig = env["key_id"], _unb64(env["sig"])
        except (KeyError, ValueError, TypeError) as exc:
            raise SignatureError("malformed envelope") from exc
        if key_id in self._revoked:
            raise SignatureError(f"key revoked: {key_id}")
        pk = self._keys.get(key_id)
        if pk is None:
            raise SignatureError(f"unknown key: {key_id}")
        body = {k: v for k, v in env.items() if k != "sig"}
        try:
            pk.verify(sig, canonical(body))
        except InvalidSignature as exc:
            raise SignatureError("bad signature") from exc
        return env["payload"]


def seal(key: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    """AES-256-GCM, nonce||ciphertext. Used for object-store / at-rest blobs."""
    if len(key) != 32:
        raise ValueError("key must be 32 bytes")
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def unseal(key: bytes, blob: bytes, aad: bytes = b"") -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad)


class KeyProvider:
    def get_key(self, name: str) -> bytes:
        raise NotImplementedError


class FileKeyProvider(KeyProvider):
    """Dev / air-gapped bootstrap: one 32-byte key file per name. Prefer Vault/HSM in production."""

    def __init__(self, directory: str):
        self.directory = directory
        os.makedirs(directory, exist_ok=True)

    def get_key(self, name: str) -> bytes:
        path = os.path.join(self.directory, f"{name}.key")
        if not os.path.exists(path):
            with open(path, "wb") as fh:
                fh.write(os.urandom(32))
            os.chmod(path, 0o600)
        with open(path, "rb") as fh:
            return fh.read()


class VaultKeyProvider(KeyProvider):
    """HashiCorp Vault (KV v2) adapter. Needs `pip install hvac`; not exercised offline."""

    def __init__(self, url: str, token: str, mount: str = "kavach", cacert: Optional[str] = None):
        import hvac  # type: ignore

        self._c = hvac.Client(url=url, token=token, verify=cacert or True)
        self._mount = mount

    def get_key(self, name: str) -> bytes:
        r = self._c.secrets.kv.v2.read_secret_version(path=name, mount_point=self._mount)
        key = _unb64(r["data"]["data"]["key_b64"])
        if len(key) != 32:
            raise ValueError(f"Vault key {name!r} must decode to exactly 32 bytes (AES-256)")
        return key
