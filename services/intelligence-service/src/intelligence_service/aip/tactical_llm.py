"""Natural-language access to the operating picture, designed so a language model CANNOT invent facts or run
arbitrary queries:

  question --(planner: rules or local LLM)--> JSON intent --(strict whitelist validation)--> parameterised query
           --> executor reads the data, filters every row through the caller's access policy --> template-written answer

The model only translates the question into a structured intent; all numbers/rows come from the data store.
No free-form Cypher/SQL, no write operations, every question + intent is audited by the caller."""
from __future__ import annotations

import json
import re
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Protocol

from kavach_shared.schemas import DOMAINS
from kavach_shared.zones import ZoneRegistry
from kavach_shared.geo import haversine_m

EVENT_TYPES = {"AIS_DARK", "AIS_RESUMED", "LOITERING", "POSSIBLE_SPOOFING", "RENDEZVOUS", "ROUTE_DEVIATION", "GEOFENCE_BREACH",
               "NON_COOPERATIVE_CONTACT", "SPEED_ANOMALY", "THREAT_SCORE_HIGH", "NEW_CONFIRMED_TRACK", "PROXIMITY", "TRACK_LOST"}
KINDS = {"VESSEL", "AIRCRAFT", "GROUND_OBJECT", "OBJECT", "UNKNOWN"}
STATUSES = {"TENTATIVE", "CONFIRMED", "LOST"}
SEVERITIES = {"INFO", "WARN", "CRITICAL"}
OPS = {
    "list_entities": {"kind", "domain", "status", "in_zone", "near", "ref", "limit", "since_s"},
    "list_events": {"type", "severity", "since_s", "limit", "in_zone"},
    "entity_detail": {"ref"},
    "history": {"ref", "since_s"},
    "count_by": {"field", "since_s", "kind", "domain"},
}
MAX_SINCE_S = 30 * 86400


class IntentError(ValueError):
    pass


class DataSource(Protocol):
    def entities(self) -> List[Dict[str, Any]]: ...
    def events(self, since_ts: float, type: Optional[str], severity: Optional[str], limit: int) -> List[Dict[str, Any]]: ...
    def history(self, key: str, since_ts: float) -> List[Dict[str, Any]]: ...


def validate_intent(intent: Any) -> Dict[str, Any]:
    if not isinstance(intent, dict) or set(intent) - {"op", "params"}:
        raise IntentError("intent must be {op, params}")
    op, params = intent.get("op"), intent.get("params", {})
    if op not in OPS:
        raise IntentError(f"unknown op {op!r}")
    if not isinstance(params, dict) or set(params) - OPS[op]:
        raise IntentError("unknown or disallowed parameters")
    out: Dict[str, Any] = {}
    for k, v in params.items():
        if k in ("kind",) and v not in KINDS: raise IntentError("bad kind")
        if k == "domain" and v not in DOMAINS: raise IntentError("bad domain")
        if k == "status" and v not in STATUSES: raise IntentError("bad status")
        if k == "severity" and v not in SEVERITIES: raise IntentError("bad severity")
        if k == "type" and v not in EVENT_TYPES: raise IntentError("bad event type")
        if k == "field" and v not in ("domain", "kind", "status"): raise IntentError("bad field")
        if k == "since_s" and (not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v <= MAX_SINCE_S): raise IntentError("bad since_s")
        if k == "limit" and (not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= 500): raise IntentError("bad limit")
        if k in ("ref", "in_zone") and (not isinstance(v, str) or not 1 <= len(v) <= 80): raise IntentError(f"bad {k}")
        if k == "near":
            if not (isinstance(v, dict) and set(v) == {"lat", "lon", "radius_km"}
                    and all(isinstance(v[x], (int, float)) and not isinstance(v[x], bool) for x in v)
                    and -90 <= v["lat"] <= 90 and -180 <= v["lon"] <= 180 and 0 < v["radius_km"] <= 2000):
                raise IntentError("bad near")
        out[k] = v
    if op in ("entity_detail", "history") and "ref" not in out:
        raise IntentError("ref required")
    if op == "count_by" and "field" not in out:
        out["field"] = "domain"
    return {"op": op, "params": out}


