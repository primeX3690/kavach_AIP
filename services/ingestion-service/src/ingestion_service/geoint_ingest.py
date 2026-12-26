"""Geospatial & Satellite Intelligence (GEOINT) ingestion module.

Connects orbital TLE satellite positions with swath coverage footprint polygons
and SAR/Optical change-detection GeoJSON events into the Ontology Graph and COP.
"""
from __future__ import annotations

import math
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from kavach_shared.geo import from_local_m
from kavach_shared.schemas import Entity, Event, Relationship, Topics


def build_swath_polygon(lat: float, lon: float, swath_km: float = 180.0, sides: int = 8) -> List[List[float]]:
    """Build an approximate ground-footprint polygon [[lat, lon], ...] centered at (lat, lon)."""
    r_m = (swath_km * 1000.0) / 2.0
    pts: List[List[float]] = []
    for i in range(sides):
        ang = 2.0 * math.pi * i / sides
        plat, plon = from_local_m(lat, lon, r_m * math.cos(ang), r_m * math.sin(ang))
        pts.append([round(plat, 5), round(plon, 5)])
    return pts


def sar_optical_demo_events(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Deterministic fictional SAR/Optical change-detection GeoJSON features for air-gapped demos."""
    ts = time.time() if now is None else float(now)
    return [
        {
            "type": "Feature",
            "id": "GEOINT-CHG-001",
            "geometry": {"type": "Point", "coordinates": [72.495, 18.502]},
            "properties": {
                "category": "NEW_PORT_BERTHING",
                "sensor": "SAR-DEMO-1",
                "confidence": 0.87,
                "severity": "WARN",
                "summary": "Unscheduled hull signature detected near Restricted ALPHA margin (SAR)",
                "ts": ts,
            },
        },
        {
            "type": "Feature",
            "id": "GEOINT-CHG-002",
            "geometry": {"type": "Point", "coordinates": [71.85, 18.12]},
            "properties": {
                "category": "OIL_SLICK",
                "sensor": "OPTICAL-DEMO-2",
                "confidence": 0.79,
                "severity": "INFO",
                "summary": "Linear surface sheen consistent with bilge discharge or dark transit",
                "ts": ts,
            },
        },
    ]


class GeointIngester:
    """Ingests orbital satellite swaths and SAR/Optical change-detection GeoJSON into Ontology + COP."""

    def __init__(self, bus=None, graph=None):
        self.bus = bus
        self.graph = graph
        self.swaths: Dict[str, Dict[str, Any]] = {}
        self.change_alerts: List[Dict[str, Any]] = []

    def ingest_orbital_positions(self, positions: List[Dict[str, Any]], swath_km: float = 220.0) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for pos in positions:
            tid = str(pos.get("track_id", "SAT-UNKNOWN"))
            lat = float(pos["lat"])
            lon = float(pos["lon"])
            alt_km = float(pos.get("altitude_km", 550.0))
            ts = float(pos.get("last_ts", time.time()))
            poly = build_swath_polygon(lat, lon, swath_km=swath_km)
            swath = {
                "satellite_id": tid,
                "name": (pos.get("identifiers") or {}).get("name", tid),
                "lat": lat,
                "lon": lon,
                "altitude_km": alt_km,
                "swath_km": swath_km,
                "polygon": poly,
                "ts": ts,
            }
            self.swaths[tid] = swath
            out.append(swath)

            if self.graph is not None:
                eid = f"SAT-{tid}"
                self.graph.upsert_entity(Entity(
                    entity_id=eid,
                    kind="SATELLITE",
                    label=swath["name"],
                    attrs={"lat": lat, "lon": lon, "altitude_km": alt_km, "swath_km": swath_km, "domain": "ORBITAL_SATELLITE", "last_ts": ts},
                    identifiers=dict(pos.get("identifiers") or {}),
                    classification="UNCLASSIFIED",
                ))
        return out

    def ingest_change_feature(self, feature: Dict[str, Any]) -> Dict[str, Any]:
        geom = feature.get("geometry") or {}
        coords = geom.get("coordinates") or [0.0, 0.0]
        lon, lat = float(coords[0]), float(coords[1])
        props = feature.get("properties") or {}
        fid = str(feature.get("id") or f"GEOINT-{uuid.uuid4().hex[:8]}")
        ts = float(props.get("ts", time.time()))
        severity = str(props.get("severity", "WARN")).upper()
        category = str(props.get("category", "CHANGE_DETECTION")).upper()
        sensor = str(props.get("sensor", "SAR-OPTICAL"))
        summary = str(props.get("summary") or f"GEOINT {category} detected by {sensor}")

        alert = {
            "id": fid,
            "lat": lat,
            "lon": lon,
            "category": category,
            "sensor": sensor,
            "confidence": float(props.get("confidence", 0.8)),
            "severity": severity,
            "summary": summary,
            "ts": ts,
            "layer": "GEOINT",
        }
        self.change_alerts.append(alert)
        self.change_alerts = self.change_alerts[-200:]

        eid = f"GEOINT-{fid}"
        if self.graph is not None:
            self.graph.upsert_entity(Entity(
                entity_id=eid,
                kind="GEOINT_EVENT",
                label=category,
                attrs={"lat": lat, "lon": lon, "sensor": sensor, "category": category, "domain": "SPACE", "last_ts": ts},
                identifiers={"geoint_id": fid},
                classification="RESTRICTED",
            ))
            for other in self.graph.near(lat, lon, 25000.0, exclude=eid):
                if other.kind != "SENSOR":
                    self.graph.add_relationship(Relationship(
                        src=eid, dst=other.entity_id, type="GEOINT_OBSERVES",
                        attrs={"category": category, "sensor": sensor}, ts=ts,
                    ))

        if self.bus is not None:
            ev = Event(
                type="GEOINT_CHANGE_DETECTED",
                severity=severity,
                summary=summary,
                entity_ids=[eid],
                ts=ts,
                details=alert,
            )
            self.bus.publish(Topics.EVENT, ev.to_dict())
        return alert

    def ingest_demo_changes(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        return [self.ingest_change_feature(f) for f in sar_optical_demo_events(now)]
