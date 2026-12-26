"""Kinematic trajectory prediction (CV + CA Alpha-Beta / Kalman filter) for tracked
aircraft, vessels, and low-altitude drones, plus CivilCorridorMonitor compatibility."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from kavach_shared.corridors import CivilCorridorMonitor
from kavach_shared.geo import from_local_m, to_local_m
from kavach_shared.schemas import Track

DEFAULT_HORIZONS_S: Tuple[int, ...] = (15, 30, 60)

# Process noise acceleration std-dev (m/s^2) per domain/class
_PROCESS_NOISE_MPS2 = {
    "AIR": 4.5,
    "DRONE": 3.5,
    "UAV": 3.5,
    "SEA": 0.35,
    "LAND": 1.8,
    "HIGH_ALTITUDE_TELEMETRY": 0.8,
}


@dataclass
class PredictedWaypoint:
    horizon_s: int
    ts: float
    lat: float
    lon: float
    alt_m: float
    speed_mps: float
    heading_deg: float
    uncertainty_radius_m: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "horizon_s": self.horizon_s,
            "ts": round(self.ts, 2),
            "lat": round(self.lat, 6),
            "lon": round(self.lon, 6),
            "alt_m": round(self.alt_m, 1),
            "speed_mps": round(self.speed_mps, 2),
            "heading_deg": round(self.heading_deg, 1),
            "uncertainty_radius_m": round(self.uncertainty_radius_m, 1),
        }


@dataclass
class _AxisState:
    """1-D constant-acceleration Kalman state [pos, vel, acc] with 3x3 covariance."""
    p: float = 0.0
    v: float = 0.0
    a: float = 0.0
    # Flat 3x3 covariance P (row-major)
    P: List[float] = None  # type: ignore

    def __post_init__(self):
        if self.P is None:
            self.P = [2500.0, 0.0, 0.0,
                      0.0, 400.0, 0.0,
                      0.0, 0.0, 25.0]


def _mat3_mul(A: List[float], B: List[float]) -> List[float]:
    C = [0.0] * 9
    for i in range(3):
        for j in range(3):
            C[i * 3 + j] = sum(A[i * 3 + k] * B[k * 3 + j] for k in range(3))
    return C


def _mat3_T(A: List[float]) -> List[float]:
    return [A[j * 3 + i] for i in range(3) for j in range(3)]


def _ca_predict_axis(s: _AxisState, dt: float, q_acc: float) -> _AxisState:
    if dt <= 0.0:
        return _AxisState(s.p, s.v, s.a, list(s.P))
    dt2 = 0.5 * dt * dt
    F = [1.0, dt, dt2,
         0.0, 1.0, dt,
         0.0, 0.0, 1.0]
    p = s.p + s.v * dt + s.a * dt2
    v = s.v + s.a * dt
    a = s.a * math.exp(-dt / 45.0)  # gently damp acceleration for long horizons
    FP = _mat3_mul(F, s.P)
    P = _mat3_mul(FP, _mat3_T(F))
    q2 = q_acc * q_acc
    # White-noise jerk process covariance contribution
    P[0] += 0.25 * (dt ** 4) * q2
    P[4] += (dt ** 2) * q2
    P[8] += max(0.05, dt * 0.1) * q2
    return _AxisState(p, v, a, P)


def _ca_update_axis(s: _AxisState, z: float, r_sigma: float) -> _AxisState:
    R = max(4.0, r_sigma * r_sigma)
    # Observation matrix H = [1, 0, 0]
    S = s.P[0] + R
    K = [s.P[0] / S, s.P[3] / S, s.P[6] / S]
    innov = z - s.p
    p = s.p + K[0] * innov
    v = s.v + K[1] * innov
    a = s.a + K[2] * innov
    # Joseph-like simplified covariance update P = (I - KH) P
    P = [
        (1.0 - K[0]) * s.P[0], (1.0 - K[0]) * s.P[1], (1.0 - K[0]) * s.P[2],
        s.P[3] - K[1] * s.P[0], s.P[4] - K[1] * s.P[1], s.P[5] - K[1] * s.P[2],
        s.P[6] - K[2] * s.P[0], s.P[7] - K[2] * s.P[1], s.P[8] - K[2] * s.P[2],
    ]
    return _AxisState(p, v, a, P)


class TrackKinematicFilter:
    """Maintains CV+CA Kalman state in a local tangent plane anchored at the track's first fix."""

    def __init__(self, track_id: str, domain: str, lat0: float, lon0: float, alt0_m: float, ts0: float,
                 vn0: float = 0.0, ve0: float = 0.0, cls: str = "UNKNOWN", sigma_m: float = 50.0):
        self.track_id = track_id
        self.domain = domain
        self.cls = cls
        self.lat0 = lat0
        self.lon0 = lon0
        self.last_ts = ts0
        p0 = sigma_m * sigma_m
        self.n = _AxisState(0.0, vn0, 0.0, [p0, 0.0, 0.0, 0.0, 225.0, 0.0, 0.0, 0.0, 9.0])
        self.e = _AxisState(0.0, ve0, 0.0, [p0, 0.0, 0.0, 0.0, 225.0, 0.0, 0.0, 0.0, 9.0])
        self.u = _AxisState(alt0_m, 0.0, 0.0, [max(100.0, p0), 0.0, 0.0, 0.0, 25.0, 0.0, 0.0, 0.0, 1.0])

    @property
    def q_acc(self) -> float:
        c_up = (self.cls or "").upper()
        if "DRONE" in c_up or "UAV" in c_up or "SWARM" in c_up:
            return _PROCESS_NOISE_MPS2["DRONE"]
        return _PROCESS_NOISE_MPS2.get(self.domain, 1.5)

    def update(self, lat: float, lon: float, alt_m: float, ts: float, sigma_m: float = 50.0,
               vel_n_mps: Optional[float] = None, vel_e_mps: Optional[float] = None) -> None:
        dt = max(0.0, ts - self.last_ts)
        if dt > 0.0:
            self.n = _ca_predict_axis(self.n, dt, self.q_acc)
            self.e = _ca_predict_axis(self.e, dt, self.q_acc)
            self.u = _ca_predict_axis(self.u, dt, max(0.2, self.q_acc * 0.25))
            self.last_ts = ts
        rn, re = to_local_m(self.lat0, self.lon0, lat, lon)
        self.n = _ca_update_axis(self.n, rn, sigma_m)
        self.e = _ca_update_axis(self.e, re, sigma_m)
        self.u = _ca_update_axis(self.u, alt_m, max(10.0, sigma_m * 0.5))
        if vel_n_mps is not None and vel_e_mps is not None:
            # Blend velocity measurement directly (alpha-beta style correction)
            self.n.v = 0.6 * self.n.v + 0.4 * vel_n_mps
            self.e.v = 0.6 * self.e.v + 0.4 * vel_e_mps

    def predict(self, horizons_s: Sequence[int] = DEFAULT_HORIZONS_S) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        q = self.q_acc
        qu = max(0.2, q * 0.25)
        for h in horizons_s:
            pn = _ca_predict_axis(self.n, float(h), q)
            pe = _ca_predict_axis(self.e, float(h), q)
            pu = _ca_predict_axis(self.u, float(h), qu)
            plat, plon = from_local_m(self.lat0, self.lon0, pn.p, pe.p)
            speed = math.hypot(pn.v, pe.v)
            heading = (math.degrees(math.atan2(pe.v, pn.v)) + 360.0) % 360.0 if speed > 1e-3 else 0.0
            sigma_r = math.sqrt(max(0.0, pn.P[0] + pe.P[0]))
            out.append(PredictedWaypoint(
                horizon_s=int(h),
                ts=self.last_ts + float(h),
                lat=plat,
                lon=plon,
                alt_m=max(0.0, pu.p),
                speed_mps=speed,
                heading_deg=heading,
                uncertainty_radius_m=sigma_r,
            ).to_dict())
        return out


