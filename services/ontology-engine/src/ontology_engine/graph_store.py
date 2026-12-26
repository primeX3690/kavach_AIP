"""Graph storage. InMemoryGraph for tests/dev; Neo4jGraph for production (TLS, see config/neo4j-tls.conf)."""
from __future__ import annotations

from collections import deque
from typing import Any, Dict, List, Optional, Tuple

from kavach_shared.geo import haversine_m
from kavach_shared.schemas import Entity, Relationship


class GraphStore:
    def upsert_entity(self, e: Entity) -> None: raise NotImplementedError
    def get_entity(self, entity_id: str) -> Optional[Entity]: raise NotImplementedError
    def add_relationship(self, r: Relationship) -> None: raise NotImplementedError
    def relationships(self, entity_id: str) -> List[Relationship]: raise NotImplementedError
    def merge_entities(self, keep: str, drop: str) -> None: raise NotImplementedError
    def near(self, lat: float, lon: float, radius_m: float, exclude: Optional[str] = None) -> List[Entity]: raise NotImplementedError
    def k_hop_subgraph(self, entity_id: str, max_hops: int = 2, max_nodes: int = 50) -> Dict[str, Any]: raise NotImplementedError
    def find_path(self, src_id: str, dst_id: str, max_hops: int = 4) -> List[str]: raise NotImplementedError


class InMemoryGraph(GraphStore):
    def __init__(self):
        self.entities: Dict[str, Entity] = {}
        self._rels: Dict[Tuple[str, str, str], Relationship] = {}
        self._nx = None
        try:
            import networkx as nx  # type: ignore
            self._nx = nx.MultiDiGraph()
        except ImportError:
            self._nx = None

    def upsert_entity(self, e: Entity) -> None:
        cur = self.entities.get(e.entity_id)
        if cur:
            cur.attrs.update(e.attrs)
            cur.identifiers.update(e.identifiers)
            cur.label = e.label or cur.label
            cur.kind = e.kind if e.kind != "UNKNOWN" else cur.kind
        else:
            self.entities[e.entity_id] = e
        if self._nx is not None:
            self._nx.add_node(e.entity_id, kind=self.entities[e.entity_id].kind, label=self.entities[e.entity_id].label)

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        return self.entities.get(entity_id)

    def add_relationship(self, r: Relationship) -> None:
        self._rels[(r.src, r.dst, r.type)] = r          # idempotent
        if self._nx is not None:
            self._nx.add_edge(r.src, r.dst, key=r.type, type=r.type, ts=r.ts, attrs=r.attrs)

    def relationships(self, entity_id: str) -> List[Relationship]:
        return [r for r in self._rels.values() if entity_id in (r.src, r.dst)]

    def merge_entities(self, keep: str, drop: str) -> None:
        if keep == drop or drop not in self.entities:
            return
        k, d = self.entities[keep], self.entities.pop(drop)
        for key, val in d.attrs.items():
            k.attrs.setdefault(key, val)
        k.identifiers.update(d.identifiers)
        k.aliases += [drop] + [a for a in d.aliases if a not in k.aliases]
        for (s, t, ty), r in list(self._rels.items()):
            del self._rels[(s, t, ty)]
            s2, t2 = (keep if s == drop else s), (keep if t == drop else t)
            if s2 != t2:
                r.src, r.dst = s2, t2
                self._rels[(s2, t2, ty)] = r
        if self._nx is not None and drop in self._nx:
            self._nx.remove_node(drop)
            for r in self._rels.values():
                if keep in (r.src, r.dst):
                    self._nx.add_edge(r.src, r.dst, key=r.type, type=r.type, ts=r.ts, attrs=r.attrs)

    def near(self, lat, lon, radius_m, exclude=None):
        out = []
        for e in self.entities.values():
            if e.entity_id == exclude or "lat" not in e.attrs:
                continue
            if haversine_m(lat, lon, e.attrs["lat"], e.attrs["lon"]) <= radius_m:
                out.append(e)
        return out

    def k_hop_subgraph(self, entity_id: str, max_hops: int = 2, max_nodes: int = 50) -> Dict[str, Any]:
        """BFS multi-hop link analysis subgraph centered on entity_id."""
        if entity_id not in self.entities:
            return {"center": entity_id, "nodes": [], "edges": []}
        visited = {entity_id: 0}
        queue: deque[Tuple[str, int]] = deque([(entity_id, 0)])
        edges: List[Dict[str, Any]] = []
        seen_edges = set()
        while queue and len(visited) < max_nodes:
            cur, depth = queue.popleft()
            if depth >= max_hops:
                continue
            for r in self.relationships(cur):
                ek = (r.src, r.dst, r.type)
                if ek not in seen_edges:
                    seen_edges.add(ek)
                    edges.append({"src": r.src, "dst": r.dst, "type": r.type, "attrs": dict(r.attrs), "ts": r.ts})
                nxt = r.dst if r.src == cur else r.src
                if nxt not in visited and len(visited) < max_nodes:
                    visited[nxt] = depth + 1
                    queue.append((nxt, depth + 1))
        nodes = []
        for nid, depth in visited.items():
            e = self.entities.get(nid)
            if e:
                nodes.append({
                    "id": e.entity_id, "kind": e.kind, "label": e.label,
                    "depth": depth, "classification": e.classification,
                    "lat": e.attrs.get("lat"), "lon": e.attrs.get("lon"),
                })
        return {"center": entity_id, "hops": max_hops, "nodes": nodes, "edges": edges}

    def find_path(self, src_id: str, dst_id: str, max_hops: int = 4) -> List[str]:
        """Shortest undirected path between two entities (uses NetworkX when installed, else BFS)."""
        if src_id not in self.entities or dst_id not in self.entities:
            return []
        if src_id == dst_id:
            return [src_id]
        if self._nx is not None:
            import networkx as nx  # type: ignore
            try:
                ug = self._nx.to_undirected()
                p = nx.shortest_path(ug, src_id, dst_id)
                return p if len(p) - 1 <= max_hops else []
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                return []
        queue: deque[List[str]] = deque([[src_id]])
        seen = {src_id}
        while queue:
            path = queue.popleft()
            if len(path) - 1 >= max_hops:
                continue
            cur = path[-1]
            for r in self.relationships(cur):
                nxt = r.dst if r.src == cur else r.src
                if nxt == dst_id:
                    return path + [nxt]
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(path + [nxt])
        return []


