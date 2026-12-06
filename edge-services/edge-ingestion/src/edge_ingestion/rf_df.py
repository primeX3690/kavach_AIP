"""RF direction finding: locate an emitter from bearings measured by >=2 stations (weighted least squares)."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from kavach_shared.geo import from_local_m, to_local_m


@dataclass
class DFReport:
    station_id: str
    lat: float
    lon: float
    bearing_deg: float          # true north, clockwise
    sigma_deg: float
    freq_hz: float
    ts: float


def locate(reports: List[DFReport], min_cross_deg: float = 10.0) -> Optional[Tuple[float, float, float]]:
    """Return (lat, lon, sigma_m) or None if geometry is degenerate (near-parallel bearings, <2 stations)."""
    if len({r.station_id for r in reports}) < 2:
        return None
    lat0 = sum(r.lat for r in reports) / len(reports)
    lon0 = sum(r.lon for r in reports) / len(reports)
    a11 = a12 = a22 = b1 = b2 = 0.0
    dirs = []
    for r in reports:
        n, e = to_local_m(lat0, lon0, r.lat, r.lon)
        th = math.radians(r.bearing_deg)
        dn, de = math.cos(th), math.sin(th)
        w = 1.0 / max(math.radians(r.sigma_deg), 1e-4) ** 2
        # distance of point p from the bearing line: (p - s) . normal ; normal = (-de, dn) in (n,e) ordering -> (de, -dn)
        nn, ne = de, -dn
        a11 += w * nn * nn; a12 += w * nn * ne; a22 += w * ne * ne
        c = nn * n + ne * e
        b1 += w * nn * c; b2 += w * ne * c
        dirs.append((dn, de))
    det = a11 * a22 - a12 * a12
    # geometry check: largest angle between any two bearing directions
    best = 0.0
    for i in range(len(dirs)):
        for j in range(i + 1, len(dirs)):
            cross = abs(dirs[i][0] * dirs[j][1] - dirs[i][1] * dirs[j][0])
            best = max(best, math.degrees(math.asin(min(1.0, cross))))
    if best < min_cross_deg or abs(det) < 1e-18:
        return None
    pn = (a22 * b1 - a12 * b2) / det
    pe = (-a12 * b1 + a11 * b2) / det
    # position uncertainty from covariance = inv(A) scaled by range^2 (bearing error -> cross-range error)
    ranges = [math.hypot(pn - to_local_m(lat0, lon0, r.lat, r.lon)[0], pe - to_local_m(lat0, lon0, r.lat, r.lon)[1]) for r in reports]
    sig = math.sqrt(sum((rg * math.radians(r.sigma_deg)) ** 2 for rg, r in zip(ranges, reports)) / len(reports)) / max(math.sin(math.radians(best)), 0.2)
    lat, lon = from_local_m(lat0, lon0, pn, pe)
    return lat, lon, sig


class RFCorrelator:
    """Group DF reports of the same frequency from different stations within a time window and emit a fix."""

    def __init__(self, freq_tol_hz: float = 5_000.0, window_s: float = 5.0):
        self.freq_tol, self.window = freq_tol_hz, window_s
        self.buf: List[DFReport] = []

    def add(self, r: DFReport) -> Optional[Tuple[float, float, float, float]]:
        self.buf = [x for x in self.buf if r.ts - x.ts <= self.window]
        self.buf = [x for x in self.buf if not (x.station_id == r.station_id and abs(x.freq_hz - r.freq_hz) <= self.freq_tol)]
        self.buf.append(r)
        group = [x for x in self.buf if abs(x.freq_hz - r.freq_hz) <= self.freq_tol]
        fix = locate(group)
        return None if fix is None else (fix[0], fix[1], fix[2], sum(x.freq_hz for x in group) / len(group))