class TrajectoryEstimator:
    """Multi-track CV+CA Alpha-Beta / Kalman kinematic predictor.

    Produces 15s, 30s, and 60s predicted waypoints (lat, lon, alt, speed, heading,
    uncertainty_radius_m) for aircraft, vessels, and low-altitude drones.
    """

    def __init__(self, horizons_s: Sequence[int] = DEFAULT_HORIZONS_S):
        self.horizons_s = tuple(int(h) for h in horizons_s)
        self._filters: Dict[str, TrackKinematicFilter] = {}

    def observe(self, track: Track) -> List[Dict[str, Any]]:
        alt_m = (track.altitude_km or 0.0) * 1000.0
        f = self._filters.get(track.track_id)
        if f is None:
            f = TrackKinematicFilter(
                track.track_id, track.domain, track.lat, track.lon, alt_m, track.last_ts,
                vn0=track.vel_n_mps, ve0=track.vel_e_mps, cls=track.cls, sigma_m=track.pos_sigma_m,
            )
            self._filters[track.track_id] = f
        else:
            f.cls = track.cls or f.cls
            f.update(track.lat, track.lon, alt_m, track.last_ts, sigma_m=track.pos_sigma_m,
                     vel_n_mps=track.vel_n_mps, vel_e_mps=track.vel_e_mps)
        return f.predict(self.horizons_s)

    def predict_track(self, track: Track, horizons_s: Optional[Sequence[int]] = None) -> List[Dict[str, Any]]:
        horizons = self.horizons_s if horizons_s is None else horizons_s
        f = self._filters.get(track.track_id)
        if f is not None:
            return f.predict(horizons)
        temp = TrackKinematicFilter(
            track.track_id, track.domain, track.lat, track.lon,
            (track.altitude_km or 0.0) * 1000.0, track.last_ts,
            vn0=track.vel_n_mps, ve0=track.vel_e_mps, cls=track.cls, sigma_m=track.pos_sigma_m,
        )
        return temp.predict(horizons)

    def drop(self, track_id: str) -> None:
        self._filters.pop(track_id, None)


__all__ = [
    "CivilCorridorMonitor",
    "DEFAULT_HORIZONS_S",
    "PredictedWaypoint",
    "TrackKinematicFilter",
    "TrajectoryEstimator",
]
