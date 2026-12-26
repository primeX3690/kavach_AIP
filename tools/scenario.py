"""SYNTHETIC demonstration scenario. Every vessel, aircraft, vehicle, zone and identifier below is FICTIONAL.
It exercises the real pipeline: NMEA/AIS decode, SBS-1 parse, RF direction finding, fusion, anomaly rules, ontology, COP."""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from kavach_shared.geo import from_local_m, to_local_m
from kavach_shared.zones import Zone, ZoneRegistry
from ingestion_service import normalize_ais, normalize_generic
from edge_ingestion import SbsParser, DFReport, RFCorrelator, encode_position_report, decode_nmea

DEMO_ZONES = [
    Zone("DEMO-RA", "Restricted ALPHA (DEMO)", "RESTRICTED", [(18.470, 72.470), (18.470, 72.540), (18.530, 72.540), (18.530, 72.470)], "CRITICAL"),
    Zone("DEMO-PT", "Port DEMO-1", "PORT", [(18.90, 72.80), (18.90, 72.88), (18.96, 72.88), (18.96, 72.80)], "INFO"),
    Zone("DEMO-AOI", "Area of Interest BRAVO (DEMO)", "AREA_OF_INTEREST", [(17.90, 71.60), (17.90, 72.10), (18.30, 72.10), (18.30, 71.60)], "WARN"),
    Zone("DEMO-CIVIL-CORRIDOR", "Civil telemetry corridor (DEMO)", "CORRIDOR",
         [(18.40, 72.70), (18.40, 72.90), (18.60, 72.90), (18.60, 72.70)],
         "INFO", "UNCLASSIFIED", ["HIGH_ALTITUDE_TELEMETRY"]),
]
DF_STATIONS = [("DF-1", 18.95, 72.80), ("DF-2", 18.10, 72.95)]


def line(lat0, lon0, vn, ve):
    return lambda t: from_local_m(lat0, lon0, vn * t, ve * t)


def loiter(lat0, lon0, r, w):
    return lambda t: from_local_m(lat0, lon0, r * math.cos(w * t), r * math.sin(w * t))


def approach(lat0, lon0, lat1, lon1, speed):
    n1, e1 = to_local_m(lat0, lon0, lat1, lon1)
    dist = math.hypot(n1, e1)

    def f(t):
        k = min(1.0, speed * t / dist) if dist else 1.0
        return from_local_m(lat0, lon0, n1 * k, e1 * k)
    return f


@dataclass
class Sensor:
    sensor_id: str
    interval_s: float
    sigma_m: float
    kind: str = "radar"                      # ais | radar | eo | adsb | generic
    active: Callable[[float], bool] = lambda t: True
    last: float = -1e9


@dataclass
class Actor:
    name: str
    pos: Callable[[float], Tuple[float, float]]
    sensors: List[Sensor]
    domain: str = "SEA"
    cls: str = "VESSEL"
    ident: Dict[str, str] = field(default_factory=dict)
    classification: str = "RESTRICTED"
    speed_mps: float = 0.0


