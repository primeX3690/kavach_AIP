"""Source-specific records -> canonical Detection. Only OPEN-FORMAT inputs are implemented here
(AIS / ADS-B style JSON); classified feeds plug in through the same normalize_* contract."""
from __future__ import annotations

import math
from typing import Any, Dict

from kavach_shared.schemas import Detection


class ValidationError(ValueError):
    pass


def _velocity_components(speed_mps: Any, course_deg: Any) -> tuple[Optional[float], Optional[float]]:
    speed, course = _finite_number(speed_mps), _finite_number(course_deg)
    if speed is None or course is None or speed < 0:
        return None, None
    radians = math.radians(course % 360.0)
    return speed * math.cos(radians), speed * math.sin(radians)


def _finite_number(value: Any) -> Optional[float]:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _check_pos(lat: Any, lon: Any) -> None:
    for v in (lat, lon):
        if not isinstance(v, (int, float)) or isinstance(v, bool) or math.isnan(v) or math.isinf(v):
            raise ValidationError("non-numeric position")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValidationError("position out of range")


def normalize_ais(rec: Dict[str, Any], sensor_id: str = "ais-feed") -> Detection:
    mmsi = str(rec.get("mmsi", "")).strip()
    if not (mmsi.isdigit() and len(mmsi) == 9):
        raise ValidationError("invalid MMSI")
    _check_pos(rec.get("lat"), rec.get("lon"))
    if "ts" not in rec:
        raise ValidationError("missing ts")
    sog_kn = _finite_number(rec.get("sog_kn"))
    vel_n, vel_e = _velocity_components(sog_kn * 0.514444 if sog_kn is not None else None, rec.get("cog"))
    return Detection(sensor_id=sensor_id, domain="SEA", ts=float(rec["ts"]), lat=float(rec["lat"]), lon=float(rec["lon"]),
                     cls="VESSEL", confidence=0.9, pos_sigma_m=20.0, identifiers={"mmsi": mmsi},
                     classification="UNCLASSIFIED", vel_n_mps=vel_n, vel_e_mps=vel_e)


def normalize_adsb(rec: Dict[str, Any], sensor_id: str = "adsb-feed") -> Detection:
    icao = str(rec.get("icao", "")).strip().lower()
    if len(icao) != 6 or any(c not in "0123456789abcdef" for c in icao):
        raise ValidationError("invalid ICAO24")
    _check_pos(rec.get("lat"), rec.get("lon"))
    if "ts" not in rec:
        raise ValidationError("missing ts")
    ids = {"icao": icao}
    if rec.get("callsign"):
        ids["callsign"] = str(rec["callsign"]).strip()
    vel_n, vel_e = _velocity_components(rec.get("gs_mps"), rec.get("track"))
    return Detection(sensor_id=sensor_id, domain="AIR", ts=float(rec["ts"]), lat=float(rec["lat"]), lon=float(rec["lon"]),
                     alt_m=float(rec.get("alt_m", 0.0)), cls="AIRCRAFT", confidence=0.9, pos_sigma_m=30.0,
                     identifiers=ids, classification="UNCLASSIFIED", vel_n_mps=vel_n, vel_e_mps=vel_e)


def normalize_generic(rec: Dict[str, Any]) -> Detection:
    _check_pos(rec.get("lat"), rec.get("lon"))
    for k in ("sensor_id", "domain", "ts"):
        if k not in rec:
            raise ValidationError(f"missing {k}")
    vel_n, vel_e = _finite_number(rec.get("vel_n_mps")), _finite_number(rec.get("vel_e_mps"))
    if vel_n is None or vel_e is None:
        vel_n, vel_e = _velocity_components(rec.get("gs_mps"), rec.get("track"))
    return Detection(sensor_id=rec["sensor_id"], domain=rec["domain"], ts=float(rec["ts"]), lat=float(rec["lat"]),
                     lon=float(rec["lon"]), cls=rec.get("cls", "UNKNOWN"),
                     confidence=max(0.0, min(1.0, float(rec.get("confidence", 0.5)))),
                     pos_sigma_m=float(rec.get("pos_sigma_m", 50.0)), identifiers=dict(rec.get("identifiers", {})),
                     classification=rec.get("classification", "RESTRICTED"), object_ref=rec.get("object_ref"),
                     vel_n_mps=vel_n, vel_e_mps=vel_e)
