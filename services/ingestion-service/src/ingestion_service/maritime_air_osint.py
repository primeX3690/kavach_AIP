"""Maritime & Air OSINT anomaly analyzer.

Automatically flags:
- AIS Dark Gaps (transponder shutoff > 30 minutes / configurable threshold)
- GPS coordinate spoofing jumps (kinematically implausible leaps)
- Loitering surveillance aircraft near sensitive corridors
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional, Tuple

from kavach_shared.geo import haversine_m
from kavach_shared.schemas import Event
from kavach_shared.zones import ZoneRegistry


@dataclass
class OsintThresholds:
    ais_dark_gap_s: float = 1800.0  # 30 minutes
    spoof_max_vessel_mps: float = 35.0
    spoof_max_aircraft_mps: float = 400.0
    spoof_min_jump_m: float = 5000.0
    loiter_window_s: float = 600.0
    loiter_radius_m: float = 8000.0
    loiter_min_points: int = 5


class MaritimeAirOSINT:
    """Stateful OSINT detector for maritime AIS and air ADS-B tracks."""

    def __init__(self, zones: Optional[ZoneRegistry] = None, thresholds: Optional[OsintThresholds] = None):
        self.zones = zones or ZoneRegistry()
        self.cfg = thresholds or OsintThresholds()
        self._last_ais: Dict[str, Tuple[float, float, float]] = {}  # id -> (ts, lat, lon)
        self._air_hist: Dict[str, Deque[Tuple[float, float, float]]] = {}
        self._flagged_gaps: Dict[str, float] = {}

    def observe(self, rec: Dict[str, Any], now: Optional[float] = None) -> List[Event]:
        events: List[Event] = []
        ts = float(rec.get("ts", rec.get("last_ts", now or time.time())))
        domain = str(rec.get("domain", "")).upper()
        ids = rec.get("identifiers") or {}
        lat = float(rec.get("lat", 0.0))
        lon = float(rec.get("lon", 0.0))
        key = ids.get("mmsi") or ids.get("icao") or rec.get("entity_id") or rec.get("track_id") or "UNKNOWN"

        if domain == "SEA":
            prev = self._last_ais.get(key)
            if prev is not None:
                pts, plat, plon = prev
                dt = ts - pts
                dist = haversine_m(plat, plon, lat, lon)
                if dt > self.cfg.ais_dark_gap_s:
                    events.append(Event(
                        type="OSINT_AIS_DARK_GAP",
                        severity="CRITICAL",
                        summary=f"AIS dark gap of {int(dt // 60)} min detected for vessel {key}",
                        entity_ids=[str(key)],
                        ts=ts,
                        details={"gap_s": round(dt, 1), "lat": lat, "lon": lon, "prev_lat": plat, "prev_lon": plon, "layer": "OSINT"},
                    ))
                if dt > 0 and dist > self.cfg.spoof_min_jump_m and (dist / dt) > self.cfg.spoof_max_vessel_mps:
                    events.append(Event(
                        type="OSINT_GPS_SPOOF_JUMP",
                        severity="CRITICAL",
                        summary=f"Possible GPS/AIS spoof jump of {dist / 1000.0:.1f} km for {key}",
                        entity_ids=[str(key)],
                        ts=ts,
                        details={"jump_m": round(dist, 1), "implied_mps": round(dist / dt, 1), "lat": lat, "lon": lon, "layer": "OSINT"},
                    ))
            self._last_ais[key] = (ts, lat, lon)
            self._flagged_gaps.pop(key, None)

        elif domain == "AIR":
            hist = self._air_hist.setdefault(key, deque(maxlen=60))
            if hist:
                pts, plat, plon = hist[-1]
                dt = ts - pts
                dist = haversine_m(plat, plon, lat, lon)
                if dt > 0 and dist > self.cfg.spoof_min_jump_m and (dist / dt) > self.cfg.spoof_max_aircraft_mps:
                    events.append(Event(
                        type="OSINT_GPS_SPOOF_JUMP",
                        severity="WARN",
                        summary=f"Implausible ADS-B position jump of {dist / 1000.0:.1f} km for {key}",
                        entity_ids=[str(key)],
                        ts=ts,
                        details={"jump_m": round(dist, 1), "implied_mps": round(dist / dt, 1), "lat": lat, "lon": lon, "layer": "OSINT"},
                    ))
            hist.append((ts, lat, lon))
            window = [(t, la, lo) for (t, la, lo) in hist if ts - t <= self.cfg.loiter_window_s]
            if len(window) >= self.cfg.loiter_min_points:
                clat = sum(p[1] for p in window) / len(window)
                clon = sum(p[2] for p in window) / len(window)
                max_r = max(haversine_m(clat, clon, p[1], p[2]) for p in window)
                near_zone = next((z for z in self.zones.zones.values() if z.contains(lat, lon)), None)
                if max_r <= self.cfg.loiter_radius_m:
                    events.append(Event(
                        type="OSINT_AIR_LOITER",
                        severity="WARN" if near_zone else "INFO",
                        summary=f"Aircraft {key} loitering (r={int(max_r)} m)" + (f" near {near_zone.name}" if near_zone else ""),
                        entity_ids=[str(key)],
                        ts=ts,
                        details={"radius_m": round(max_r, 1), "lat": lat, "lon": lon, "zone_id": near_zone.zone_id if near_zone else None, "layer": "OSINT"},
                    ))
        return events

    def sweep_dark_gaps(self, now: Optional[float] = None) -> List[Event]:
        """Flag vessels whose last AIS report exceeded the dark gap threshold."""
        now_ts = time.time() if now is None else float(now)
        events: List[Event] = []
        for key, (pts, plat, plon) in self._last_ais.items():
            gap = now_ts - pts
            if gap > self.cfg.ais_dark_gap_s and key not in self._flagged_gaps:
                self._flagged_gaps[key] = now_ts
                events.append(Event(
                    type="OSINT_AIS_DARK_GAP",
                    severity="CRITICAL",
                    summary=f"AIS silent for {int(gap // 60)} min on vessel {key}",
                    entity_ids=[str(key)],
                    ts=now_ts,
                    details={"gap_s": round(gap, 1), "lat": plat, "lon": plon, "layer": "OSINT"},
                ))
        return events