# --------------------------------------------------------------------------------------------
_DUR = re.compile(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|ghant\w*|minutes?|mins?|min|days?|din\w*)\b")


def parse_duration_s(text: str) -> Optional[float]:
    m = _DUR.search(text)
    if m:
        n, u = float(m.group(1)), m.group(2)
        if u.startswith(("min",)): return n * 60
        if u.startswith(("h", "g")): return n * 3600
        return n * 86400
    if re.search(r"\b(today|aaj)\b", text): return 86400.0
    return None


class RuleBasedPlanner:
    """Deterministic English/Hinglish planner. Works fully offline, no model needed."""
    KIND_WORDS = {"VESSEL": ("ship", "vessel", "boat", "jahaaz", "jahaz", "jahaj", "naav", "trawler", "tanker"),
                  "AIRCRAFT": ("aircraft", "plane", "flight", "vimaan", "jet", "helicopter", "uav", "drone")}
    EVENT_WORDS = (("AIS_DARK", ("dark", "ais band", "ais off", "transponder off", "ais gap", "went silent")),
                   ("POSSIBLE_SPOOFING", ("spoof", "fake position", "jump")),
                   ("LOITERING", ("loiter", "ghoom", "hovering", "idle")),
                   ("RENDEZVOUS", ("rendezvous", "meeting", "mil rahe", "transfer")),
                   ("ROUTE_DEVIATION", ("route", "deviat", "off course", "raasta")),
                   ("GEOFENCE_BREACH", ("geofence", "breach", "restricted", "intrus", "entered zone", "ghus")),
                   ("NON_COOPERATIVE_CONTACT", ("non-cooperative", "non cooperative", "unidentified", "no ais", "unknown contact")),
                   ("THREAT_SCORE_HIGH", ("threat", "high risk", "compound")))

    def __init__(self, zones: Optional[ZoneRegistry] = None):
        self.zones = zones or ZoneRegistry()

    def plan(self, text: str) -> Optional[Dict[str, Any]]:
        t = text.lower().strip()
        params: Dict[str, Any] = {}
        dur = parse_duration_s(t)
        m = re.search(r"\b(\d{9})\b", t)
        mmsi = m.group(1) if m else None
        icao = re.search(r"\bicao\s*([0-9a-f]{6})\b", t)
        ref = mmsi or (icao.group(1) if icao else None)
        zone = self.zones.by_name(t)
        if zone:
            params["in_zone"] = zone.name
            t = t.replace(zone.name.lower(), " ")      # zone names must not trigger event keywords ("Restricted ...")
        near = re.search(r"within\s+(\d+(?:\.\d+)?)\s*km\s+(?:of|from)\s+(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", t)
        if near:
            params["near"] = {"radius_km": float(near.group(1)), "lat": float(near.group(2)), "lon": float(near.group(3))}
        if ref and re.search(r"history|trail|path|track of|raasta|where has|kahan", t):
            return validate_intent({"op": "history", "params": {"ref": ref, "since_s": dur or 86400}})
        if ref and not re.search(r"event|alert", t):
            return validate_intent({"op": "entity_detail", "params": {"ref": ref}})
        kind = next((k for k, ws in self.KIND_WORDS.items() if any(w in t for w in ws)), None)
        etype = next((e for e, ws in self.EVENT_WORDS if any(w in t for w in ws)), None)
        sev = "CRITICAL" if re.search(r"critical|urgent|sabse zaruri", t) else None
        if re.search(r"how many|count|kitne|number of", t):
            p = {"field": "kind" if kind is None and "kind" in t else "domain"}
            if kind: p["kind"] = kind
            if dur: p["since_s"] = dur
            return validate_intent({"op": "count_by", "params": p})
        if etype or sev or re.search(r"event|alert|anomal|warning", t):
            p = {k: v for k, v in params.items() if k == "in_zone"}
            if etype: p["type"] = etype
            if sev: p["severity"] = sev
            p["since_s"] = dur or 86400
            p["limit"] = 50
            return validate_intent({"op": "list_events", "params": p})
        if kind or params or re.search(r"show|list|dikha|all|sab|contacts?|tracks?|entities", t):
            p = dict(params)
            if kind: p["kind"] = kind
            if dur: p["since_s"] = dur
            p["limit"] = 100
            return validate_intent({"op": "list_entities", "params": p})
        return None


