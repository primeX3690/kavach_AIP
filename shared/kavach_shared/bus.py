"""Event bus abstraction. InMemoryBus (tests / single-node) and NatsBus (JetStream, production)."""
from __future__ import annotations

from typing import Any, Callable, List, Tuple

from .schemas import Topics

Handler = Callable[[str, Any], None]


def subject_matches(pattern: str, subject: str) -> bool:
    p, s = pattern.split("."), subject.split(".")
    for i, tok in enumerate(p):
        if tok == ">":
            return len(s) > i
        if i >= len(s):
            return False
        if tok != "*" and tok != s[i]:
            return False
    return len(p) == len(s)


class Bus:
    def publish(self, subject: str, msg: Any) -> None:
        raise NotImplementedError

    def subscribe(self, pattern: str, handler: Handler) -> None:
        raise NotImplementedError


class InMemoryBus(Bus):
    """Synchronous, deterministic. A failing subscriber never breaks the pipeline: the
    message goes to sys.deadletter and the error is recorded."""

    def __init__(self):
        self._subs: List[Tuple[str, Handler]] = []
        self.dead_letters: List[dict] = []
        self.log: List[Tuple[str, Any]] = []

    def subscribe(self, pattern: str, handler: Handler) -> None:
        self._subs.append((pattern, handler))

    def publish(self, subject: str, msg: Any) -> None:
        self.log.append((subject, msg))
        for pattern, handler in list(self._subs):
            if subject_matches(pattern, subject):
                try:
                    handler(subject, msg)
                except Exception as exc:  # noqa: BLE001
                    self.dead_letters.append({"subject": subject, "error": repr(exc), "msg": msg})
                    if subject != Topics.DEAD_LETTER:
                        self.publish(Topics.DEAD_LETTER, {"subject": subject, "error": repr(exc)})


class NatsBus(Bus):
    """Synchronous facade over NATS JetStream.

    The adapter provisions a durable JetStream stream on startup, so publishing
    to a fresh local compose stack does not fail with ``no responders`` /
    ``no stream``. Call close() during orderly shutdown.
    """

    def __init__(self, url: str = "nats://127.0.0.1:4222", stream: str = "KAVACH_EVENTS",
                 subjects=None, **connect_kwargs):
        import asyncio
        import json
        import nats  # type: ignore
        from nats.js.api import StreamConfig, StorageType  # type: ignore

        self._asyncio, self._json = asyncio, json
        self._loop = asyncio.new_event_loop()
        self._stream = stream
        self._nc = self._loop.run_until_complete(nats.connect(url, **connect_kwargs))
        self._js = self._nc.jetstream()
        wanted = list(subjects or ["kavach.>", "sys.>"])
        async def provision():
            cfg = StreamConfig(name=stream, subjects=wanted, storage=StorageType.FILE)
            try:
                await self._js.add_stream(config=cfg)
            except Exception as exc:
                # Update an existing stream when its subject set changes; re-raise
                # unrelated failures (auth, connectivity, invalid configuration).
                if "already in use" not in str(exc).lower() and "already exists" not in str(exc).lower():
                    raise
                await self._js.update_stream(config=cfg)
        self._loop.run_until_complete(provision())

    def publish(self, subject: str, msg: Any) -> None:
        if self._nc.is_closed:
            raise RuntimeError("NATS connection is closed")
        data = self._json.dumps(msg, separators=(",", ":"), allow_nan=False).encode()
        self._loop.run_until_complete(self._js.publish(subject, data))

    def subscribe(self, pattern: str, handler: Handler) -> None:
        async def _cb(m):
            try:
                payload = self._json.loads(m.data.decode("utf-8"))
                handler(m.subject, payload)
                await m.ack()
            except Exception:
                await m.nak()
                raise
        self._loop.run_until_complete(self._js.subscribe(pattern, cb=_cb, manual_ack=True))

    def close(self) -> None:
        if getattr(self, "_nc", None) is not None and not self._nc.is_closed:
            self._loop.run_until_complete(self._nc.drain())
        if getattr(self, "_loop", None) is not None and not self._loop.is_closed():
            self._loop.close()

