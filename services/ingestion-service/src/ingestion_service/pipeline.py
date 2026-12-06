from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional, Set, Tuple

from kavach_shared.audit import AuditLog
from kavach_shared.bus import Bus
from kavach_shared.crypto import Signer
from kavach_shared.schemas import Detection, Topics

from .normalizer import ValidationError


class IngestionPipeline:
    """validate -> de-duplicate -> reject stale/future -> (optionally sign) -> publish sensor.detection.<domain>"""

    def __init__(self, bus: Bus, signer: Optional[Signer] = None, audit: Optional[AuditLog] = None,
                 clock: Callable[[], float] = time.time, max_age_s: float = 120.0, max_future_s: float = 5.0):
        self.bus, self.signer, self.audit, self.clock = bus, signer, audit, clock
        self.max_age_s, self.max_future_s = max_age_s, max_future_s
        self._seen: Set[Tuple] = set()
        self._seq = 0
        self.stats = {"ok": 0, "invalid": 0, "duplicate": 0, "stale": 0}

    def submit(self, normalizer: Callable[..., Detection], record: Dict[str, Any], **kw) -> bool:
        try:
            det = normalizer(record, **kw)
        except ValidationError as exc:
            self.stats["invalid"] += 1
            if self.audit:
                self.audit.record("ingestion", "REJECT_INVALID", "", "DENIED", {"reason": str(exc)})
            return False
        now = self.clock()
        if det.ts < now - self.max_age_s or det.ts > now + self.max_future_s:
            self.stats["stale"] += 1
            return False
        key = (det.sensor_id, tuple(sorted(det.identifiers.items())), round(det.ts, 1), round(det.lat, 5), round(det.lon, 5))
        if key in self._seen:
            self.stats["duplicate"] += 1
            return False
        self._seen.add(key)
        det.ingest_ts = now
        payload: Dict[str, Any] = det.to_dict()
        if self.signer:
            self._seq += 1
            payload = self.signer.envelope(payload, "ingestion", self._seq, ts=now)
        self.bus.publish(f"{Topics.DETECTION}.{det.domain}", payload)
        self.stats["ok"] += 1
        return True