PROMPT = """You convert a user's question into ONE JSON object and output nothing else.
Schema: {"op": one of %s, "params": object using only these keys per op: %s}.
Allowed values: kind %s; domain %s; status %s; severity %s; event type %s. since_s is seconds (max %d).
near = {"lat":number,"lon":number,"radius_km":number}. If the question cannot be expressed, output {"op":"none","params":{}}.
Question: %s
JSON:"""


class LLMPlanner:
    """Wraps a local model (llama.cpp / vLLM server) as an intent translator. Output is never trusted:
    it must pass validate_intent; on any failure the deterministic RuleBasedPlanner answers instead."""

    def __init__(self, transport: Callable[[str], str], fallback: Optional[RuleBasedPlanner] = None):
        self.transport, self.fallback = transport, fallback or RuleBasedPlanner()
        self.last_source = "rules"

    def plan(self, text: str) -> Optional[Dict[str, Any]]:
        prompt = PROMPT % (sorted(OPS), {k: sorted(v) for k, v in OPS.items()}, sorted(KINDS), list(DOMAINS), sorted(STATUSES),
                           sorted(SEVERITIES), sorted(EVENT_TYPES), MAX_SINCE_S, json.dumps(text[:500]))
        try:
            raw = self.transport(prompt)
            m = re.search(r"\{.*\}", raw, re.S)
            intent = validate_intent(json.loads(m.group(0))) if m else None
            if intent:
                self.last_source = "llm"
                return intent
        except Exception:  # noqa: BLE001  (bad JSON, bad schema, server down)
            pass
        self.last_source = "rules"
        return self.fallback.plan(text)


