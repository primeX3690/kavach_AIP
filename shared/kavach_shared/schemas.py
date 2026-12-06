"""Canonical data contracts shared by every service (single source of truth)."""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional

DOMAINS = ("AIR", "SEA", "LAND", "SPACE", "CYBER", "SIGINT", "HUMINT",
           "ORBITAL_SATELLITE", "HIGH_ALTITUDE_TELEMETRY")
CLASSIFICATIONS = {"UNCLASSIFIED": 0, "RESTRICTED": 1, "CONFIDENTIAL": 2, "SECRET": 3, "TOP_SECRET": 4}


class Topics:
    """NATS-style subjects. '*' = one token, '>' = rest."""
    DETECTION = "sensor.detection"            # sensor.detection.<domain>
    TRACK_UPDATED = "fusion.track.updated"
    TRACK_LOST = "fusion.track.lost"
    ENTITY_UPDATED = "ontology.entity.updated"
    EVENT = "ontology.event"                  # operator-facing events / alerts
    ACTION_REQUESTED = "action.requested"
    ACTION_APPROVED = "action.approved"       # consumed by external, authorised systems
    DEAD_LETTER = "sys.deadletter"


class _Dictable:
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]):
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class Detection(_Dictable):
    sensor_id: str
    domain: str
    ts: float
    lat: float
    lon: float
    cls: str = "UNKNOWN"
    confidence: float = 0.5
    alt_m: float = 0.0
    pos_sigma_m: float = 50.0
    identifiers: Dict[str, str] = field(default_factory=dict)   # mmsi / icao / callsign ...
    classification: str = "RESTRICTED"
    object_ref: Optional[str] = None                             # key in object store (frame, image)
    detection_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    ingest_ts: float = field(default_factory=time.time)          # for end-to-end latency
    vel_n_mps: Optional[float] = None
    vel_e_mps: Optional[float] = None


@dataclass
class Track(_Dictable):
    track_id: str
    domain: str
    lat: float
    lon: float
    vel_n_mps: float = 0.0
    vel_e_mps: float = 0.0
    cls: str = "UNKNOWN"
    confidence: float = 0.5
    status: str = "TENTATIVE"                 # TENTATIVE | CONFIRMED | LOST
    first_ts: float = 0.0
    last_ts: float = 0.0
    hits: int = 1
    pos_sigma_m: float = 50.0
    sensors: List[str] = field(default_factory=list)
    domains: List[str] = field(default_factory=list)
    identifiers: Dict[str, str] = field(default_factory=dict)
    classification: str = "RESTRICTED"
    origin_ingest_ts: float = 0.0             # ingest ts of the latest detection (latency)
    sensor_last_ts: Dict[str, float] = field(default_factory=dict)   # per-sensor last report time
    altitude_km: Optional[float] = None
    velocity_kms: Optional[float] = None


@dataclass
class Entity(_Dictable):
    entity_id: str
    kind: str
    label: str = ""
    attrs: Dict[str, Any] = field(default_factory=dict)
    identifiers: Dict[str, str] = field(default_factory=dict)
    classification: str = "RESTRICTED"
    aliases: List[str] = field(default_factory=list)


@dataclass
class Relationship(_Dictable):
    src: str
    dst: str
    type: str
    attrs: Dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


@dataclass
class Event(_Dictable):
    type: str
    severity: str                              # INFO | WARN | CRITICAL
    summary: str
    entity_ids: List[str] = field(default_factory=list)
    ts: float = field(default_factory=time.time)
    origin_ingest_ts: float = 0.0
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    details: Dict[str, Any] = field(default_factory=dict)
