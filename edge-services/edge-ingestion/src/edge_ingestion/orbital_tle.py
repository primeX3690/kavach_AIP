"""Civil Earth-observation satellite positions from TLEs.

Uses python-sgp4 when installed and a two-body Keplerian fallback otherwise.
The bundled TLE is fictional and exists only to exercise offline demonstrations.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.error import URLError
from urllib.request import urlopen

EARTH_MU_KM3_S2 = 398600.4418
EARTH_OMEGA_RAD_S = 7.2921151467e-5
WGS84_A_KM = 6378.137
WGS84_E2 = 6.69437999014e-3
CELESTRAK_RESOURCE_URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=resource&FORMAT=tle"
_SAMPLE_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                            "data", "demo_resource.tle")


class TLEError(ValueError):
    """Malformed or unusable two-line element data."""


@dataclass(frozen=True)
class TLE:
    name: str
    line1: str
    line2: str

    @property
    def norad_id(self) -> str:
        return self.line1[2:7].strip()


def _checksum(line: str) -> bool:
    if len(line) != 69 or not line[-1].isdigit():
        return False
    total = sum(int(char) for char in line[:68] if char.isdigit())
    total += line[:68].count("-")
    return total % 10 == int(line[68])


def parse_tles(text: str) -> List[TLE]:
    """Parse named or unnamed TLE records, validating line numbers, IDs and checksums."""
    rows = [line.rstrip("\r\n") for line in text.splitlines() if line.strip()]
    result: List[TLE] = []
    i = 0
    while i < len(rows):
        if rows[i].startswith("1 "):
            name, line1 = rows[i][2:7], rows[i]
            i += 1
        else:
            name = rows[i].strip()
            i += 1
            if i >= len(rows):
                raise TLEError("TLE name has no element lines")
            line1 = rows[i]
            i += 1
        if i >= len(rows):
            raise TLEError("TLE line 1 has no matching line 2")
        line2 = rows[i]
        i += 1
        if not line1.startswith("1 ") or not line2.startswith("2 ") or len(line1) != 69 or len(line2) != 69:
            raise TLEError("TLE element lines must be 69 characters with line numbers 1 and 2")
        if line1[2:7] != line2[2:7]:
            raise TLEError("TLE satellite numbers do not match")
        if not _checksum(line1) or not _checksum(line2):
            raise TLEError("TLE checksum mismatch")
        result.append(TLE(name, line1, line2))
    return result


def load_bundled_tles() -> List[TLE]:
    with open(_SAMPLE_PATH, encoding="ascii") as tle_file:
        return parse_tles(tle_file.read())


def fetch_celestrak_tles(timeout: float = 10.0) -> List[TLE]:
    """Fetch CelesTrak's civil Earth-resources group; never called implicitly."""
    try:
        with urlopen(CELESTRAK_RESOURCE_URL, timeout=timeout) as response:
            payload = response.read().decode("ascii")
    except (URLError, TimeoutError, OSError, UnicodeDecodeError) as exc:
        raise TLEError("CelesTrak fetch failed: %s" % exc) from exc
    return parse_tles(payload)


def _julian_date(when: datetime) -> float:
    timestamp = when.timestamp()
    return timestamp / 86400.0 + 2440587.5


def _gmst_radians(jd: float) -> float:
    days = jd - 2451545.0
    centuries = days / 36525.0
    degrees = 280.46061837 + 360.98564736629 * days + 0.000387933 * centuries ** 2 - centuries ** 3 / 38710000.0
    return math.radians(degrees % 360.0)


def _ecef_to_geodetic(x: float, y: float, z: float) -> Tuple[float, float, float]:
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    for _ in range(8):
        sin_lat = math.sin(lat)
        radius = WGS84_A_KM / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
        lat = math.atan2(z + WGS84_E2 * radius * sin_lat, p)
    sin_lat = math.sin(lat)
    radius = WGS84_A_KM / math.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    if abs(math.cos(lat)) > 1e-8:
        altitude = p / math.cos(lat) - radius
    else:
        altitude = abs(z) / max(abs(math.sin(lat)), 1e-12) - radius * (1.0 - WGS84_E2)
    return math.degrees(lat), (math.degrees(lon) + 540.0) % 360.0 - 180.0, altitude


def _eci_to_position(position: Tuple[float, float, float], jd: float) -> Tuple[float, float, float]:
    theta = _gmst_radians(jd)
    c, s = math.cos(theta), math.sin(theta)
    x, y, z = position
    return _ecef_to_geodetic(c * x + s * y, -s * x + c * y, z)