def llama_cpp_transport(base_url: str = "http://127.0.0.1:8080", timeout: float = 20.0) -> Callable[[str], str]:
    """Transport for a LOCAL llama.cpp server (`/completion`). Not exercised offline; weights come from the air-gapped registry."""
    def _t(prompt: str) -> str:
        req = urllib.request.Request(base_url + "/completion", data=json.dumps({"prompt": prompt, "n_predict": 200, "temperature": 0.0}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return json.loads(r.read())["content"]
    return _t


def ollama_transport(base_url: str = "http://127.0.0.1:11434", model: str = "llama3.1:8b", timeout: float = 20.0) -> Callable[[str], str]:
    """Transport for a LOCAL air-gapped Ollama server (`/api/generate`)."""
    def _t(prompt: str) -> str:
        payload = json.dumps({"model": model, "prompt": prompt, "stream": False, "options": {"temperature": 0.0}}).encode()
        req = urllib.request.Request(base_url.rstrip("/") + "/api/generate", data=payload,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return json.loads(r.read()).get("response", "")
    return _t


# Auto-Ontology inspired semantic catalog (aligned with KAVACH + Grid-OS SQL/TimescaleDB tables)
SEMANTIC_SCHEMA_CATALOG: Dict[str, Dict[str, Any]] = {
    "tracks": {
        "description": "TimescaleDB hypertable storing fused multi-domain tracks (vessels, aircraft, drones, satellites).",
        "columns": ["track_id", "entity_id", "domain", "kind", "lat", "lon", "speed_mps", "course_deg", "status", "ts"],
        "synonyms": ["ship", "vessel", "aircraft", "drone", "track", "contact", "jahaaz", "vimaan"],
    },
    "events": {
        "description": "Operational anomaly and intelligence events across AIS, ADS-B, RF-DF, GEOINT, SOCMINT, Grid-OS.",
        "columns": ["event_id", "type", "severity", "summary", "entity_ids", "ts", "details"],
        "synonyms": ["alert", "event", "anomaly", "dark vessel", "spoof", "loiter", "jammed"],
    },
    "grid_substations": {
        "description": "Grid-OS critical power-grid substation telemetry and outage status.",
        "columns": ["substation_id", "name", "voltage_kv", "load_pct", "frequency_hz", "status", "lat", "lon", "ts"],
        "synonyms": ["grid", "substation", "power", "outage", "voltage", "frequency"],
    },
}


class TacticalRAGEngine:
    """Air-gapped RAG & SITREP engine querying Ontology Graph + Track History + COP.

    Uses a local LLM transport (Ollama or llama.cpp) when configured and reachable,
    with deterministic rule-based synthesis when no GPU / LLM server is present.
    """

    def __init__(self, cop: DataSource, graph=None, transport: Optional[Callable[[str], str]] = None,
                 clock: Callable[[], float] = time.time):
        self.cop = cop
        self.graph = graph
        self.transport = transport
        self.clock = clock

    def build_context(self, visible: Callable[[Dict[str, Any]], bool], since_s: float = 3600.0) -> Dict[str, Any]:
        now = self.clock()
        ents = [e for e in self.cop.entities() if visible(e)]
        evs = [e for e in self.cop.events(now - since_s, None, None, 50) if visible(e)]
        by_domain: Dict[str, int] = {}
        for e in ents:
            by_domain[e.get("domain", "UNKNOWN")] = by_domain.get(e.get("domain", "UNKNOWN"), 0) + 1
        critical = [ev for ev in evs if ev.get("severity") == "CRITICAL"]
        graph_links = 0
        if self.graph is not None and hasattr(self.graph, "_rels"):
            graph_links = len(self.graph._rels)
        return {
            "generated_at": now,
            "total_entities": len(ents),
            "by_domain": by_domain,
            "total_events": len(evs),
            "critical_events": critical[:10],
            "top_events": evs[:15],
            "graph_links": graph_links,
            "semantic_tables": list(SEMANTIC_SCHEMA_CATALOG.keys()),
        }

    def generate_sitrep(self, visible: Callable[[Dict[str, Any]], bool], since_s: float = 3600.0,
                        focus_entity_id: Optional[str] = None) -> Dict[str, Any]:
        ctx = self.build_context(visible, since_s=since_s)
        subgraph = None
        if focus_entity_id and self.graph is not None and hasattr(self.graph, "k_hop_subgraph"):
            subgraph = self.graph.k_hop_subgraph(focus_entity_id, max_hops=2)
            ctx["focus_subgraph"] = subgraph

        ts_str = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(ctx["generated_at"]))
        dom_line = ", ".join(f"{k}: {v}" for k, v in sorted(ctx["by_domain"].items())) or "none"
        crit_lines = [f"- [{e.get('type')}] {e.get('summary')}" for e in ctx["critical_events"][:5]]
        det_text = (
            f"SITREP — {ts_str}\n"
            f"Active Tracks: {ctx['total_entities']} ({dom_line})\n"
            f"Events (last {int(since_s // 60)} min): {ctx['total_events']} total, {len(ctx['critical_events'])} CRITICAL\n"
            f"Ontology Relationships: {ctx['graph_links']}\n"
        )
        if crit_lines:
            det_text += "Critical Threats:\n" + "\n".join(crit_lines) + "\n"
        else:
            det_text += "Critical Threats: None active.\n"
        if subgraph:
            det_text += f"Entity Focus ({focus_entity_id}): {len(subgraph['nodes'])} linked node(s), {len(subgraph['edges'])} edge(s).\n"
        det_text += "Recommended Posture: Maintain multi-INT watch; verify AIS dark gaps & drone swarm RF links via ISR retask."

        source = "deterministic"
        sitrep_text = det_text
        if self.transport is not None:
            prompt = (
                "You are an air-gapped tactical C4ISR assistant. Write a concise 6-line military SITREP "
                "using ONLY the facts in this JSON context (do not invent contacts or coordinates):\n"
                + json.dumps(ctx, default=str)[:4000]
            )
            try:
                llm_out = self.transport(prompt).strip()
                if llm_out:
                    sitrep_text = llm_out
                    source = "local_llm"
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True, "source": source, "sitrep": sitrep_text, "context": ctx}


# --------------------------------------------------------------------------------------------
class QueryExecutor:
    def __init__(self, source: DataSource, planner, zones: Optional[ZoneRegistry] = None,
                 clock: Callable[[], float] = time.time, semantic_layer=None):
        self.src, self.planner, self.zones, self.clock = source, planner, zones or ZoneRegistry(), clock
        if semantic_layer is None:
            try:
                from ontology_engine.semantic_layer import SemanticOntologyLayer
                semantic_layer = SemanticOntologyLayer()
            except Exception:  # noqa: BLE001
                semantic_layer = None
        self.semantic_layer = semantic_layer

    def execute(self, text: str, visible: Callable[[Dict[str, Any]], bool], mode: str = "DEFENSE_MODE") -> Dict[str, Any]:
        intent = self.planner.plan(text)
        if intent is None:
            return {"ok": False, "intent": None, "summary": "Could not map the question to a supported query.",
                    "examples": ["show all vessels", "AIS dark vessels last 24 hours", "events in Restricted ALPHA",
                                 "history of 419000101 last 6 hours", "how many aircraft", "pichhle 48 ghante mein loitering jahaaz"],
                    "results": []}
        op, p = intent["op"], intent["params"]
        now = self.clock()
        rows: List[Dict[str, Any]] = []
        if op == "list_entities":
            rows = self._entities(p, now, visible)
            summary = f"{len(rows)} matching entit{'y' if len(rows) == 1 else 'ies'}."
        elif op == "list_events":
            rows = self._events(p, now, visible)
            summary = f"{len(rows)} event(s)" + (f" of type {p['type']}" if "type" in p else "") + "."
        elif op == "entity_detail":
            rows = [e for e in self._entities({"ref": p["ref"]}, now, visible)]
            summary = f"Details for {p['ref']}." if rows else f"No visible entity matches {p['ref']}."
        elif op == "history":
            ents = self._entities({"ref": p["ref"]}, now, visible)
            if ents:
                rows = self.src.history(ents[0]["key"], now - p["since_s"])
            summary = f"{len(rows)} position report(s) for {p['ref']}." if ents else f"No visible entity matches {p['ref']}."
        else:   # count_by
            ents = self._entities({k: v for k, v in p.items() if k in ("kind", "domain", "since_s")}, now, visible)
            counts: Dict[str, int] = {}
            for e in ents:
                counts[str(e.get(p["field"]))] = counts.get(str(e.get(p["field"])), 0) + 1
            rows = [{"group": k, "count": v} for k, v in sorted(counts.items())]
            summary = f"{len(ents)} entities in total, grouped by {p['field']}."
        out: Dict[str, Any] = {"ok": True, "intent": intent, "summary": summary, "results": rows,
                               "planner": getattr(self.planner, "last_source", "rules")}
        if self.semantic_layer is not None:
            out["semantic_sql"] = self.semantic_layer.compile_intent_to_sql(intent, mode=mode)
            out["resolved_concepts"] = [c.name for c in self.semantic_layer.resolve_concepts(text)]
        return out

    def _entities(self, p: Dict[str, Any], now: float, visible) -> List[Dict[str, Any]]:
        out = []
        zone = self.zones.by_name(p["in_zone"]) if "in_zone" in p else None
        for e in self.src.entities():
            if not visible(e): continue
            if "kind" in p and e.get("kind") != p["kind"]: continue
            if "domain" in p and e.get("domain") != p["domain"]: continue
            if "status" in p and e.get("status") != p["status"]: continue
            if "since_s" in p and now - e.get("last_ts", 0) > p["since_s"]: continue
            if "ref" in p and p["ref"] not in (e.get("entity_id"), e.get("key"), *(e.get("identifiers") or {}).values()): continue
            if zone and not zone.contains(e["lat"], e["lon"]): continue
            if "in_zone" in p and zone is None: continue
            if "near" in p and haversine_m(p["near"]["lat"], p["near"]["lon"], e["lat"], e["lon"]) > p["near"]["radius_km"] * 1000: continue
            out.append(e)
        return out[: p.get("limit", 200)]

    def _events(self, p: Dict[str, Any], now: float, visible) -> List[Dict[str, Any]]:
        evs = self.src.events(now - p.get("since_s", 86400), p.get("type"), p.get("severity"), p.get("limit", 100))
        zone = self.zones.by_name(p["in_zone"]) if "in_zone" in p else None
        out = []
        for ev in evs:
            if not visible(ev): continue
            d = ev.get("details", {})
            if "in_zone" in p:
                if zone is None or not (d.get("zone_id") == zone.zone_id or ("lat" in d and zone.contains(d["lat"], d["lon"]))): continue
            out.append(ev)
        return out
