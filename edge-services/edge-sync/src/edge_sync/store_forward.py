"""Durable store-and-forward outbox for field nodes (SQLite, survives reboot / link loss, thread-safe).

Every payload is signed (Ed25519) with a per-node monotonic sequence number. Drain order is
(priority, seq): urgent items (priority 0) jump the queue on a thin tactical link."""
from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Callable, Dict, List

from kavach_shared.crypto import Signer


class Outbox:
    def __init__(self, path: str, node_id: str, signer: Signer):
        self.node_id, self.signer = node_id, signer
        self._lock = threading.RLock()                      # receivers (UDP/RTSP) call enqueue from their own threads
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self._lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS outbox(seq INTEGER PRIMARY KEY, priority INTEGER NOT NULL,"
                            " envelope TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING', attempts INTEGER NOT NULL DEFAULT 0)")
            self.db.commit()

    def enqueue(self, payload: Dict[str, Any], priority: int = 5) -> int:
        with self._lock:
            (m,) = self.db.execute("SELECT COALESCE(MAX(seq),0) FROM outbox").fetchone()
            seq = m + 1
            env = self.signer.envelope(payload, self.node_id, seq)
            self.db.execute("INSERT INTO outbox(seq,priority,envelope) VALUES(?,?,?)", (seq, priority, json.dumps(env)))
            self.db.commit()
            return seq

    def pending(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.db.execute("SELECT envelope FROM outbox WHERE state='PENDING' ORDER BY priority, seq").fetchall()
        return [json.loads(r[0]) for r in rows]

    def drain(self, send: Callable[[Dict[str, Any]], bool], max_items: int = 100) -> int:
        """send(env) -> True on HQ ack. On link failure (False / exception) stop and keep the rest."""
        sent = 0
        for env in self.pending()[:max_items]:
            try:
                ok = send(env)
            except Exception:  # noqa: BLE001  link down
                ok = False
            with self._lock:
                self.db.execute("UPDATE outbox SET attempts=attempts+1 WHERE seq=?", (env["seq"],))
                if ok:
                    self.db.execute("UPDATE outbox SET state='SENT' WHERE seq=?", (env["seq"],))
                self.db.commit()
            if not ok:
                break
            sent += 1
        return sent
