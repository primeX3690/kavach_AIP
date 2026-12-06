"""Multi-sensor track correlation and fusion.

Pipeline per detection: identifier match -> kinematic gating -> nearest-neighbour association
-> alpha-beta state update -> noisy-OR confidence fusion -> status lifecycle.
Upgrade path for dense scenes: JPDA / MHT (see docs/architecture_v2.md)."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from kavach_shared.geo import from_local_m, haversine_m, to_local_m
from kavach_shared.schemas import Detection, Track

CUEING_DOMAINS = {"SPACE", "SIGINT"}            # observe objects belonging to other domains
IDENT_KEYS = ("mmsi", "icao", "callsign", "imo", "track_ref")


@dataclass
class TrackerConfig:
    gate_base_m: float = 150.0
    max_speed_mps: Dict[str, float] = field(default_factory=lambda: {"AIR": 350.0, "SEA": 30.0, "LAND": 40.0})
    default_max_speed_mps: float = 60.0
    confirm_hits: int = 2
    lost_after_s: float = 30.0
    drop_after_s: float = 300.0
    alpha: float = 0.6
    beta: float = 0.2
    sigma_gate_k: float = 3.0
    detection_weight: float = 0.8              # discount on a single detection's confidence
    ref_sigma_m: float = 50.0                  # measurements coarser than this are down-weighted (gain scales with (ref/sigma)^2)
    coarse_sigma_m: float = 300.0              # coarse cueing detections (DF/SIGINT/space) need an UNAMBIGUOUS candidate track


class TrackManager:
    def __init__(self, cfg: Optional[TrackerConfig] = None):
        self.cfg = cfg or TrackerConfig()
        self.tracks: Dict[str, Track] = {}
        self._ident_index: Dict[Tuple[str, str], str] = {}
        self.last_innovation_m: float = 0.0     # |measurement - prediction| of the latest ingest
        self.last_outlier: bool = False         # latest measurement rejected as kinematically implausible

    # ---- association -------------------------------------------------
    @staticmethod
    def _class_compatible(a: str, b: str) -> bool:
        return a == b or "UNKNOWN" in (a, b)

    @staticmethod
    def _domain_compatible(track: Track, det: Detection) -> bool:
        return (det.domain in track.domains or track.domain == det.domain
                or det.domain in CUEING_DOMAINS or track.domain in CUEING_DOMAINS)

    @staticmethod
    def _predict(t: Track, ts: float) -> Tuple[float, float]:
        dt = max(0.0, ts - t.last_ts)
        return from_local_m(t.lat, t.lon, t.vel_n_mps * dt, t.vel_e_mps * dt)

    def _by_identifier(self, det: Detection) -> Optional[Track]:
        for k in IDENT_KEYS:
            v = det.identifiers.get(k)
            if v:
                tid = self._ident_index.get((k, str(v)))
                if tid and tid in self.tracks:
                    return self.tracks[tid]
        return None

    def _by_gating(self, det: Detection) -> Optional[Track]:
        cands = []
        for t in self.tracks.values():
            if not self._domain_compatible(t, det) or not self._class_compatible(t.cls, det.cls):
                continue
            plat, plon = self._predict(t, det.ts)
            d = haversine_m(plat, plon, det.lat, det.lon)
            vmax = self.cfg.max_speed_mps.get(t.domain, self.cfg.default_max_speed_mps)
            dt = abs(det.ts - t.last_ts)
            gate = (self.cfg.gate_base_m + self.cfg.sigma_gate_k * (det.pos_sigma_m + t.pos_sigma_m)
                    + 0.1 * vmax * min(dt, 10.0))
            if d <= gate:
                cands.append((d, t))
        if not cands:
            return None
        if det.domain in CUEING_DOMAINS and det.pos_sigma_m > self.cfg.coarse_sigma_m and len(cands) > 1:
            return None            # ambiguous coarse fix: do not guess which vessel it belongs to
        return min(cands, key=lambda c: c[0])[1]

    # ---- update ------------------------------------------------------
    def ingest(self, det: Detection) -> Track:
        t = self._by_identifier(det) or self._by_gating(det)
        self.last_innovation_m = 0.0
        self.last_outlier = False
        if t is None:
            t = Track(track_id="T-" + uuid.uuid4().hex[:10], domain=det.domain, lat=det.lat, lon=det.lon,
                      vel_n_mps=det.vel_n_mps or 0.0, vel_e_mps=det.vel_e_mps or 0.0,
                      cls=det.cls, confidence=min(0.999, det.confidence * self.cfg.detection_weight),
                      first_ts=det.ts, last_ts=det.ts, pos_sigma_m=det.pos_sigma_m,
                      sensors=[det.sensor_id], domains=[det.domain], identifiers=dict(det.identifiers),
                      classification=det.classification, origin_ingest_ts=det.ingest_ts,
                      sensor_last_ts={det.sensor_id: det.ts})
            self.tracks[t.track_id] = t
        else:
            self._update(t, det)
        self._index_identifiers(t)
        return t

    def _update(self, t: Track, det: Detection) -> None:
        dt = det.ts - t.last_ts
        plat0, plon0 = self._predict(t, det.ts)
        self.last_innovation_m = haversine_m(plat0, plon0, det.lat, det.lon)
        vmax = self.cfg.max_speed_mps.get(t.domain, self.cfg.default_max_speed_mps)
        implausible = (self.cfg.gate_base_m + self.cfg.sigma_gate_k * (det.pos_sigma_m + t.pos_sigma_m)
                       + 2.0 * vmax * max(abs(dt), 1.0))
        if self.last_innovation_m > implausible:       # e.g. spoofed AIS jump: keep the track, do not let it teleport
            self.last_outlier = True
            return
        if dt > 1e-6:  # in-order measurement: full alpha-beta update
            plat, plon = self._predict(t, det.ts)
            rn, re = to_local_m(plat, plon, det.lat, det.lon)       # residual vs prediction
            w = min(1.0, (self.cfg.ref_sigma_m / max(det.pos_sigma_m, 1.0)) ** 2)      # precision weighting
            a, b = self.cfg.alpha * w, self.cfg.beta * w * w
            nlat, nlon = from_local_m(plat, plon, a * rn, a * re)
            t.vel_n_mps += b * rn / dt
            t.vel_e_mps += b * re / dt
            t.lat, t.lon, t.last_ts = nlat, nlon, det.ts
            if det.vel_n_mps is not None and det.vel_e_mps is not None:
                t.vel_n_mps = 0.5 * (t.vel_n_mps + det.vel_n_mps)
                t.vel_e_mps = 0.5 * (t.vel_e_mps + det.vel_e_mps)
        # out-of-order / simultaneous: position unchanged, identity + confidence still fused
        t.pos_sigma_m = max(5.0, (1.0 / (1.0 / t.pos_sigma_m ** 2 + 1.0 / max(det.pos_sigma_m, 1.0) ** 2)) ** 0.5)
        c = det.confidence * self.cfg.detection_weight
        if det.cls != "UNKNOWN" and (t.cls == "UNKNOWN" or det.confidence > t.confidence):
            t.cls = det.cls
        t.confidence = min(0.999, 1.0 - (1.0 - t.confidence) * (1.0 - c))      # noisy-OR
        t.hits += 1
        if det.sensor_id not in t.sensors:
            t.sensors.append(det.sensor_id)
        if det.domain not in t.domains:
            t.domains.append(det.domain)
        t.identifiers.update({k: v for k, v in det.identifiers.items() if v})
        t.origin_ingest_ts = det.ingest_ts
        t.sensor_last_ts[det.sensor_id] = max(det.ts, t.sensor_last_ts.get(det.sensor_id, 0.0))
        if t.status == "LOST":
            t.status = "TENTATIVE"
        if t.hits >= self.cfg.confirm_hits and t.status == "TENTATIVE":
            t.status = "CONFIRMED"

    def _index_identifiers(self, t: Track) -> None:
        for k in IDENT_KEYS:
            if t.identifiers.get(k):
                self._ident_index[(k, str(t.identifiers[k]))] = t.track_id

    # ---- lifecycle ---------------------------------------------------
    def sweep(self, now: float) -> List[Track]:
        """Mark stale tracks LOST, drop very old ones. Returns tracks newly marked LOST."""
        newly_lost = []
        for tid in list(self.tracks):
            t = self.tracks[tid]
            age = now - t.last_ts
            if age > self.cfg.drop_after_s:
                del self.tracks[tid]
                self._ident_index = {k: v for k, v in self._ident_index.items() if v != tid}
            elif age > self.cfg.lost_after_s and t.status != "LOST":
                t.status = "LOST"
                newly_lost.append(t)
        return newly_lost
