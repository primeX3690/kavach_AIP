"""Unified SwarmOS ingestion bridge.

Ingests live or simulated drone swarm telemetry and threat detections into
the Kavach ingestion pipeline, Ontology Graph, and COP map.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from kavach_shared.bus import Bus
from kavach_shared.schemas import Entity, Event, Relationship, Topics

from .normalizer import normalize_generic


class SwarmOSBridge:
    """Adapter bridging SwarmOS JSON/MAVLink telemetry into Ontology + COP."""

    def __init__(self, bus: Bus, ingest=None, graph=None, sensor_id: str = "swarmos-bridge"):
        self.bus = bus
        self.ingest = ingest
        self.graph = graph
        self.sensor_id = sensor_id
        self.drones: Dict[str, Dict[str, Any]] = {}

    def ingest_telemetry(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        ts = float(payload.get("ts", time.time()))
        drone_id = str(payload.get("drone_id") or payload.get("id") or "SWARM-UAV-0")
        lat = float(payload["lat"])
        lon = float(payload["lon"])
        alt_m = float(payload.get("alt_m", 120.0))
        battery = float(payload.get("battery_pct", 100.0))
        link_jammed = bool(payload.get("link_jammed", False))
        mission = str(payload.get("mission_state", "PATROL")).upper()
        affiliation = str(payload.get("affiliation", "FRIEND")).upper()
        swarm_id = str(payload.get("swarm_id", "SWARM-01"))
        nav_source = str(payload.get("nav_source", "VIO" if link_jammed else "GPS")).upper()

        rec = {
            "sensor_id": self.sensor_id,
            "domain": "AIR",
            "ts": ts,
            "lat": lat,
            "lon": lon,
            "alt_m": alt_m,
            "vel_n_mps": float(payload.get("vel_n_mps", 0.0)),
            "vel_e_mps": float(payload.get("vel_e_mps", 0.0)),
            "cls": "UAV_DRONE",
            "confidence": 0.94 if not link_jammed else 0.72,
            "pos_sigma_m": 25.0 if link_jammed else 8.0,
            "classification": str(payload.get("classification", "SECRET")).upper(),
            "identifiers": {
                "drone_id": drone_id,
                "callsign": drone_id,
                "swarm_id": swarm_id,
                "affiliation": affiliation,
                "mission_state": mission,
                "nav_source": nav_source,
                "battery_pct": f"{battery:.1f}",
                "link_jammed": "true" if link_jammed else "false",
            },
        }
        self.drones[drone_id] = rec
        if self.ingest is not None:
            self.ingest.submit(normalize_generic, rec)

        if self.graph is not None:
            self.graph.upsert_entity(Entity(
                entity_id=f"SWARM-{drone_id}",
                kind="UAV_DRONE",
                label=drone_id,
                attrs={
                    "lat": lat, "lon": lon, "alt_m": alt_m, "battery_pct": battery,
                    "link_jammed": link_jammed, "mission_state": mission,
                    "affiliation": affiliation, "swarm_id": swarm_id, "domain": "AIR",
                    "last_ts": ts, "nav_source": nav_source,
                },
                identifiers={"drone_id": drone_id, "swarm_id": swarm_id},
                classification=rec["classification"],
            ))
            self.graph.upsert_entity(Entity(entity_id=f"ORG-{swarm_id}", kind="ORGANIZATION", label=swarm_id))
            self.graph.add_relationship(Relationship(src=f"SWARM-{drone_id}", dst=f"ORG-{swarm_id}", type="MEMBER_OF", ts=ts))

        if link_jammed:
            ev = Event(
                type="DRONE_LINK_JAMMED",
                severity="CRITICAL",
                summary=f"SwarmOS drone {drone_id} link jammed; switched to {nav_source}",
                entity_ids=[f"SWARM-{drone_id}"],
                ts=ts,
                details={"lat": lat, "lon": lon, "drone_id": drone_id, "nav_source": nav_source},
            )
            self.bus.publish(Topics.EVENT, ev.to_dict())

        threat = payload.get("threat_detection")
        if isinstance(threat, dict):
            ev = Event(
                type="SWARM_THREAT_DETECTION",
                severity=str(threat.get("severity", "WARN")).upper(),
                summary=str(threat.get("summary", f"{drone_id} detected {threat.get('cls', 'CONTACT')}")),
                entity_ids=[f"SWARM-{drone_id}"],
                ts=ts,
                details={"lat": threat.get("lat", lat), "lon": threat.get("lon", lon), "drone_id": drone_id, **threat},
            )
            self.bus.publish(Topics.EVENT, ev.to_dict())

        return rec

    def ingest_batch(self, items: List[Dict[str, Any]]) -> int:
        for item in items:
            self.ingest_telemetry(item)
        return len(items)
