"""Unified Grid-OS ingestion bridge.

Ingests critical power-grid substation telemetry and outage/cyber-physical alerts
directly into the Kavach Ontology Graph and COP event stream.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

from kavach_shared.bus import Bus
from kavach_shared.schemas import Entity, Event, Relationship, Topics


class GridOSBridge:
    """Adapter bridging Grid-OS substation alerts into Ontology + COP."""

    def __init__(self, bus: Bus, graph=None, source_id: str = "grid-os"):
        self.bus = bus
        self.graph = graph
        self.source_id = source_id
        self.substations: Dict[str, Dict[str, Any]] = {}

    def ingest_substation_alert(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        ts = float(payload.get("ts", time.time()))
        sub_id = str(payload.get("substation_id") or payload.get("id") or "SUB-UNKNOWN")
        name = str(payload.get("name", sub_id))
        lat = float(payload.get("lat", 0.0))
        lon = float(payload.get("lon", 0.0))
        severity = str(payload.get("severity", "WARN")).upper()
        if severity not in ("INFO", "WARN", "CRITICAL"):
            severity = "WARN"
        alert_type = str(payload.get("alert_type", "GRID_SUB_ALERT")).upper()
        voltage_kv = float(payload.get("voltage_kv", 220.0))
        load_pct = float(payload.get("load_pct", 0.0))
        freq_hz = float(payload.get("frequency_hz", 50.0))
        status = str(payload.get("status", "DEGRADED")).upper()
        summary = str(payload.get("summary") or f"Substation {name} ({sub_id}): {status} at {load_pct:.0f}% load, {freq_hz:.2f} Hz")

        eid = f"FAC-GRID-{sub_id}"
        rec = {
            "entity_id": eid,
            "substation_id": sub_id,
            "name": name,
            "lat": lat,
            "lon": lon,
            "voltage_kv": voltage_kv,
            "load_pct": load_pct,
            "frequency_hz": freq_hz,
            "status": status,
            "severity": severity,
            "alert_type": alert_type,
            "ts": ts,
            "source": self.source_id,
        }
        self.substations[sub_id] = rec

        if self.graph is not None:
            self.graph.upsert_entity(Entity(
                entity_id=eid,
                kind="FACILITY",
                label=name,
                attrs={
                    "facility_type": "POWER_SUBSTATION",
                    "lat": lat, "lon": lon, "voltage_kv": voltage_kv,
                    "load_pct": load_pct, "frequency_hz": freq_hz,
                    "status": status, "last_ts": ts, "domain": "CYBER",
                    "source": self.source_id,
                },
                identifiers={"substation_id": sub_id},
                classification=str(payload.get("classification", "RESTRICTED")).upper(),
            ))
            # Correlate geographically close entities (e.g. drone/ground event/vessel)
            if lat != 0.0 or lon != 0.0:
                for other in self.graph.near(lat, lon, 15000.0, exclude=eid):
                    if other.kind != "SENSOR":
                        self.graph.add_relationship(Relationship(
                            src=eid, dst=other.entity_id, type="NEAR_INFRASTRUCTURE",
                            attrs={"substation_id": sub_id}, ts=ts,
                        ))

        ev = Event(
            type=alert_type,
            severity=severity,
            summary=summary,
            entity_ids=[eid],
            ts=ts,
            details={
                "substation_id": sub_id, "lat": lat, "lon": lon,
                "voltage_kv": voltage_kv, "load_pct": load_pct,
                "frequency_hz": freq_hz, "status": status,
            },
        )
        self.bus.publish(Topics.EVENT, ev.to_dict())
        return ev.to_dict()

    def ingest_batch(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [self.ingest_substation_alert(item) for item in items]
