"""Rule + statistics based maritime/air anomaly detection on fused tracks.

Explainable by construction: every alert carries the rule, the numbers and the zone/route involved.
Rules: GEOFENCE_BREACH, LOITERING, AIS_DARK / AIS_RESUMED, NON_COOPERATIVE_CONTACT, POSSIBLE_SPOOFING,
RENDEZVOUS, ROUTE_DEVIATION, SPEED_ANOMALY (Welford z-score) and a compound THREAT_SCORE_HIGH."""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from kavach_shared.bus import Bus
from kavach_shared.geo import haversine_m
from kavach_shared.schemas import Event, Topics, Track
from kavach_shared.zones import ZoneRegistry, distance_to_polyline_m

COOP_PREFIXES = ("ais", "adsb")
WEIGHTS = {"GEOFENCE_BREACH": 3, "AIS_DARK": 3, "RENDEZVOUS": 3, "POSSIBLE_SPOOFING": 3, "ROUTE_DEVIATION": 2,
           "LOITERING": 1, "NON_COOPERATIVE_CONTACT": 1, "SPEED_ANOMALY": 1}


@dataclass
class AnomalyConfig:
    dark_after_s: float = 180.0
    loiter_window_s: float = 600.0
    loiter_radius_m: float = 600.0
    loiter_min_points: int = 6
    rendezvous_dist_m: float = 500.0
    rendezvous_dwell_m: float = 300.0         # max net displacement of each vessel over the dwell window
    rendezvous_min_s: float = 300.0
    spoof_min_jump_m: float = 1500.0
    spoof_speed_factor: float = 2.0
    speed_z: float = 4.0
    baseline_min: int = 30
    max_speed: Dict[str, float] = field(default_factory=lambda: {"SEA": 30.0, "AIR": 350.0, "LAND": 40.0})
    threat_threshold: int = 6
    threat_decay_s: float = 3600.0


class RouteRegistry:
    def __init__(self):
        self.routes: Dict[str, Tuple[List[Tuple[float, float]], float]] = {}

    def set_route(self, key: str, polyline: List[Tuple[float, float]], tolerance_m: float = 5000.0) -> None:
        self.routes[key] = (polyline, tolerance_m)


class _Welford:
    def __init__(self):
        self.n, self.mean, self.m2 = 0, 0.0, 0.0

    def add(self, x: float) -> None:
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)

    def std(self) -> float:
        return math.sqrt(self.m2 / (self.n - 1)) if self.n > 1 else 0.0


def track_key(t: Track) -> str:
    return t.identifiers.get("mmsi") or t.identifiers.get("icao") or t.track_id


