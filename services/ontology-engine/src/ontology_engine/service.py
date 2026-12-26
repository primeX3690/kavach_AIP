from __future__ import annotations

from typing import Any, Optional

from kavach_shared.audit import AuditLog
from kavach_shared.bus import Bus
from kavach_shared.geo import haversine_m
from kavach_shared.schemas import Entity, Event, Relationship, Topics, Track

from .graph_store import GraphStore, InMemoryGraph
from .resolver import EntityResolver

KIND_BY_DOMAIN = {
    "AIR": "AIRCRAFT",
    "SEA": "VESSEL",
    "LAND": "GROUND_OBJECT",
    "ORBITAL_SATELLITE": "OrbitalAsset",
    "BALLISTIC_MISSILE": "MissileTrack",
    "HIGH_ALTITUDE_TELEMETRY": "HighAltitudeAsset",
}


class OntologyService:
    """fusion.track.updated -> entity upsert, relationships, rule-based events on ontology.event."""

    def __init__(self, bus: Bus, graph: Optional[GraphStore] = None, audit: Optional[AuditLog] = None,
                 proximity_m: float = 2000.0):
        self.bus, self.graph = bus, graph or InMemoryGraph()
        self.resolver, self.audit, self.proximity_m = EntityResolver(self.graph), audit, proximity_m
        self._announced = set()      # (entity, event type) de-dup for alerts

    def start(self) -> None:
        self.bus.subscribe(Topics.TRACK_UPDATED, self.on_track)
        self.bus.subscribe(Topics.TRACK_LOST, self.on_lost)

    def on_track(self, subject: str, msg: Any) -> None:
        t = Track.from_dict(msg)   # from_dict ignores unknown keys (fusion_ms, raw, innovation_m)
        eid = self.resolver.resolve(t)
        known = self.graph.get_entity(eid) is not None
        self.graph.upsert_entity(Entity(
            entity_id=eid, kind=KIND_BY_DOMAIN.get(t.domain, "OBJECT") if t.cls == "UNKNOWN" else t.cls,
            label=t.identifiers.get("callsign") or t.identifiers.get("mmsi") or t.track_id,
            attrs={"lat": t.lat, "lon": t.lon, "status": t.status, "confidence": t.confidence,
                   "track_id": t.track_id, "last_ts": t.last_ts, "domain": t.domain},
            identifiers=dict(t.identifiers), classification=t.classification))
        for s in t.sensors:
            self.graph.upsert_entity(Entity(entity_id="S-" + s, kind="SENSOR", label=s))
            self.graph.add_relationship(Relationship(src=eid, dst="S-" + s, type="OBSERVED_BY"))
        # Legacy ballistic missile & satellite canonical linking
        ls_id = t.identifiers.get("launch_site_id")
        if ls_id:
            ls_node_id = f"LS-{ls_id}"
            self.graph.upsert_entity(Entity(
                entity_id=ls_node_id, kind="LaunchSite", label=str(ls_id),
                attrs={"domain": "LAND"}, identifiers={"launch_site_id": str(ls_id)},
                classification=t.classification,
            ))
            self.graph.add_relationship(Relationship(src=eid, dst=ls_node_id, type="LAUNCHED_FROM"))
        self.bus.publish(Topics.ENTITY_UPDATED, {"entity_id": eid, "track_id": t.track_id})

        if t.status == "CONFIRMED" and (eid, "NEW_CONFIRMED") not in self._announced:
            self._announced.add((eid, "NEW_CONFIRMED"))
            self._emit(Event("NEW_CONFIRMED_TRACK", "INFO", f"{t.cls} confirmed by {len(t.sensors)} sensor(s)",
                             [eid], origin_ingest_ts=t.origin_ingest_ts))
        for other in self.graph.near(t.lat, t.lon, self.proximity_m, exclude=eid):
            if other.kind == "SENSOR":
                continue
            self.graph.add_relationship(Relationship(src=eid, dst=other.entity_id, type="NEAR",
                                                     attrs={"m": round(haversine_m(t.lat, t.lon, other.attrs["lat"], other.attrs["lon"]))}))
            key = (min(eid, other.entity_id) + "|" + max(eid, other.entity_id), "PROXIMITY")
            if key not in self._announced and t.status == "CONFIRMED":
                self._announced.add(key)
                self._emit(Event("PROXIMITY", "WARN", f"{eid} within {int(self.proximity_m)} m of {other.entity_id}",
                                 [eid, other.entity_id], origin_ingest_ts=t.origin_ingest_ts))

    def on_lost(self, subject: str, msg: Any) -> None:
        eid = self.resolver.track_to_entity.get(msg["track_id"])
        if eid:
            self._emit(Event("TRACK_LOST", "INFO", f"{eid} lost", [eid], origin_ingest_ts=msg.get("origin_ingest_ts", 0.0)))

    def _emit(self, ev: Event) -> None:
        if self.audit:
            self.audit.record("ontology-engine", "EMIT_EVENT", ev.event_id, "OK", {"type": ev.type})
        self.bus.publish(Topics.EVENT, ev.to_dict())
