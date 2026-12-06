"""Encrypted, content-addressed blob store for frames / imagery / reports.
Blob = AES-256-GCM(key from KeyProvider), AAD = sha256(plaintext). get() re-verifies integrity."""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Dict, List, Optional

from kavach_shared.crypto import KeyProvider, seal, unseal


class IntegrityError(Exception):
    pass


class LocalObjectStore:
    def __init__(self, directory: str, keys: KeyProvider, key_name: str = "objstore-v1"):
        self.dir, self.keys, self.key_name = directory, keys, key_name
        os.makedirs(directory, exist_ok=True)

    def _path(self, digest: str) -> str:
        return os.path.join(self.dir, digest[:2], digest)

    def put(self, data: bytes, meta: Optional[Dict[str, Any]] = None) -> str:
        digest = hashlib.sha256(data).hexdigest()
        p = self._path(digest)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if not os.path.exists(p):
            with open(p, "wb") as fh:
                fh.write(seal(self.keys.get_key(self.key_name), data, digest.encode()))
            with open(p + ".meta", "w", encoding="utf-8") as fh:
                json.dump(dict(meta or {}, size=len(data), key=self.key_name), fh)
        return "obj://" + digest

    def get(self, ref: str) -> bytes:
        digest = ref.replace("obj://", "")
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise IntegrityError("bad object reference")      # also blocks path traversal
        with open(self._path(digest), "rb") as fh:
            blob = fh.read()
        try:
            data = unseal(self.keys.get_key(self.key_name), blob, digest.encode())
        except Exception as exc:  # noqa: BLE001
            raise IntegrityError("decryption/authentication failed") from exc
        if hashlib.sha256(data).hexdigest() != digest:
            raise IntegrityError("content hash mismatch")
        return data

    def meta(self, ref: str) -> Dict[str, Any]:
        with open(self._path(ref.replace("obj://", "")) + ".meta", encoding="utf-8") as fh:
            return json.load(fh)


class MinioObjectStore:
    """Production adapter (pip install minio). Same put/get contract, seals client-side before upload.
    NOTE: not exercised offline; validate against the MinIO StatefulSet."""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, keys: KeyProvider, bucket: str = "kavach", secure: bool = True,
                 key_name: str = "objstore-v1"):
        from minio import Minio  # type: ignore
        self.c, self.bucket, self.keys, self.key_name = Minio(endpoint, access_key, secret_key, secure=secure), bucket, keys, key_name
        if not self.c.bucket_exists(bucket):
            try:
                self.c.make_bucket(bucket)
            except Exception:
                # Another process may have created it between exists/create.
                if not self.c.bucket_exists(bucket):
                    raise

    def put(self, data: bytes, meta=None) -> str:  # pragma: no cover
        import io
        digest = hashlib.sha256(data).hexdigest()
        blob = seal(self.keys.get_key(self.key_name), data, digest.encode())
        self.c.put_object(self.bucket, digest, io.BytesIO(blob), len(blob))
        return "obj://" + digest

    def get(self, ref: str) -> bytes:  # pragma: no cover
        digest = ref.replace("obj://", "")
        r = self.c.get_object(self.bucket, digest)
        try:
            return unseal(self.keys.get_key(self.key_name), r.read(), digest.encode())
        finally:
            r.close()
