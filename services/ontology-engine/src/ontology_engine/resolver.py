"""Entity resolution: map fused tracks to stable real-world entities, merging duplicates when a
shared hard identifier (MMSI / ICAO / IMO ...) proves two entities are the same object."""
from __future__ import annotations

import uuid
from typing import Dict, Optional, Tuple

from kavach_shared.schemas import Track

from .graph_store import GraphStore

HARD_IDS = (
    "mmsi", "icao", "imo", "drone_id", "norad_id",
    "substation_id", "geoint_id", "socmint_id",
    "missile_id", "launch_site_id",
)


class EntityResolver:
    def __init__(self, graph: GraphStore):
        self.graph = graph
        self.track_to_entity: Dict[str, str] = {}
        self.ident_to_entity: Dict[Tuple[str, str], str] = {}
        self.merges: list = []

    def resolve(self, track: Track) -> str:
        eid = self.track_to_entity.get(track.track_id)
        id_hits = {self.ident_to_entity[(k, str(v))] for k, v in track.identifiers.items()
                   if k in HARD_IDS and v and (k, str(v)) in self.ident_to_entity}
        candidates = ({eid} if eid else set()) | id_hits
        if not candidates:
            eid = "E-" + uuid.uuid4().hex[:10]
        else:
            eid = sorted(candidates)[0]                  # deterministic survivor
            for other in candidates - {eid}:
                self._merge(eid, other)
        self.track_to_entity[track.track_id] = eid
        for k, v in track.identifiers.items():
            if k in HARD_IDS and v:
                self.ident_to_entity[(k, str(v))] = eid
        return eid

    def _merge(self, keep: str, drop: str) -> None:
        self.graph.merge_entities(keep, drop)
        self.merges.append((keep, drop))
        for t, e in list(self.track_to_entity.items()):
            if e == drop:
                self.track_to_entity[t] = keep
        for key, e in list(self.ident_to_entity.items()):
            if e == drop:
                self.ident_to_entity[key] = keep