class AnomalyDetector:
    def __init__(self, bus: Bus, zones: Optional[ZoneRegistry] = None, routes: Optional[RouteRegistry] = None,
                 cfg: Optional[AnomalyConfig] = None, clock: Callable[[], float] = time.time):
        self.bus, self.zones, self.routes = bus, zones or ZoneRegistry(), routes or RouteRegistry()
        self.cfg, self.clock = cfg or AnomalyConfig(), clock
        self.hist: Dict[str, Deque[Tuple[float, float, float]]] = {}
        self.raw_last: Dict[Tuple[str, str], Tuple[float, float, float, float]] = {}
        self.last_track: Dict[str, Track] = {}
        self.entity_of: Dict[str, str] = {}
        self._active: Set[Tuple] = set()
        self._inside: Dict[str, Set[str]] = {}
        self._baseline: Dict[Tuple[str, str], _Welford] = {}
        self._rv_start: Dict[Tuple[str, str], float] = {}
        self._threat: Dict[str, List[Tuple[float, int]]] = {}
        self.emitted: List[Event] = []

    def start(self) -> None:
        self.bus.subscribe(Topics.ENTITY_UPDATED, lambda s, m: self.entity_of.__setitem__(m["track_id"], m["entity_id"]))
        self.bus.subscribe(Topics.TRACK_UPDATED, self.on_track)

    # ------------------------------------------------------------------
    def on_track(self, subject: str, msg: Dict[str, Any]) -> None:
        t = Track.from_dict(msg)
        key = track_key(t)
        self.last_track[key] = t
        h = self.hist.setdefault(key, deque(maxlen=600))
        if not h or t.last_ts > h[-1][0]:
            h.append((t.last_ts, t.lat, t.lon))
        speed = math.hypot(t.vel_n_mps, t.vel_e_mps)
        in_port = any(z.kind == "PORT" for z in self.zones.containing(t.lat, t.lon, t.domain))
        self._spoofing(t, key, msg)
        self._ais_resumed(t, key)
        if t.status == "CONFIRMED":
            self._geofence(t, key)
            self._non_cooperative(t, key)
            self._route(t, key)
            if not in_port:
                self._loiter(t, key, h)
            self._rendezvous(t, key, speed)
            self._speed(t, key, speed)

    def sweep(self, now: Optional[float] = None) -> None:
        now = self.clock() if now is None else now
        for key, t in list(self.last_track.items()):
            coop = [ts for sid, ts in t.sensor_last_ts.items() if sid.lower().startswith(COOP_PREFIXES)]
            if not coop or t.domain not in ("SEA", "AIR"):
                continue
            in_port = any(z.kind == "PORT" for z in self.zones.containing(t.lat, t.lon, t.domain))
            fresh_other = now - t.last_ts <= self.cfg.dark_after_s
            if now - max(coop) > self.cfg.dark_after_s and fresh_other and not in_port:
                self._alert("AIS_DARK", "WARN", t, key,
                            f"{key}: cooperative reports silent {int(now - max(coop))}s while still tracked by other sensors",
                            {"silent_s": int(now - max(coop)), "cooperative_last_ts": max(coop)}, once=("AIS_DARK", key))

    # ---- rules -------------------------------------------------------
    def _spoofing(self, t: Track, key: str, msg: Dict[str, Any]) -> None:
        raw = msg.get("raw")
        if not raw:
            return
        k2 = (key, raw["sensor_id"])
        prev = self.raw_last.get(k2)
        sig = float(raw.get("sigma", 0.0))
        self.raw_last[k2] = (raw["ts"], raw["lat"], raw["lon"], sig)
        if not prev or raw["ts"] <= prev[0]:
            return
        d = haversine_m(prev[1], prev[2], raw["lat"], raw["lon"])
        v = d / (raw["ts"] - prev[0])
        vmax = self.cfg.max_speed.get(t.domain, 60.0)
        # a jump only counts if it exceeds what the two measurements' own uncertainty (e.g. a coarse RF fix) can explain
        if d >= max(self.cfg.spoof_min_jump_m, 4.0 * (prev[3] + sig)) and v > vmax * self.cfg.spoof_speed_factor:
            self._alert("POSSIBLE_SPOOFING", "WARN", t, key,
                        f"{key}: reported position jumped {d/1000:.1f} km at implied {v:.0f} m/s (max plausible {vmax:.0f})",
                        {"jump_m": round(d), "implied_mps": round(v), "sensor": raw["sensor_id"]},
                        once=("POSSIBLE_SPOOFING", key, int(raw["ts"] // 600)))

    def _ais_resumed(self, t: Track, key: str) -> None:
        if ("AIS_DARK", key) in self._active:
            coop = [ts for sid, ts in t.sensor_last_ts.items() if sid.lower().startswith(COOP_PREFIXES)]
            if coop and t.last_ts - max(coop) < self.cfg.dark_after_s:
                self._active.discard(("AIS_DARK", key))
                self._alert("AIS_RESUMED", "INFO", t, key, f"{key}: cooperative reports resumed", {}, once=None)

    def _geofence(self, t: Track, key: str) -> None:
        now_in = {z.zone_id for z in self.zones.containing(t.lat, t.lon, t.domain)
                  if z.kind in ("RESTRICTED", "EEZ", "AREA_OF_INTEREST")}
        prev = self._inside.get(key, set())
        for zid in now_in - prev:
            z = self.zones.zones[zid]
            self._alert("GEOFENCE_BREACH", z.severity, t, key, f"{key} entered {z.name} ({z.kind})",
                        {"zone": z.name, "zone_id": zid}, once=None)
        self._inside[key] = now_in

    def _non_cooperative(self, t: Track, key: str) -> None:
        if t.domain in ("SEA", "AIR") and not any(s.lower().startswith(COOP_PREFIXES) for s in t.sensors) \
                and not (t.identifiers.get("mmsi") or t.identifiers.get("icao")):
            self._alert("NON_COOPERATIVE_CONTACT", "WARN", t, key,
                        f"{t.cls} confirmed by {len(t.sensors)} sensor(s) with no AIS/ADS-B identity",
                        {"sensors": t.sensors}, once=("NON_COOPERATIVE_CONTACT", key))

    def _route(self, t: Track, key: str) -> None:
        if key not in self.routes.routes:
            return
        line, tol = self.routes.routes[key]
        d = distance_to_polyline_m(t.lat, t.lon, line)
        if d > tol:
            self._alert("ROUTE_DEVIATION", "WARN", t, key,
                        f"{key} is {d/1000:.1f} km off its declared route (tolerance {tol/1000:.1f} km)",
                        {"offset_m": round(d), "tolerance_m": tol}, once=("ROUTE_DEVIATION", key))
        elif d < tol * 0.7:
            self._active.discard(("ROUTE_DEVIATION", key))

    def _dwell_displacement(self, key: str, t_now: float, window: float) -> Optional[float]:
        """Net displacement between the first and second half of the last `window` seconds (noise-robust, unlike path length).
        None if the history does not yet cover ~80% of the window."""
        pts = [p for p in self.hist.get(key, ()) if p[0] >= t_now - window]
        if len(pts) < 4 or pts[-1][0] - pts[0][0] < 0.8 * window:
            return None
        mid = len(pts) // 2
        h1, h2 = pts[:mid], pts[mid:]
        la1, lo1 = sum(p[1] for p in h1) / len(h1), sum(p[2] for p in h1) / len(h1)
        la2, lo2 = sum(p[1] for p in h2) / len(h2), sum(p[2] for p in h2) / len(h2)
        return haversine_m(la1, lo1, la2, lo2)

    def _loiter(self, t: Track, key: str, h: Deque) -> None:
        pts = [p for p in h if p[0] >= t.last_ts - self.cfg.loiter_window_s]
        disp = self._dwell_displacement(key, t.last_ts, self.cfg.loiter_window_s)
        if disp is None or len(pts) < self.cfg.loiter_min_points:
            return
        clat = sum(p[1] for p in pts) / len(pts)
        clon = sum(p[2] for p in pts) / len(pts)
        maxd = max(haversine_m(clat, clon, p[1], p[2]) for p in pts)
        if maxd <= self.cfg.loiter_radius_m and disp <= 0.5 * self.cfg.loiter_radius_m:
            self._alert("LOITERING", "INFO", t, key,
                        f"{key} loitering within {int(maxd)} m for {int(pts[-1][0]-pts[0][0])}s",
                        {"radius_m": int(maxd), "duration_s": int(pts[-1][0] - pts[0][0])}, once=("LOITERING", key))
        elif maxd > 2 * self.cfg.loiter_radius_m:
            self._active.discard(("LOITERING", key))

    def _rendezvous(self, t: Track, key: str, speed: float) -> None:
        for okey, ot in self.last_track.items():
            if okey == key or ot.domain != t.domain or abs(ot.last_ts - t.last_ts) > 60:
                continue
            pair = tuple(sorted((key, okey)))
            close = haversine_m(t.lat, t.lon, ot.lat, ot.lon) <= self.cfg.rendezvous_dist_m and ot.status == "CONFIRMED"
            win = self.cfg.rendezvous_min_s
            d1, d2 = self._dwell_displacement(key, t.last_ts, win), self._dwell_displacement(okey, t.last_ts, win)
            dwelling = d1 is not None and d2 is not None and max(d1, d2) <= self.cfg.rendezvous_dwell_m
            if close:
                self._rv_start.setdefault(pair, t.last_ts)
            if close and dwelling:
                start = self._rv_start[pair]
                if t.last_ts - start >= self.cfg.rendezvous_min_s:
                    self._alert("RENDEZVOUS", "WARN", t, key,
                                f"{pair[0]} and {pair[1]} stationary within {self.cfg.rendezvous_dist_m:.0f} m for {int(t.last_ts - start)}s",
                                {"other": okey, "duration_s": int(t.last_ts - start)},
                                once=("RENDEZVOUS",) + pair, extra_ids=[okey])
            elif not close:
                self._rv_start.pop(pair, None)
                self._active.discard(("RENDEZVOUS",) + pair)

    def _speed(self, t: Track, key: str, speed: float) -> None:
        if t.hits < 5:
            return
        b = self._baseline.setdefault((t.domain, t.cls), _Welford())
        if b.n >= self.cfg.baseline_min and b.std() > 0.01:
            z = (speed - b.mean) / b.std()
            if abs(z) >= self.cfg.speed_z:
                self._alert("SPEED_ANOMALY", "INFO", t, key,
                            f"{key} speed {speed:.1f} m/s is {z:+.1f} sigma from {t.cls} baseline {b.mean:.1f}",
                            {"z": round(z, 1), "speed": round(speed, 1)}, once=("SPEED_ANOMALY", key, int(t.last_ts // 900)))
        b.add(speed)

    # ---- output ------------------------------------------------------
    def _alert(self, typ: str, sev: str, t: Track, key: str, summary: str, details: Dict[str, Any],
               once: Optional[Tuple], extra_ids: Optional[List[str]] = None) -> None:
        if once is not None:
            if once in self._active:
                return
            self._active.add(once)
        eid = self.entity_of.get(t.track_id, t.track_id)
        ev = Event(typ, sev, summary, [eid] + (extra_ids or []), ts=t.last_ts, origin_ingest_ts=t.origin_ingest_ts,
                   details=dict(details, track_id=t.track_id, key=key, lat=t.lat, lon=t.lon, rule=typ))
        self.emitted.append(ev)
        self.bus.publish(Topics.EVENT, ev.to_dict())
        w = WEIGHTS.get(typ)
        if w:
            lst = self._threat.setdefault(key, [])
            lst.append((t.last_ts, w))
            lst[:] = [(ts, x) for ts, x in lst if t.last_ts - ts <= self.cfg.threat_decay_s]
            score = sum(x for _, x in lst)
            if score >= self.cfg.threat_threshold and ("THREAT", key) not in self._active:
                self._active.add(("THREAT", key))
                rules = sorted({e.type for e in self.emitted if e.details.get("key") == key and e.type in WEIGHTS})
                tev = Event("THREAT_SCORE_HIGH", "CRITICAL", f"{key}: compound anomaly score {score} from {', '.join(rules)}",
                            [eid], ts=t.last_ts, origin_ingest_ts=t.origin_ingest_ts,
                            details={"score": score, "rules": rules, "track_id": t.track_id, "key": key,
                                     "lat": t.lat, "lon": t.lon, "rule": "THREAT_SCORE_HIGH"})
                self.emitted.append(tev)
                self.bus.publish(Topics.EVENT, tev.to_dict())