class Neo4jGraph(GraphStore):
    """Production adapter (pip install neo4j). Not exercised by offline tests; validate against the
    Neo4j StatefulSet. Uses MERGE for idempotency; spatial lookup uses point.distance()."""

    def __init__(self, uri: str, user: str, password: str, **kw):
        from neo4j import GraphDatabase  # type: ignore
        self._driver = GraphDatabase.driver(uri, auth=(user, password), **kw)

    def _run(self, q: str, **p):
        with self._driver.session() as s:
            return list(s.run(q, **p))

    def close(self) -> None:
        self._driver.close()

    def upsert_entity(self, e: Entity) -> None:
        self._run("MERGE (n:Entity {id:$id}) SET n.kind=$kind, n.label=$label, n += $attrs, n.classification=$cl",
                  id=e.entity_id, kind=e.kind, label=e.label, attrs=e.attrs, cl=e.classification)

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        r = self._run("MATCH (n:Entity {id:$id}) RETURN n", id=entity_id)
        if not r:
            return None
        n = dict(r[0]["n"]); return Entity(entity_id=n.pop("id"), kind=n.pop("kind", "UNKNOWN"),
                                           label=n.pop("label", ""), classification=n.pop("classification", "RESTRICTED"), attrs=n)

    def add_relationship(self, r: Relationship) -> None:
        self._run("MATCH (a:Entity {id:$s}),(b:Entity {id:$d}) MERGE (a)-[x:REL {type:$t}]->(b) SET x += $attrs, x.ts=$ts",
                  s=r.src, d=r.dst, t=r.type, attrs=r.attrs, ts=r.ts)

    def relationships(self, entity_id: str) -> List[Relationship]:
        rows = self._run("MATCH (a:Entity)-[x:REL]-(b:Entity) WHERE a.id=$id RETURN a.id AS s, b.id AS d, x.type AS t, x.ts AS ts", id=entity_id)
        return [Relationship(src=r["s"], dst=r["d"], type=r["t"], ts=r["ts"] or 0.0) for r in rows]

    def merge_entities(self, keep: str, drop: str) -> None:
        # requires APOC: apoc.refactor.mergeNodes
        self._run("MATCH (a:Entity {id:$k}),(b:Entity {id:$d}) CALL apoc.refactor.mergeNodes([a,b],{properties:'discard'}) YIELD node RETURN node", k=keep, d=drop)

    def near(self, lat, lon, radius_m, exclude=None):
        rows = self._run("MATCH (n:Entity) WHERE n.lat IS NOT NULL AND n.id<>$ex AND point.distance(point({latitude:n.lat,longitude:n.lon}),point({latitude:$la,longitude:$lo}))<=$r RETURN n",
                         ex=exclude or "", la=lat, lo=lon, r=radius_m)
        return [Entity(entity_id=dict(r["n"])["id"], kind=dict(r["n"]).get("kind", "UNKNOWN"), attrs=dict(r["n"])) for r in rows]
