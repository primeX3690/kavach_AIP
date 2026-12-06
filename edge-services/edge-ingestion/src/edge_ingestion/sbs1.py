"""ADS-B via SBS-1 / BaseStation CSV (dump1090 port 30003). Merges MSG,1 (callsign), MSG,3 (position), MSG,4 (velocity)."""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, Optional

FT_TO_M, KT_TO_MS = 0.3048, 0.514444


class SbsParser:
    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.state: Dict[str, Dict[str, Any]] = {}

    def feed(self, line: str) -> Optional[Dict[str, Any]]:
        f = line.strip().split(",")
        if len(f) < 16 or f[0] != "MSG":
            return None
        icao = f[4].strip().lower()
        if len(icao) != 6:
            return None
        st = self.state.setdefault(icao, {"icao": icao})
        mt = f[1]
        if mt == "1" and f[10].strip():
            st["callsign"] = f[10].strip()
        elif mt == "4":
            if f[12]: st["gs_mps"] = float(f[12]) * KT_TO_MS
            if f[13]: st["track"] = float(f[13])
        elif mt == "3":
            try:
                lat, lon = float(f[14]), float(f[15])
            except ValueError:
                return None
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                return None
            if f[11]:
                st["alt_m"] = float(f[11]) * FT_TO_M
            return {"icao": icao, "callsign": st.get("callsign"), "lat": lat, "lon": lon, "alt_m": st.get("alt_m", 0.0),
                    "gs_mps": st.get("gs_mps"), "ts": self.clock()}
        return None
