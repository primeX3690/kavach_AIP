"""Pinhole camera on a UAV -> ground position of a pixel (flat-earth, NED). Heading/pitch/altitude from telemetry."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple

from kavach_shared.geo import from_local_m


@dataclass
class Camera:
    width: int
    height: int
    hfov_deg: float
    vfov_deg: float


@dataclass
class CameraPose:
    lat: float
    lon: float
    alt_m: float                  # above ground/sea level at target
    heading_deg: float            # true north, clockwise
    pitch_deg: float              # below horizon: 0 = horizon, 90 = straight down
    platform_err_m: float = 5.0   # GPS error


def pixel_to_ground(cam: Camera, pose: CameraPose, px: float, py: float) -> Optional[Tuple[float, float, float, float]]:
    """Return (lat, lon, slant_range_m, sigma_m) or None if the ray does not hit the ground."""
    fx = (cam.width / 2) / math.tan(math.radians(cam.hfov_deg) / 2)
    fy = (cam.height / 2) / math.tan(math.radians(cam.vfov_deg) / 2)
    xr, yd = (px - cam.width / 2) / fx, (py - cam.height / 2) / fy       # right / down tangent offsets
    th, psi = math.radians(pose.pitch_deg), math.radians(pose.heading_deg)
    # camera axes in NED for heading 0: forward=(cos th, 0, sin th); right=(0,1,0); down=(-sin th, 0, cos th)
    n = math.cos(th) * 1.0 + (-math.sin(th)) * yd
    e = xr
    d = math.sin(th) * 1.0 + math.cos(th) * yd
    if d <= 0.02:
        return None                                                      # at/above the horizon
    n, e = n * math.cos(psi) - e * math.sin(psi), n * math.sin(psi) + e * math.cos(psi)
    t = pose.alt_m / d
    north, east = n * t, e * t
    rng = t * math.sqrt(n * n + e * e + d * d)
    gsd = rng / fx
    sigma = math.hypot(2 * gsd, rng * math.radians(2.0) * 0.5, pose.platform_err_m)
    lat, lon = from_local_m(pose.lat, pose.lon, north, east)
    return lat, lon, rng, sigma
