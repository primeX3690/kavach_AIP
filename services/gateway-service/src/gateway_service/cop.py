"""Common Operating Picture: the live, merged view every force/agency reads from (through access policy)."""
from __future__ import annotations

import html
import math
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional

from kavach_shared.bus import Bus
from kavach_shared.geo import latlon_to_mgrs
from kavach_shared.schemas import Topics
from kavach_shared.zones import ZoneRegistry

UNIT_OF_DOMAIN = {"SEA": "NAVY", "AIR": "IAF", "LAND": "ARMY", "SPACE": "INTEL", "CYBER": "INTEL", "SIGINT": "INTEL", "HUMINT": "INTEL"}

# MIL-STD-2525 / CoT affiliation codes
AFFILIATION_COT = {
    "FRIEND": "f",
    "HOSTILE": "h",
    "SUSPECT": "s",
    "NEUTRAL": "n",
    "UNKNOWN": "u",
}


def _infer_affiliation(m: Dict[str, Any]) -> str:
    ids = m.get("identifiers") or {}
    aff = str(ids.get("affiliation", "")).upper()
    if aff in AFFILIATION_COT:
        return aff
    if m.get("domain") == "ORBITAL_SATELLITE" or m.get("cls") in ("WEATHER_BALLOON", "CIVIL_EARTH_OBSERVATION"):
        return "NEUTRAL"
    if ids.get("link_jammed") == "true":
        return "HOSTILE"
    if ids.get("callsign", "").startswith(("IAF", "DEMO01", "IND")):
        return "FRIEND"
    return "UNKNOWN"


def _cot_type(domain: str, cls: str, affiliation: str) -> str:
    a = AFFILIATION_COT.get(affiliation, "u")
    c_up = (cls or "").upper()
    if "DRONE" in c_up or "UAV" in c_up:
        return f"a-{a}-A-M-F-Q"
    if domain == "SEA":
        return f"a-{a}-S-X-M"
    if domain == "AIR":
        return f"a-{a}-A-M-F"
    if domain == "LAND":
        return f"a-{a}-G-U-C"
    if domain == "ORBITAL_SATELLITE":
        return f"a-{a}-P-S"
    return f"a-{a}-G"


def entity_to_cot_xml(e: Dict[str, Any], stale_s: float = 120.0) -> str:
    """Serialize a COP entity view into an ATAK/TAK Cursor-on-Target (CoT v2.0) XML event."""
    now = float(e.get("last_ts") or time.time())
    t_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    s_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + stale_s))
    uid = html.escape(str(e.get("entity_id", "UNKNOWN")))
    callsign = html.escape(str((e.get("identifiers") or {}).get("callsign") or (e.get("identifiers") or {}).get("mmsi") or uid))
    aff = str(e.get("affiliation", "UNKNOWN")).upper()
    ctype = _cot_type(str(e.get("domain", "")), str(e.get("kind", "")), aff)
    lat = float(e.get("lat", 0.0))
    lon = float(e.get("lon", 0.0))
    hae = float((e.get("altitude_km") or 0.0) * 1000.0)
    spd = float(e.get("speed_mps", 0.0))
    crs = float(e.get("course_deg", 0.0))
    mgrs = html.escape(str(e.get("mgrs", "")))
    return (
        f'<event version="2.0" uid="{uid}" type="{ctype}" how="m-g" '
        f'time="{t_str}" start="{t_str}" stale="{s_str}">'
        f'<point lat="{lat:.6f}" lon="{lon:.6f}" hae="{hae:.1f}" ce="25.0" le="25.0"/>'
        f'<detail>'
        f'<contact callsign="{callsign}"/>'
        f'<track course="{crs:.1f}" speed="{spd:.2f}"/>'
        f'<remarks>affiliation={aff} domain={html.escape(str(e.get("domain", "")))} mgrs={mgrs}</remarks>'
        f'</detail></event>'
    )


def unit_of(domain: Optional[str]) -> str:
    return UNIT_OF_DOMAIN.get(domain or "", "JOINT")


