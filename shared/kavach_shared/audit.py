"""Tamper-evident, hash-chained audit log (optionally signed per entry)."""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from .crypto import Signer, TrustStore, canonical, _unb64

GENESIS = "0" * 64


def _hash(entry: Dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k not in ("hash", "sig", "key_id")}
    return hashlib.sha256(canonical(body)).hexdigest()


class AuditLog:
    def __init__(self, path: Optional[str] = None, signer: Optional[Signer] = None):
        self.path, self.signer = path, signer
        self.entries: List[Dict[str, Any]] = []
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                self.entries = [json.loads(line) for line in fh if line.strip()]

    @property
    def last_hash(self) -> str:
        return self.entries[-1]["hash"] if self.entries else GENESIS

    def record(self, actor: str, action: str, resource: str = "", outcome: str = "OK",
               details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        e = {"seq": len(self.entries) + 1, "ts": time.time(), "actor": actor, "action": action,
             "resource": resource, "outcome": outcome, "details": details or {}, "prev": self.last_hash}
        e["hash"] = _hash(e)
        if self.signer:
            e["key_id"] = self.signer.key_id
            e["sig"] = self.signer.sign_bytes(e["hash"].encode())
        self.entries.append(e)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(e, sort_keys=True) + "\n")
        return e

    def query(self, **filters) -> List[Dict[str, Any]]:
        return [e for e in self.entries if all(e.get(k) == v for k, v in filters.items())]

    @staticmethod
    def verify(entries: List[Dict[str, Any]], trust: Optional[TrustStore] = None) -> Tuple[bool, Optional[int]]:
        """Return (ok, index_of_first_bad_entry)."""
        prev = GENESIS
        for i, e in enumerate(entries):
            if e.get("prev") != prev or _hash(e) != e.get("hash"):
                return False, i
            if trust is not None and "sig" in e:
                try:
                    trust._keys[e["key_id"]].verify(_unb64(e["sig"]), e["hash"].encode())  # noqa: SLF001
                except Exception:  # noqa: BLE001
                    return False, i
            prev = e["hash"]
        return True, None
