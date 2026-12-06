"""Geofences and corridors (planar math in a local frame; fine for regional scale)."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .geo import to_local_m

LatLon = Tuple[float, float]


def point_in_polygon(lat: float, lon: float, poly: Sequence[LatLon]) -> bool:
    """Ray casting; polygon as [(lat, lon), ...] (auto-closed)."""
    inside, n = False, len(poly)
    for i in range(n):
        y1, x1 = poly[i]
        y2, x2 = poly[(i + 1) % n]
        if (y1 > lat) != (y2 > lat):
            xi = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lon < xi:
                inside = not inside
    return inside


def distance_to_polyline_m(lat: float, lon: float, line: Sequence[LatLon]) -> float:
    """Shortest distance from point to a polyline, metres."""
    best = float("inf")
    for (la1, lo1), (la2, lo2) in zip(line[:-1], line[1:]):
        ax, ay = to_local_m(lat, lon, la1, lo1)[1], to_local_m(lat, lon, la1, lo1)[0]
        bx, by = to_local_m(lat, lon, la2, lo2)[1], to_local_m(lat, lon, la2, lo2)[0]
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        t = 0.0 if seg2 == 0 else max(0.0, min(1.0, (-ax * dx - ay * dy) / seg2))
        px, py = ax + t * dx, ay + t * dy
        best = min(best, math.hypot(px, py))
    return best


@dataclass
class Zone:
    zone_id: str
    name: str
    kind: str                      # RESTRICTED | PORT | EEZ | CORRIDOR | AREA_OF_INTEREST
    polygon: List[LatLon]
    severity: str = "WARN"         # alert severity on breach
    classification: str = "RESTRICTED"
    applies_to: Optional[List[str]] = None     # domains; None = all

    def contains(self, lat: float, lon: float) -> bool:
        return point_in_polygon(lat, lon, self.polygon)

    def to_dict(self) -> Dict:
        return {"zone_id": self.zone_id, "name": self.name, "kind": self.kind, "polygon": [list(p) for p in self.polygon],
                "severity": self.severity, "classification": self.classification, "applies_to": self.applies_to}


class ZoneRegistry:
    def __init__(self, zones: Optional[Sequence[Zone]] = None):
        self.zones: Dict[str, Zone] = {z.zone_id: z for z in (zones or [])}

    def add(self, z: Zone) -> None:
        self.zones[z.zone_id] = z

    def containing(self, lat: float, lon: float, domain: Optional[str] = None) -> List[Zone]:
        return [z for z in self.zones.values()
                if z.contains(lat, lon) and (z.applies_to is None or domain is None or domain in z.applies_to)]

    def by_name(self, text: str) -> Optional[Zone]:
        t = text.lower()
        for z in self.zones.values():
            if z.name.lower() in t or z.zone_id.lower() == t:
                return z
        return None
