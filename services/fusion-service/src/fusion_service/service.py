from __future__ import annotations

import time
from typing import Any, Callable, Optional

from kavach_shared.audit import AuditLog
from kavach_shared.bus import Bus
from kavach_shared.crypto import SignatureError, TrustStore
from kavach_shared.schemas import Detection, Topics

from .tracker import TrackManager
from .trajectory_estimator import TrajectoryEstimator


class FusionService:
    """Subscribes to sensor.detection.>, fuses into tracks, publishes fusion.track.updated.
    If a TrustStore is given, every detection must be a valid signed envelope."""

    def __init__(self, bus: Bus, tracker: Optional[TrackManager] = None, trust: Optional[TrustStore] = None,
                 audit: Optional[AuditLog] = None, clock: Callable[[], float] = time.time,
                 trajectory: Optional[TrajectoryEstimator] = None):
        self.bus, self.tracker, self.trust, self.audit, self.clock = bus, tracker or TrackManager(), trust, audit, clock
        self.trajectory = trajectory or TrajectoryEstimator()
        self.rejected = 0

    def start(self) -> None:
        self.bus.subscribe(Topics.DETECTION + ".>", self.on_detection)

    def on_detection(self, subject: str, msg: Any) -> None:
        payload = msg
        if self.trust is not None:
            try:
                payload = self.trust.verify(msg)
            except SignatureError as exc:
                self.rejected += 1
                if self.audit:
                    self.audit.record("fusion-service", "REJECT_DETECTION", subject, "DENIED", {"reason": str(exc)})
                return
        det = Detection.from_dict(payload)
        track = self.tracker.ingest(det)
        out = track.to_dict()
        out["fusion_ms"] = (self.clock() - det.ingest_ts) * 1000.0
        out["raw"] = {"lat": det.lat, "lon": det.lon, "ts": det.ts, "sensor_id": det.sensor_id, "domain": det.domain, "sigma": det.pos_sigma_m}
        out["innovation_m"] = self.tracker.last_innovation_m
        out["outlier"] = self.tracker.last_outlier
        if not self.tracker.last_outlier and track.domain in ("AIR", "SEA", "LAND", "HIGH_ALTITUDE_TELEMETRY"):
            out["predicted_waypoints"] = self.trajectory.observe(track)
        else:
            out["predicted_waypoints"] = []
        self.bus.publish(Topics.TRACK_UPDATED, out)

    def sweep(self) -> None:
        for t in self.tracker.sweep(self.clock()):
            self.trajectory.drop(t.track_id)
            self.bus.publish(Topics.TRACK_LOST, t.to_dict())
