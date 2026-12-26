"""Social Media & Ground Intelligence (SOCMINT) ingestion & NLP entity-extraction pipeline.

Supports offline local JSONL/RSS feeds for air-gapped demos and structured extraction
of geolocated ground sightings, port chatter, and infrastructure disruptions.
Scores source reliability and links findings to nearby maritime/air entities in the Ontology Graph.
"""
from __future__ import annotations

import json
import re
import time
import uuid
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

from kavach_shared.schemas import Entity, Event, Relationship, Topics

_COORD_RE = re.compile(r"(-?\d{1,2}\.\d{2,6})\s*,\s*(-?\d{1,3}\.\d{2,6})")
_MMSI_RE = re.compile(r"\b(\d{9})\b")
_KEYWORDS = {
    "PORT_CHATTER": ("port", "harbor", "harbour", "berth", "dock", "cargo", "unloading", "pier"),
    "DRONE_SIGHTING": ("drone", "uav", "quadcopter", "swarm", "buzzing", "overhead"),
    "VESSEL_SIGHTING": ("ship", "vessel", "boat", "trawler", "dark", "lights off", "anchor"),
    "INFRA_DISRUPTION": ("power", "substation", "blackout", "outage", "grid", "cable", "jamming"),
}
_SOURCE_RELIABILITY = {
    "official": 0.90,
    "maritime_bulletin": 0.85,
    "local_spotter": 0.68,
    "rss": 0.62,
    "social": 0.45,
}


def extract_socmint_entities(text: str) -> Dict[str, Any]:
    low = text.lower()
    m_coord = _COORD_RE.search(text)
    coords: Optional[Tuple[float, float]] = None
    if m_coord:
        lat, lon = float(m_coord.group(1)), float(m_coord.group(2))
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            coords = (lat, lon)
    mmsis = _MMSI_RE.findall(text)
    tags = [cat for cat, kws in _KEYWORDS.items() if any(kw in low for kw in kws)]
    return {"coords": coords, "mmsis": mmsis, "categories": tags or ["GROUND_REPORT"]}


def demo_socmint_items(now: Optional[float] = None) -> List[Dict[str, Any]]:
    ts = time.time() if now is None else float(now)
    return [
        {
            "id": "SOC-001",
            "source_type": "local_spotter",
            "author": "coastal-watch-west",
            "text": "Unlit cargo vessel heading NE past 18.42, 72.38 near restricted channel; MMSI 419000101 went dark.",
            "lat": 18.42,
            "lon": 72.38,
            "ts": ts - 30,
        },
        {
            "id": "SOC-002",
            "source_type": "social",
            "author": "port-observer-mum",
            "text": "Multiple low-altitude drone lights spotted buzzing port berth area 18.92, 72.83 with intermittent radio interference.",
            "lat": 18.92,
            "lon": 72.83,
            "ts": ts - 15,
        },
        {
            "id": "SOC-003",
            "source_type": "maritime_bulletin",
            "author": "grid-safety-feed",
            "text": "Voltage dip reported at coastal substation near 18.94, 72.84 during port crane outage.",
            "lat": 18.94,
            "lon": 72.84,
            "ts": ts,
        },
    ]


class SocmintIngester:
    """Ingests offline JSONL/RSS or dict items, scores reliability, and links into Ontology."""

    def __init__(self, bus=None, graph=None):
        self.bus = bus
        self.graph = graph
        self.reports: List[Dict[str, Any]] = []

    def ingest_item(self, item: Dict[str, Any]) -> Dict[str, Any]:
        text = str(item.get("text") or item.get("summary") or "").strip()
        extracted = extract_socmint_entities(text)
        lat = item.get("lat")
        lon = item.get("lon")
        if (lat is None or lon is None) and extracted["coords"] is not None:
            lat, lon = extracted["coords"]
        lat_f = float(lat) if lat is not None else 0.0
        lon_f = float(lon) if lon is not None else 0.0
        src_type = str(item.get("source_type", "social")).lower()
        reliability = float(item.get("reliability", _SOURCE_RELIABILITY.get(src_type, 0.5)))
        ts = float(item.get("ts", time.time()))
        rid = str(item.get("id") or f"SOC-{uuid.uuid4().hex[:8]}")
        cats = extracted["categories"]

        report = {
            "id": rid,
            "source_type": src_type,
            "author": str(item.get("author", "unknown")),
            "text": text,
            "lat": lat_f,
            "lon": lon_f,
            "reliability": round(max(0.0, min(1.0, reliability)), 2),
            "categories": cats,
            "mmsis": extracted["mmsis"],
            "ts": ts,
            "layer": "SOCMINT",
        }
        self.reports.append(report)
        self.reports = self.reports[-300:]

        eid = f"SOC-{rid}"
        if self.graph is not None:
            self.graph.upsert_entity(Entity(
                entity_id=eid,
                kind="GROUND_EVENT",
                label=cats[0],
                attrs={
                    "lat": lat_f, "lon": lon_f, "text": text, "source_type": src_type,
                    "reliability": report["reliability"], "categories": cats,
                    "domain": "HUMINT", "last_ts": ts,
                },
                identifiers={"socmint_id": rid},
                classification="UNCLASSIFIED",
            ))
            if lat_f != 0.0 or lon_f != 0.0:
                for other in self.graph.near(lat_f, lon_f, 20000.0, exclude=eid):
                    if other.kind != "SENSOR":
                        self.graph.add_relationship(Relationship(
                            src=eid, dst=other.entity_id, type="SOCMINT_MENTIONS",
                            attrs={"reliability": report["reliability"], "category": cats[0]}, ts=ts,
                        ))
            for mmsi in extracted["mmsis"]:
                for other in list(getattr(self.graph, "entities", {}).values()):
                    if other.identifiers.get("mmsi") == mmsi:
                        self.graph.add_relationship(Relationship(
                            src=eid, dst=other.entity_id, type="SOCMINT_REFERS_TO",
                            attrs={"mmsi": mmsi, "reliability": report["reliability"]}, ts=ts,
                        ))

        if self.bus is not None:
            sev = "WARN" if "INFRA_DISRUPTION" in cats or "DRONE_SIGHTING" in cats else "INFO"
            ev = Event(
                type="SOCMINT_REPORT",
                severity=sev,
                summary=f"[{src_type} {int(report['reliability']*100)}%] {text[:140]}",
                entity_ids=[eid],
                ts=ts,
                details=report,
            )
            self.bus.publish(Topics.EVENT, ev.to_dict())
        return report

    def ingest_jsonl(self, path: str) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if s:
                    out.append(self.ingest_item(json.loads(s)))
        return out

    def ingest_rss_xml(self, xml_text: str) -> List[Dict[str, Any]]:
        root = ET.fromstring(xml_text)
        out: List[Dict[str, Any]] = []
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            desc = (item.findtext("description") or "").strip()
            out.append(self.ingest_item({
                "source_type": "rss",
                "text": f"{title}: {desc}".strip(": "),
                "author": (item.findtext("author") or "rss-feed").strip(),
            }))
        return out

    def ingest_demo(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        return [self.ingest_item(it) for it in demo_socmint_items(now)]
