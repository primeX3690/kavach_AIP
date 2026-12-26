"""MAVLink & SwarmOS UDP/JSON telemetry ingester.

Parses drone ID, GPS/VIO position, battery, link-jammed status, and mission state
into normalized Kavach Detection records (via normalize_generic). Supports both
newline-delimited JSON and compact MAVLink-like key=value / CSV frames over UDP
without external dependencies (100% air-gapped).
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from kavach_shared.schemas import Detection


class SwarmParseError(ValueError):
    """Raised when a MAVLink / SwarmOS telemetry frame cannot be parsed."""


@dataclass
class DroneTelemetry:
    drone_id: str
    lat: float
    lon: float
    alt_m: float = 120.0
    vel_n_mps: float = 0.0
    vel_e_mps: float = 0.0
    battery_pct: float = 100.0
    link_jammed: bool = False
    mission_state: str = "PATROL"
    nav_source: str = "GPS"  # GPS | VIO | DEAD_RECKONING
    affiliation: str = "UNKNOWN"  # FRIEND | HOSTILE | SUSPECT | UNKNOWN
    swarm_id: str = "SWARM-01"
    ts: float = field(default_factory=time.time)
    classification: str = "SECRET"
    heading_deg: Optional[float] = None
    speed_mps: Optional[float] = None

    def to_record(self, sensor_id: str = "mavlink-swarm-1") -> Dict[str, Any]:
        vn, ve = self.vel_n_mps, self.vel_e_mps
        if self.speed_mps is not None and self.heading_deg is not None:
            rad = math.radians(self.heading_deg % 360.0)
            vn = self.speed_mps * math.cos(rad)
            ve = self.speed_mps * math.sin(rad)
        sigma = 35.0 if self.link_jammed or self.nav_source == "DEAD_RECKONING" else (12.0 if self.nav_source == "VIO" else 8.0)
        return {
            "sensor_id": sensor_id,
            "domain": "AIR",
            "ts": self.ts,
            "lat": self.lat,
            "lon": self.lon,
            "alt_m": self.alt_m,
            "vel_n_mps": vn,
            "vel_e_mps": ve,
            "cls": "UAV_DRONE",
            "confidence": 0.92 if not self.link_jammed else 0.7,
            "pos_sigma_m": sigma,
            "classification": self.classification,
            "identifiers": {
                "drone_id": self.drone_id,
                "callsign": self.drone_id,
                "swarm_id": self.swarm_id,
                "affiliation": self.affiliation,
                "mission_state": self.mission_state,
                "nav_source": self.nav_source,
                "battery_pct": f"{self.battery_pct:.1f}",
                "link_jammed": "true" if self.link_jammed else "false",
            },
        }


def parse_mavlink_swarm_frame(raw: str | bytes | Dict[str, Any], default_ts: Optional[float] = None) -> DroneTelemetry:
    """Parse JSON dict/string or MAVLINK_SWARM CSV/KV frame into DroneTelemetry."""
    ts_default = time.time() if default_ts is None else float(default_ts)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")

    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            raise SwarmParseError("empty frame")
        if text.startswith("{"):
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                raise SwarmParseError(f"invalid JSON telemetry: {exc}") from exc
        elif text.startswith("MAV,") or text.startswith("SWARM,"):
            parts = [p.strip() for p in text.split(",")]
            if len(parts) < 5:
                raise SwarmParseError("compact frame requires at least 5 fields")
            try:
                data = {
                    "drone_id": parts[1],
                    "lat": float(parts[2]),
                    "lon": float(parts[3]),
                    "alt_m": float(parts[4]),
                    "battery_pct": float(parts[5]) if len(parts) > 5 else 100.0,
                    "link_jammed": parts[6].lower() in ("1", "true", "yes", "jammed") if len(parts) > 6 else False,
                    "mission_state": parts[7] if len(parts) > 7 else "PATROL",
                    "nav_source": parts[8] if len(parts) > 8 else "GPS",
                }
            except ValueError as exc:
                raise SwarmParseError(f"invalid numeric field: {exc}") from exc
        else:
            # Key=value fallback: id=UAV-1 lat=18.5 lon=72.8 ...
            data = {}
            for tok in text.split():
                if "=" in tok:
                    k, v = tok.split("=", 1)
                    data[k.strip()] = v.strip()
            if not data:
                raise SwarmParseError("unrecognized MAVLink/SwarmOS frame format")
    else:
        raise SwarmParseError("unsupported telemetry input type")

    drone_id = str(data.get("drone_id") or data.get("id") or data.get("sysid") or "").strip()
    if not drone_id:
        raise SwarmParseError("missing drone_id")
    try:
        lat = float(data["lat"])
        lon = float(data["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise SwarmParseError("missing or invalid lat/lon") from exc
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise SwarmParseError("lat/lon out of bounds")

    jam_raw = data.get("link_jammed", data.get("jammed", False))
    if isinstance(jam_raw, str):
        link_jammed = jam_raw.lower() in ("1", "true", "yes", "jammed")
    else:
        link_jammed = bool(jam_raw)

    battery = max(0.0, min(100.0, float(data.get("battery_pct", data.get("battery", 100.0)))))
    alt_m = float(data.get("alt_m", data.get("alt", 120.0)))
    vn = float(data.get("vel_n_mps", data.get("vn", 0.0)))
    ve = float(data.get("vel_e_mps", data.get("ve", 0.0)))
    speed_mps = float(data["speed_mps"]) if data.get("speed_mps") is not None else None
    heading_deg = float(data["heading_deg"]) if data.get("heading_deg") is not None else None
    ts = float(data.get("ts", ts_default))

    return DroneTelemetry(
        drone_id=drone_id,
        lat=lat,
        lon=lon,
        alt_m=alt_m,
        vel_n_mps=vn,
        vel_e_mps=ve,
        battery_pct=battery,
        link_jammed=link_jammed,
        mission_state=str(data.get("mission_state", data.get("state", "PATROL"))).upper(),
        nav_source=str(data.get("nav_source", data.get("nav", "VIO" if link_jammed else "GPS"))).upper(),
        affiliation=str(data.get("affiliation", "UNKNOWN")).upper(),
        swarm_id=str(data.get("swarm_id", "SWARM-01")),
        ts=ts,
        classification=str(data.get("classification", "SECRET")).upper(),
        heading_deg=heading_deg,
        speed_mps=speed_mps,
    )


def telemetry_to_detection(t: DroneTelemetry, sensor_id: str = "mavlink-swarm-1") -> Detection:
    rec = t.to_record(sensor_id=sensor_id)
    from ingestion_service.normalizer import normalize_generic
    return normalize_generic(rec)


def encode_swarm_json(t: DroneTelemetry) -> str:
    return json.dumps({
        "drone_id": t.drone_id,
        "swarm_id": t.swarm_id,
        "lat": round(t.lat, 6),
        "lon": round(t.lon, 6),
        "alt_m": round(t.alt_m, 1),
        "vel_n_mps": round(t.vel_n_mps, 2),
        "vel_e_mps": round(t.vel_e_mps, 2),
        "battery_pct": round(t.battery_pct, 1),
        "link_jammed": t.link_jammed,
        "mission_state": t.mission_state,
        "nav_source": t.nav_source,
        "affiliation": t.affiliation,
        "ts": t.ts,
    })


class MavlinkSwarmIngester:
    """Stateless-plus-health adapter that parses UDP/JSON frames and emits normalized Detections."""

    def __init__(self, on_detection: Callable[[Detection], None], sensor_id: str = "mavlink-swarm-1",
                 on_jammed: Optional[Callable[[DroneTelemetry], None]] = None):
        self.on_detection = on_detection
        self.sensor_id = sensor_id
        self.on_jammed = on_jammed
        self.accepted = 0
        self.rejected = 0
        self.last_by_drone: Dict[str, DroneTelemetry] = {}

    def handle_line(self, line: str, addr: Any = None) -> Optional[DroneTelemetry]:
        try:
            telem = parse_mavlink_swarm_frame(line)
        except SwarmParseError:
            self.rejected += 1
            return None
        self.last_by_drone[telem.drone_id] = telem
        det = telemetry_to_detection(telem, sensor_id=self.sensor_id)
        self.on_detection(det)
        self.accepted += 1
        if telem.link_jammed and self.on_jammed is not None:
            self.on_jammed(telem)
        return telem