class CommonOperatingPicture:
    def __init__(self, bus: Bus, zones: Optional[ZoneRegistry] = None, store=None, clock: Callable[[], float] = time.time,
                 keep_lost_s: float = 600.0, max_events: int = 5000):
        self.bus, self.zones, self.store, self.clock, self.keep_lost_s = bus, zones or ZoneRegistry(), store, clock, keep_lost_s
        self.tracks: Dict[str, Dict[str, Any]] = {}
        self.entity_of: Dict[str, str] = {}
        self.event_log: Deque[Dict[str, Any]] = deque(maxlen=max_events)
        self.trails: Dict[str, Deque] = {}

    def start(self) -> None:
        self.bus.subscribe(Topics.TRACK_UPDATED, self._on_track)
        self.bus.subscribe(Topics.TRACK_LOST, self._on_track)
        self.bus.subscribe(Topics.ENTITY_UPDATED, lambda s, m: self.entity_of.__setitem__(m["track_id"], m["entity_id"]))
        self.bus.subscribe(Topics.EVENT, lambda s, m: self.event_log.append(m))

    def _on_track(self, subject: str, m: Dict[str, Any]) -> None:
        self.tracks[m["track_id"]] = m
        key = (m.get("identifiers") or {}).get("mmsi") or (m.get("identifiers") or {}).get("icao") or m["track_id"]
        tr = self.trails.setdefault(key, deque(maxlen=200))
        if not tr or m["last_ts"] > tr[-1][0]:
            tr.append((m["last_ts"], m["lat"], m["lon"]))

    # ---- DataSource protocol (used by the query executor) -----------------
    def entities(self) -> List[Dict[str, Any]]:
        now, best = self.clock(), {}
        for tid, m in self.tracks.items():
            if m.get("status") == "LOST" and now - m["last_ts"] > self.keep_lost_s:
                continue
            eid = self.entity_of.get(tid, tid)
            if eid not in best or m["last_ts"] > best[eid]["last_ts"]:
                best[eid] = m
        return [self.view(m, eid) for eid, m in best.items()]

    def view(self, m: Dict[str, Any], eid: Optional[str] = None) -> Dict[str, Any]:
        ids = m.get("identifiers") or {}
        lat, lon = float(m["lat"]), float(m["lon"])
        try:
            mgrs = latlon_to_mgrs(lat, lon, precision=4)
        except ValueError:
            mgrs = "N/A"
        aff = _infer_affiliation(m)
        return {"entity_id": eid or self.entity_of.get(m["track_id"], m["track_id"]), "track_id": m["track_id"],
                "key": ids.get("mmsi") or ids.get("icao") or ids.get("drone_id") or m["track_id"],
                "kind": m.get("cls") or "UNKNOWN", "domain": m["domain"], "status": m["status"], "lat": lat, "lon": lon,
                "mgrs": mgrs, "affiliation": aff,
                "speed_mps": round(math.hypot(m.get("vel_n_mps", 0.0), m.get("vel_e_mps", 0.0)), 1),
                "course_deg": round(math.degrees(math.atan2(m.get("vel_e_mps", 0.0), m.get("vel_n_mps", 0.0))) % 360, 1),
                "confidence": round(m.get("confidence", 0.0), 3), "last_ts": m["last_ts"], "identifiers": ids,
                "sensors": m.get("sensors", []), "classification": m.get("classification", "RESTRICTED"), "unit": unit_of(m["domain"]),
                "altitude_km": m.get("altitude_km"), "velocity_kms": m.get("velocity_kms"),
                "predicted_waypoints": m.get("predicted_waypoints", [])}

    def export_cot_xml(self, visible_entities: List[Dict[str, Any]], stale_s: float = 120.0) -> str:
        body = "\n".join(entity_to_cot_xml(e, stale_s=stale_s) for e in visible_entities)
        return f'<?xml version="1.0" encoding="UTF-8"?>\n<events>\n{body}\n</events>\n'

    def entity(self, ref: str) -> Optional[Dict[str, Any]]:
        for e in self.entities():
            if ref in (e["entity_id"], e["key"], e["track_id"], *e["identifiers"].values()):
                return e
        return None

    def events(self, since_ts: float, type: Optional[str] = None, severity: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        evs = [e for e in self.event_log if e["ts"] >= since_ts and (not type or e["type"] == type) and (not severity or e["severity"] == severity)]
        if self.store is not None and not evs:
            evs = self.store.events_since(since_ts, type, severity, limit)
        return sorted(evs, key=lambda e: -e["ts"])[:limit]

    def history(self, key: str, since_ts: float) -> List[Dict[str, Any]]:
        if self.store is not None:
            rows = self.store.since(key, since_ts)
            if rows:
                return rows
        return [{"ts": t, "lat": la, "lon": lo} for t, la, lo in self.trails.get(key, []) if t >= since_ts]

    def event_resource(self, ev: Dict[str, Any]) -> Dict[str, Any]:
        """Classification/unit used to decide who may see an event = that of the entity it concerns."""
        ent = None
        for eid in ev.get("entity_ids", []):
            ent = next((e for e in self.entities() if e["entity_id"] == eid), None)
            if ent:
                break
        return {"classification": ent["classification"] if ent else "RESTRICTED", "unit": ent["unit"] if ent else None}