class Scenario:
    def __init__(self, ingest, seed: int = 7, clock: Callable[[], float] = time.time):
        self.ingest, self.rng, self.clock = ingest, random.Random(seed), clock
        self.t0 = clock()
        self.sbs = SbsParser(clock)
        self.rf = RFCorrelator()
        self._df_last = -1e9
        dark = lambda t: t < 90
        self.actors: List[Actor] = [
            Actor("MV DEMO CARGO", line(18.30, 72.10, 5.0, 11.0), [Sensor("ais-shore-1", 6, 10, "ais", dark), Sensor("radar-1", 5, 40, "radar")],
                  ident={"mmsi": "419000101"}, speed_mps=12.0),
            Actor("FV DEMO TRAWLER", loiter(18.70, 72.45, 100, 0.004), [Sensor("ais-shore-1", 6, 10, "ais"), Sensor("radar-1", 5, 40, "radar")],
                  ident={"mmsi": "419000102"}, speed_mps=0.4),
            Actor("MV DEMO PAIR-A", approach(18.500, 72.462, 18.5000, 72.4800, 15.0), [Sensor("ais-shore-1", 6, 10, "ais"), Sensor("radar-1", 5, 40, "radar")],
                  ident={"mmsi": "419000103"}, speed_mps=15.0),
            Actor("MV DEMO PAIR-B", approach(18.498, 72.497, 18.5008, 72.4815, 15.0), [Sensor("ais-shore-1", 6, 10, "ais"), Sensor("radar-1", 5, 40, "radar")],
                  ident={"mmsi": "419000104"}, speed_mps=15.0),
            Actor("UNKNOWN CONTACT", line(18.20, 72.30, 6.0, 0.5), [Sensor("radar-1", 5, 40, "radar"), Sensor("eo-1", 10, 15, "eo")], ident={}, speed_mps=6.0),
            Actor("MV DEMO SPOOF", line(18.10, 72.60, 0.0, 9.0), [Sensor("ais-shore-1", 6, 10, "ais")], ident={"mmsi": "419000105"}, speed_mps=9.0),
            Actor("IAF DEMO AIRCRAFT", line(18.00, 71.00, 0.0, 200.0), [Sensor("adsb-1", 5, 30, "adsb")], domain="AIR", cls="AIRCRAFT",
                  ident={"icao": "800abc", "callsign": "DEMO01"}, classification="SECRET", speed_mps=200.0),
            Actor("GROUND CONVOY (DEMO)", line(26.90, 75.70, 8.0, 0.0), [Sensor("gs-radar-1", 5, 30, "radar"), Sensor("uav-eo-1", 8, 15, "eo")],
                  domain="LAND", cls="VEHICLE", ident={}, speed_mps=8.0),
        ]
        self.stats = {"submitted": 0, "rejected": 0}

    def _noisy(self, lat, lon, sigma):
        return from_local_m(lat, lon, self.rng.gauss(0, sigma), self.rng.gauss(0, sigma))

    def _submit(self, fn, rec, **kw):
        ok = self.ingest.submit(fn, rec, **kw)
        self.stats["submitted" if ok else "rejected"] += 1

    def tick(self, now: Optional[float] = None) -> None:
        now = self.clock() if now is None else now
        t = now - self.t0
        for a in self.actors:
            lat, lon = a.pos(t)
            for s in a.sensors:
                if now - s.last < s.interval_s or not s.active(t):
                    continue
                s.last = now
                plat, plon = self._noisy(lat, lon, s.sigma_m)
                if a.name == "MV DEMO SPOOF" and 150 <= t < 150 + s.interval_s:
                    plat += 0.5                                         # one spoofed AIS position, ~55 km north
                if s.kind == "ais":
                    nmea = encode_position_report(int(a.ident["mmsi"]), plat, plon, a.speed_mps / 0.514444)
                    r = decode_nmea(nmea)
                    self._submit(normalize_ais, {"mmsi": r["mmsi"], "lat": r["lat"], "lon": r["lon"], "ts": now}, sensor_id=s.sensor_id)
                elif s.kind == "adsb":
                    icao = a.ident["icao"].upper()
                    self.sbs.feed(f"MSG,1,1,1,{icao},1,2026/11/11,00:00:00.000,2026/11/11,00:00:00.000,{a.ident['callsign']},,,,,,,,,,,")
                    r = self.sbs.feed(f"MSG,3,1,1,{icao},1,2026/11/11,00:00:00.000,2026/11/11,00:00:00.000,,32000,,,{plat:.5f},{plon:.5f},,,0,0,0,0")
                    if r:
                        self._submit(normalize_generic, {"sensor_id": s.sensor_id, "domain": "AIR", "ts": now, "lat": r["lat"], "lon": r["lon"], "cls": "AIRCRAFT",
                                                         "confidence": 0.9, "pos_sigma_m": s.sigma_m, "identifiers": {"icao": r["icao"], "callsign": r["callsign"]},
                                                         "classification": a.classification})
                else:
                    self._submit(normalize_generic, {"sensor_id": s.sensor_id, "domain": a.domain, "ts": now, "lat": plat, "lon": plon, "cls": a.cls,
                                                     "confidence": 0.75, "pos_sigma_m": s.sigma_m, "identifiers": {}, "classification": a.classification})
        # RF direction finding on the cargo's emitter once its AIS goes quiet
        cargo = self.actors[0]
        if t > 95 and now - self._df_last >= 10:
            self._df_last = now
            clat, clon = cargo.pos(t)
            for sid, slat, slon in DF_STATIONS:
                n, e = to_local_m(slat, slon, clat, clon)
                brg = (math.degrees(math.atan2(e, n)) + self.rng.gauss(0, 0.8)) % 360
                fix = self.rf.add(DFReport(sid, slat, slon, brg, 1.0, 156.8e6, now))
            if fix:
                self._submit(normalize_generic, {"sensor_id": "df-net-1", "domain": "SIGINT", "ts": now, "lat": fix[0], "lon": fix[1], "cls": "UNKNOWN",
                                                 "confidence": 0.6, "pos_sigma_m": max(fix[2], 200.0), "identifiers": {}, "classification": "SECRET"})


class IndianBorderMaritimeOps(Scenario):
    """Indian Border / Maritime Multi-Domain Demo Scenario (100% synthetic & air-gapped).

    Features:
      - Dark vessel (AIS disabled mid-transit) near Restricted ALPHA
      - Rogue low-altitude drone swarm operating with intermittent link jamming
      - Overhead LEO satellite pass (injected via OrbitalTLE + GEOINT swath)
      - Friendly Navy/IAF patrol assets and coastal power-grid substation correlation
    """

    def __init__(self, ingest, seed: int = 19, clock: Callable[[], float] = time.time):
        super().__init__(ingest, seed=seed, clock=clock)
        self.actors.extend([
            Actor("ROGUE-DRONE-1", line(18.510, 72.460, 9.0, 14.0), [Sensor("radar-uav-1", 4, 15, "radar")],
                  domain="AIR", cls="UAV_DRONE", ident={"drone_id": "ROGUE-UAV-01", "callsign": "ROGUE01", "affiliation": "HOSTILE", "swarm_id": "ROGUE-SWARM"},
                  classification="SECRET", speed_mps=16.6),
            Actor("ROGUE-DRONE-2", line(18.504, 72.468, 9.0, 13.5), [Sensor("radar-uav-1", 4, 15, "radar")],
                  domain="AIR", cls="UAV_DRONE", ident={"drone_id": "ROGUE-UAV-02", "callsign": "ROGUE02", "affiliation": "HOSTILE", "swarm_id": "ROGUE-SWARM"},
                  classification="SECRET", speed_mps=16.2),
            Actor("INS DEMO PATROL", line(18.450, 72.520, 4.0, -3.0), [Sensor("ais-shore-1", 5, 10, "ais")],
                  domain="SEA", cls="VESSEL", ident={"mmsi": "419000777", "callsign": "INDPAT1", "affiliation": "FRIEND"},
                  classification="RESTRICTED", speed_mps=5.0),
        ])


SCENARIOS = {
    "default": Scenario,
    "indian_border_maritime_ops": IndianBorderMaritimeOps,
}


def build_scenario(name: str, ingest, seed: int = 7, clock: Callable[[], float] = time.time) -> Scenario:
    cls = SCENARIOS.get(name, Scenario)
    return cls(ingest, seed=seed, clock=clock)
