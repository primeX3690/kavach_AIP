"""Governed Semantic Ontology & Deterministic Text-to-SQL Layer.

Maps natural-language commander/operator terms using explicit Concept, Mapping,
Relationship, Metric, and Lineage definitions to SQL/TimescaleDB track and
telemetry tables so queries are deterministic, auditable, and explainable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


@dataclass(frozen=True)
class Concept:
    name: str
    description: str
    synonyms: Tuple[str, ...]
    domain: str
    classification: str = "RESTRICTED"


@dataclass(frozen=True)
class Mapping:
    concept: str
    table: str
    columns: Tuple[str, ...]
    filter_sql: Optional[str] = None


@dataclass(frozen=True)
class SemanticRelationship:
    src_concept: str
    dst_concept: str
    rel_type: str
    join_sql: str


@dataclass(frozen=True)
class Metric:
    name: str
    concept: str
    expression_sql: str
    description: str
    synonyms: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Lineage:
    table: str
    source_services: Tuple[str, ...]
    retention_policy: str
    schema_version: str = "v0.4"


class SemanticOntologyLayer:
    """Deterministic, auditable mapping from structured query intents to SQL/TimescaleDB."""

    def __init__(self) -> None:
        self.concepts: Dict[str, Concept] = {
            "Vessel": Concept(
                "Vessel", "Maritime surface vessel tracked via AIS/Radar/RF-DF",
                ("ship", "vessel", "boat", "jahaaz", "jahaz", "tanker", "trawler", "dark vessel"), "SEA",
            ),
            "Aircraft": Concept(
                "Aircraft", "Fixed/rotary-wing aircraft tracked via ADS-B/Radar",
                ("aircraft", "plane", "flight", "vimaan", "jet", "helicopter"), "AIR",
            ),
            "DroneSwarm": Concept(
                "DroneSwarm", "Low-altitude UAV / SwarmOS autonomous drone units",
                ("drone", "uav", "swarm", "quadcopter", "rogue drone"), "AIR", "SECRET",
            ),
            "Satellite": Concept(
                "Satellite", "Orbital LEO/EO satellite pass and coverage swath",
                ("satellite", "orbital", "tle", "leo", "swath", "pass"), "ORBITAL_SATELLITE", "UNCLASSIFIED",
            ),
            "MissileTrack": Concept(
                "MissileTrack", "Ballistic missile trajectory and boost/midcourse track",
                ("missile", "ballistic", "icbm", "launch", "impact"), "BALLISTIC_MISSILE", "SECRET",
            ),
            "LaunchSite": Concept(
                "LaunchSite", "Canonical ballistic/space launch facility node",
                ("launch site", "pad", "range", "launch facility"), "LAND", "SECRET",
            ),
            "Substation": Concept(
                "Substation", "Grid-OS critical power-grid substation telemetry",
                ("substation", "grid", "power", "voltage", "frequency", "outage"), "LAND", "RESTRICTED",
            ),
            "GroundEvent": Concept(
                "GroundEvent", "SOCMINT ground report or civilian public-safety anomaly",
                ("socmint", "chatter", "ground report", "crime", "public safety", "alert", "event", "anomaly"), "HUMINT", "RESTRICTED",
            ),
        }

        self.mappings: Dict[str, Mapping] = {
            "Vessel": Mapping("Vessel", "tracks", ("track_id", "entity_id", "domain", "cls", "lat", "lon", "speed_mps", "course_deg", "status", "ts"), "domain = 'SEA'"),
            "Aircraft": Mapping("Aircraft", "tracks", ("track_id", "entity_id", "domain", "cls", "lat", "lon", "speed_mps", "course_deg", "status", "ts"), "domain = 'AIR'"),
            "DroneSwarm": Mapping("DroneSwarm", "tracks", ("track_id", "entity_id", "domain", "cls", "lat", "lon", "speed_mps", "status", "ts"), "cls ILIKE '%DRONE%' OR cls ILIKE '%UAV%'"),
            "Satellite": Mapping("Satellite", "tracks", ("track_id", "entity_id", "domain", "cls", "lat", "lon", "altitude_km", "velocity_kms", "ts"), "domain = 'ORBITAL_SATELLITE'"),
            "MissileTrack": Mapping("MissileTrack", "tracks", ("track_id", "entity_id", "domain", "cls", "lat", "lon", "altitude_km", "velocity_kms", "ts"), "domain = 'BALLISTIC_MISSILE'"),
            "LaunchSite": Mapping("LaunchSite", "entities", ("entity_id", "kind", "label", "lat", "lon", "classification"), "kind = 'LaunchSite'"),
            "Substation": Mapping("Substation", "grid_substations", ("substation_id", "name", "voltage_kv", "load_pct", "frequency_hz", "status", "lat", "lon", "ts")),
            "GroundEvent": Mapping("GroundEvent", "events", ("event_id", "type", "severity", "summary", "entity_ids", "ts", "details")),
        }

        self.relationships: List[SemanticRelationship] = [
            SemanticRelationship("MissileTrack", "LaunchSite", "LAUNCHED_FROM", "tracks.launch_site_id = entities.entity_id"),
            SemanticRelationship("Vessel", "GroundEvent", "SOCMINT_REFERS_TO", "events.entity_ids @> ARRAY[tracks.entity_id]"),
            SemanticRelationship("DroneSwarm", "Substation", "NEAR_INFRASTRUCTURE", "ST_DWithin(tracks.geom, grid_substations.geom, 2000)"),
            SemanticRelationship("Satellite", "Vessel", "SWATH_COVERS", "ST_Contains(geoint_swaths.polygon, tracks.geom)"),
        ]

        self.metrics: Dict[str, Metric] = {
            "active_track_count": Metric("active_track_count", "Vessel", "COUNT(DISTINCT entity_id)", "Count of active tracked entities", ("how many", "count", "kitne")),
            "critical_alert_count": Metric("critical_alert_count", "GroundEvent", "COUNT(*) FILTER (WHERE severity = 'CRITICAL')", "Count of critical alerts", ("critical", "urgent")),
            "avg_grid_load_pct": Metric("avg_grid_load_pct", "Substation", "AVG(load_pct)", "Average substation load percentage", ("grid load", "average load")),
        }

        self.lineage: Dict[str, Lineage] = {
            "tracks": Lineage("tracks", ("ingestion-service", "fusion-service", "storage-service"), "90d hot / 2y archive"),
            "events": Lineage("events", ("ontology-engine", "intelligence-service", "ingestion-service"), "180d hot / 5y archive"),
            "grid_substations": Lineage("grid_substations", ("grid-bridge", "ingestion-service"), "90d hot / 2y archive"),
            "entities": Lineage("entities", ("ontology-engine",), "persistent graph projection"),
        }

    def resolve_concepts(self, text: str) -> List[Concept]:
        t = (text or "").lower()
        hits = []
        for c in self.concepts.values():
            if any(syn in t for syn in c.synonyms) or c.name.lower() in t:
                hits.append(c)
        return hits

    def compile_intent_to_sql(self, intent: Optional[Dict[str, Any]], mode: str = "DEFENSE_MODE") -> Dict[str, Any]:
        """Compile a validated structured intent into deterministic, parameterized SQL + lineage."""
        if not intent or "op" not in intent:
            return {"sql": None, "params": {}, "tables": [], "lineage": [], "concepts": [], "mode": mode}

        op = intent["op"]
        p = dict(intent.get("params") or {})
        where: List[str] = []
        sql_params: Dict[str, Any] = {}

        if op == "list_events":
            table = "events"
            cols = "event_id, type, severity, summary, entity_ids, ts"
            if "type" in p:
                where.append("type = :type")
                sql_params["type"] = p["type"]
            if "severity" in p:
                where.append("severity = :severity")
                sql_params["severity"] = p["severity"]
            if "since_s" in p:
                where.append("ts >= (EXTRACT(EPOCH FROM NOW()) - :since_s)")
                sql_params["since_s"] = p["since_s"]
            if mode == "CIVILIAN_SAFETY_MODE":
                where.append("(type LIKE 'SOCMINT%' OR type LIKE 'GRID%' OR type LIKE 'CRIME%' OR type = 'GEOFENCE_BREACH')")
            limit = int(p.get("limit", 50))
            sql = f"SELECT {cols} FROM {table}"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += f" ORDER BY ts DESC LIMIT {limit};"
            concepts = ["GroundEvent"]

        elif op == "history":
            table = "tracks"
            cols = "ts, lat, lon, speed_mps, course_deg"
            where.append("entity_key = :ref")
            sql_params["ref"] = p["ref"]
            if "since_s" in p:
                where.append("ts >= (EXTRACT(EPOCH FROM NOW()) - :since_s)")
                sql_params["since_s"] = p["since_s"]
            sql = f"SELECT {cols} FROM {table} WHERE " + " AND ".join(where) + " ORDER BY ts ASC;"
            concepts = ["Vessel", "Aircraft"]

        elif op == "count_by":
            table = "tracks"
            field_name = p.get("field", "domain")
            if "kind" in p:
                where.append("cls = :kind")
                sql_params["kind"] = p["kind"]
            if "domain" in p:
                where.append("domain = :domain")
                sql_params["domain"] = p["domain"]
            if mode == "CIVILIAN_SAFETY_MODE":
                where.append("domain IN ('LAND', 'HUMINT', 'GRID')")
            sql = f"SELECT {field_name}, COUNT(DISTINCT entity_id) AS count FROM {table}"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += f" GROUP BY {field_name};"
            concepts = [c for c in ("Vessel", "Aircraft") if p.get("kind", "").upper() in ("", c.upper())] or ["Vessel"]

        else:  # list_entities / entity_detail
            table = "tracks"
            cols = "entity_id, track_id, domain, cls, lat, lon, speed_mps, status, ts"
            if "ref" in p:
                where.append("(entity_id = :ref OR track_id = :ref OR entity_key = :ref)")
                sql_params["ref"] = p["ref"]
            if "kind" in p:
                where.append("cls = :kind")
                sql_params["kind"] = p["kind"]
            if "domain" in p:
                where.append("domain = :domain")
                sql_params["domain"] = p["domain"]
            if "status" in p:
                where.append("status = :status")
                sql_params["status"] = p["status"]
            if mode == "CIVILIAN_SAFETY_MODE":
                where.append("domain IN ('LAND', 'HUMINT', 'GRID')")
            limit = int(p.get("limit", 100))
            sql = f"SELECT {cols} FROM {table}"
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += f" ORDER BY ts DESC LIMIT {limit};"
            concepts = ["Vessel", "Aircraft", "DroneSwarm"]

        lin = self.lineage.get(table)
        return {
            "sql": sql,
            "params": sql_params,
            "tables": [table],
            "lineage": [{
                "table": lin.table,
                "source_services": list(lin.source_services),
                "retention_policy": lin.retention_policy,
                "schema_version": lin.schema_version,
            }] if lin else [],
            "concepts": concepts,
            "mode": mode,
        }

    def catalog(self) -> Dict[str, Any]:
        return {
            "concepts": [c.__dict__ for c in self.concepts.values()],
            "mappings": [m.__dict__ for m in self.mappings.values()],
            "relationships": [r.__dict__ for r in self.relationships],
            "metrics": [m.__dict__ for m in self.metrics.values()],
            "lineage": [l.__dict__ for l in self.lineage.values()],
        }
