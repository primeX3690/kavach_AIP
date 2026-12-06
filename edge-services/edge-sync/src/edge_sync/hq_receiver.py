"""HQ side: verify, de-duplicate, detect gaps/tampering, and merge edge state with conflict resolution."""
from __future__ import annotations

import hashlib
import sqlite3
import threading
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from kavach_shared.audit import AuditLog
from kavach_shared.crypto import SignatureError, TrustStore, canonical


class ConflictResolver:
    """Per-field last-writer-wins register ordered by HLC; set-valued fields merge by union.
    A conflict is flagged (not silently dropped) when two DIFFERENT nodes write different values
    within `window_ms`; then the higher-confidence write wins, HLC breaks ties."""

    def __init__(self, window_ms: int = 5000, set_fields: Tuple[str, ...] = ("sensors", "domains")):
        self.window_ms, self.set_fields = window_ms, set_fields
        self.state: Dict[str, Dict[str, Any]] = {}          # entity_id -> {"fields":{}, "sets":{}}
        self.conflicts: List[Dict[str, Any]] = []

    def merge(self, update: Dict[str, Any]) -> None:
        eid, hlc, conf = update["entity_id"], tuple(update["hlc"]), float(update.get("confidence", 0.5))
        st = self.state.setdefault(eid, {"fields": {}, "sets": {}})
        for name, val in update["attrs"].items():
            if name in self.set_fields:
                st["sets"].setdefault(name, set()).update(val)
                continue
            cur = st["fields"].get(name)
            new = {"value": val, "hlc": hlc, "confidence": conf, "node": hlc[2]}
            if cur is None:
                st["fields"][name] = new
                continue
            if cur["value"] == val:
                if hlc > cur["hlc"]:
                    cur["hlc"] = hlc
                continue
            concurrent = cur["node"] != hlc[2] and abs(cur["hlc"][0] - hlc[0]) <= self.window_ms
            if concurrent:
                winner = new if (conf, hlc) > (cur["confidence"], cur["hlc"]) else cur
                self.conflicts.append({"entity_id": eid, "field": name, "a": dict(cur), "b": new,
                                       "resolved_to": winner["value"], "rule": "confidence_then_hlc"})
            else:
                winner = new if hlc > cur["hlc"] else cur           # plain LWW
            st["fields"][name] = winner

    def view(self, entity_id: str) -> Dict[str, Any]:
        st = self.state.get(entity_id, {"fields": {}, "sets": {}})
        out = {k: v["value"] for k, v in st["fields"].items()}
        out.update({k: sorted(v) for k, v in st["sets"].items()})
        return out


class MemorySeen:
    def __init__(self):
        self._d: Dict[Tuple[str, int], str] = {}

    def get(self, node: str, seq: int) -> Optional[str]:
        return self._d.get((node, seq))

    def put(self, node: str, seq: int, digest: str) -> None:
        self._d[(node, seq)] = digest

    def seqs(self, node: str) -> Set[int]:
        return {s for (n, s) in self._d if n == node}


class SqliteSeen:
    """Durable dedupe/gap state: survives HQ restarts so a redelivered batch is never double-applied."""

    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS seen(node TEXT, seq INTEGER, digest TEXT, PRIMARY KEY(node, seq))")
            self.db.commit()

    def get(self, node: str, seq: int) -> Optional[str]:
        with self._lock:
            r = self.db.execute("SELECT digest FROM seen WHERE node=? AND seq=?", (node, seq)).fetchone()
        return r[0] if r else None

    def put(self, node: str, seq: int, digest: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO seen VALUES(?,?,?)", (node, seq, digest))
            self.db.commit()

    def seqs(self, node: str) -> Set[int]:
        with self._lock:
            return {r[0] for r in self.db.execute("SELECT seq FROM seen WHERE node=?", (node,))}


Handler = Callable[[Dict[str, Any], Dict[str, Any]], None]


class HQReceiver:
    """Verify -> dedupe -> run kind handler -> record. The (node,seq) is recorded only AFTER the handler succeeds,
    so a handler failure returns ERROR_RETRY and the edge keeps the item queued (no silent data loss)."""

    def __init__(self, trust: TrustStore, resolver: Optional[ConflictResolver] = None, audit: Optional[AuditLog] = None,
                 seen=None, handlers: Optional[Dict[str, Handler]] = None):
        self.trust, self.resolver, self.audit = trust, resolver or ConflictResolver(), audit
        self.seen = seen or MemorySeen()
        self.handlers: Dict[str, Handler] = {"entity_update": lambda payload, env: self.resolver.merge(payload)}
        self.handlers.update(handlers or {})

    def receive(self, env: Dict[str, Any]) -> str:
        """ACCEPTED | DUPLICATE | REJECTED_SIGNATURE | REJECTED_TAMPER | ERROR_RETRY."""
        try:
            payload = self.trust.verify(env)
        except SignatureError as exc:
            self._audit("REJECT_SIGNATURE", env.get("node_id", "?") if isinstance(env, dict) else "?", {"reason": str(exc)}, "DENIED")
            return "REJECTED_SIGNATURE"
        node, seq = env["node_id"], env["seq"]
        digest = hashlib.sha256(canonical(payload)).hexdigest()
        prev = self.seen.get(node, seq)
        if prev is not None:
            if prev != digest:      # same (node,seq), different content => replay/forgery attempt
                self._audit("REJECT_TAMPER", node, {"seq": seq}, "DENIED")
                return "REJECTED_TAMPER"
            return "DUPLICATE"      # idempotent redelivery after a lost ack
        handler = self.handlers.get(payload.get("kind", ""))
        try:
            if handler:
                handler(payload, env)
        except Exception as exc:  # noqa: BLE001
            self._audit("HANDLER_ERROR", node, {"seq": seq, "error": repr(exc)}, "ERROR")
            return "ERROR_RETRY"
        self.seen.put(node, seq, digest)
        self._audit("ACCEPT", node, {"seq": seq, "kind": payload.get("kind")})
        return "ACCEPTED"

    def gaps(self, node_id: str) -> List[int]:
        s = self.seen.seqs(node_id)
        return [i for i in range(1, max(s) + 1) if i not in s] if s else []

    def _audit(self, action, node, details, outcome="OK"):
        if self.audit:
            self.audit.record("hq-receiver", action, node, outcome, details)