def _keplerian_eci(tle: TLE, when: datetime) -> Tuple[Tuple[float, float, float], Tuple[float, float, float]]:
    line1, line2 = tle.line1, tle.line2
    try:
        year_short = int(line1[18:20])
        year = 2000 + year_short if year_short < 57 else 1900 + year_short
        epoch_day = float(line1[20:32])
        epoch = datetime(year, 1, 1, tzinfo=timezone.utc).timestamp() + (epoch_day - 1.0) * 86400.0
        inclination = math.radians(float(line2[8:16]))
        raan = math.radians(float(line2[17:25]))
        eccentricity = float("0." + line2[26:33].strip())
        arg_perigee = math.radians(float(line2[34:42]))
        mean_anomaly_0 = math.radians(float(line2[43:51]))
        mean_motion = float(line2[52:63]) * 2.0 * math.pi / 86400.0
    except (ValueError, IndexError) as exc:
        raise TLEError("TLE orbital fields are invalid") from exc
    if not 0 <= eccentricity < 1 or mean_motion <= 0:
        raise TLEError("Keplerian fallback requires an elliptic orbit and positive mean motion")

    semi_major = (EARTH_MU_KM3_S2 / (mean_motion * mean_motion)) ** (1.0 / 3.0)
    mean_anomaly = (mean_anomaly_0 + mean_motion * (when.timestamp() - epoch)) % (2.0 * math.pi)
    eccentric_anomaly = mean_anomaly
    for _ in range(12):
        delta = (eccentric_anomaly - eccentricity * math.sin(eccentric_anomaly) - mean_anomaly)
        correction = delta / (1.0 - eccentricity * math.cos(eccentric_anomaly))
        eccentric_anomaly -= correction
        if abs(correction) < 1e-12:
            break
    cos_e, sin_e = math.cos(eccentric_anomaly), math.sin(eccentric_anomaly)
    root = math.sqrt(1.0 - eccentricity * eccentricity)
    x_orbit, y_orbit = semi_major * (cos_e - eccentricity), semi_major * root * sin_e
    scale = mean_motion / (1.0 - eccentricity * cos_e)
    vx_orbit, vy_orbit = -semi_major * scale * sin_e, semi_major * scale * root * cos_e

    co, so = math.cos(raan), math.sin(raan)
    ci, si = math.cos(inclination), math.sin(inclination)
    cw, sw = math.cos(arg_perigee), math.sin(arg_perigee)
    rotation = (
        (co * cw - so * sw * ci, -co * sw - so * cw * ci, so * si),
        (so * cw + co * sw * ci, -so * sw + co * cw * ci, -co * si),
        (sw * si, cw * si, ci),
    )
    position = tuple(rotation[row][0] * x_orbit + rotation[row][1] * y_orbit for row in range(3))
    velocity = tuple(rotation[row][0] * vx_orbit + rotation[row][1] * vy_orbit for row in range(3))
    return position, velocity


def propagate_tle(tle: TLE, when: Optional[datetime] = None) -> Dict[str, float]:
    """Return one satellite position and scalar speed for a UTC instant."""
    instant = when or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    jd = _julian_date(instant)
    try:
        from sgp4.api import Satrec
        satellite = Satrec.twoline2rv(tle.line1, tle.line2)
        fraction = (jd % 1.0)
        error, position, velocity = satellite.sgp4(math.floor(jd), fraction)
        if error:
            raise TLEError("SGP4 propagation failed with code %d" % error)
        eci = (float(position[0]), float(position[1]), float(position[2]))
        velocity_vector = (float(velocity[0]), float(velocity[1]), float(velocity[2]))
        speed = math.sqrt(sum(component * component for component in velocity_vector))
    except ImportError:
        eci, velocity = _keplerian_eci(tle, instant)
        speed = math.sqrt(sum(component * component for component in velocity))

    lat, lon, altitude_km = _eci_to_position(eci, jd)
    return {"lat": lat, "lon": lon, "altitude_km": altitude_km, "velocity_kms": speed}


class OrbitalTLE:
    """Name-indexed TLE collection with opt-in online refresh and offline sample support."""

    def __init__(self, tles: Optional[Iterable[TLE]] = None):
        entries = list(tles) if tles is not None else load_bundled_tles()
        self.tles: Dict[str, TLE] = {tle.name: tle for tle in entries}
        if not self.tles:
            raise TLEError("no orbital elements supplied")

    @classmethod
    def refresh_online(cls, timeout: float = 10.0) -> "OrbitalTLE":
        return cls(fetch_celestrak_tles(timeout))

    def positions(self, when: Optional[datetime] = None) -> List[Dict[str, object]]:
        ts = (when or datetime.now(timezone.utc)).timestamp()
        results = []
        for tle in self.tles.values():
            position = propagate_tle(tle, when)
            results.append({
                "track_id": "NORAD-" + tle.norad_id,
                "domain": "ORBITAL_SATELLITE",
                "lat": position["lat"],
                "lon": position["lon"],
                "altitude_km": position["altitude_km"],
                "velocity_kms": position["velocity_kms"],
                "cls": "CIVIL_EARTH_OBSERVATION",
                "status": "CONFIRMED",
                "first_ts": ts,
                "last_ts": ts,
                "identifiers": {"norad_id": tle.norad_id, "name": tle.name},
                "classification": "UNCLASSIFIED",
            })
        return results
