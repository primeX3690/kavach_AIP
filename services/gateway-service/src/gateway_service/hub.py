"""Server-sent-events fan-out with per-subscriber access filtering and slow-client protection."""
from __future__ import annotations

import queue
import threading
from typing import Any, Callable, Dict, Set

from .auth.abac import Subject


class Client:
    def __init__(self, subject: Subject):
        self.subject, self.q = subject, queue.Queue(maxsize=500)


class Hub:
    def __init__(self):
        self.clients: Set[Client] = set()
        self._lock = threading.Lock()

    def add(self, subject: Subject) -> Client:
        c = Client(subject)
        with self._lock:
            self.clients.add(c)
        return c

    def remove(self, c: Client) -> None:
        with self._lock:
            self.clients.discard(c)

    def push(self, kind: str, data: Dict[str, Any], allowed: Callable[[Subject], bool]) -> int:
        with self._lock:
            targets = list(self.clients)
        n = 0
        for c in targets:
            if not allowed(c.subject):
                continue
            try:
                c.q.put_nowait((kind, data))
            except queue.Full:                      # slow consumer: drop oldest, never block the pipeline
                try:
                    c.q.get_nowait(); c.q.put_nowait((kind, data))
                except (queue.Empty, queue.Full):
                    pass
            n += 1
        return n
