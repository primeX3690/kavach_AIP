"""Wires every service onto one bus (single-process deployment: dev, demo, edge-HQ-in-a-box, and tests).
In production each service runs separately and the bus is NatsBus; the wiring order below is the subscription contract."""
from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
for _p in ("shared", "services/ingestion-service/src", "services/fusion-service/src", "services/ontology-engine/src",
           "services/gateway-service/src", "services/intelligence-service/src", "services/storage-service/src",
           "edge-services/edge-sync/src", "edge-services/edge-ingestion/src", "edge-services/edge-vision-inference/src"):
    _full = os.path.join(ROOT, _p)
    if _full not in sys.path:
        sys.path.insert(0, _full)

from kavach_shared.audit import AuditLog                                            # noqa: E402
from kavach_shared.bus import Bus, InMemoryBus                                      # noqa: E402
from kavach_shared.crypto import Signer, TrustStore                                 # noqa: E402
from kavach_shared.zones import ZoneRegistry                                        # noqa: E402
from fusion_service import FusionService                                            # noqa: E402
from ontology_engine import OntologyService                                         # noqa: E402
from intelligence_service import AnomalyDetector, AnomalyConfig, RouteRegistry      # noqa: E402
from intelligence_service.aip import RuleBasedPlanner, QueryExecutor, TacticalRAGEngine  # noqa: E402
from storage_service import TrackHistory, StorageService                            # noqa: E402
from ingestion_service import IngestionPipeline, normalize_generic, SwarmOSBridge, GridOSBridge, GeointIngester, SocmintIngester  # noqa: E402
from edge_sync import HQReceiver, SqliteSeen                                        # noqa: E402
from gateway_service import (ActionCenter, CommonOperatingPicture, GatewayApp, PolicyEngine, TokenService, UserStore)  # noqa: E402


@dataclass
class Stack:
    bus: Bus
    audit: AuditLog
    trust: TrustStore
    zones: ZoneRegistry
    routes: RouteRegistry
    ingest: IngestionPipeline
    fusion: FusionService
    ontology: OntologyService
    detector: AnomalyDetector
    history: TrackHistory
    cop: CommonOperatingPicture
    users: UserStore
    tokens: TokenService
    actions: ActionCenter
    receiver: HQReceiver
    app: GatewayApp
    ingest_signer: Signer
    audit_signer: Signer
    rag: Optional[TacticalRAGEngine] = None
    swarm_bridge: Optional[SwarmOSBridge] = None
    grid_bridge: Optional[GridOSBridge] = None
    geoint: Optional[GeointIngester] = None
    socmint: Optional[SocmintIngester] = None

    @property
    def lock(self):
        return self.app.lock


def build(bus: Optional[Bus] = None, zones: Optional[ZoneRegistry] = None, clock: Callable[[], float] = time.time,
          history_path: str = ":memory:", seen_path: Optional[str] = None, audit_path: Optional[str] = None,
          frontend_dir: Optional[str] = None, anomaly_cfg: Optional[AnomalyConfig] = None, planner=None,
          proximity_m: float = 500.0) -> Stack:
    bus = bus or InMemoryBus()
    zones, routes = zones or ZoneRegistry(), RouteRegistry()
    audit_signer, ingest_signer = Signer("hq-audit"), Signer("hq-ingest")
    audit = AuditLog(audit_path, audit_signer)
    trust = TrustStore()
    trust.add("hq-ingest", ingest_signer.public_bytes())
    ingest = IngestionPipeline(bus, ingest_signer, audit, clock)
    edge_ingest = IngestionPipeline(bus, ingest_signer, audit, clock, max_age_s=14 * 86400)     # store-and-forward data may be days old
    fusion = FusionService(bus, trust=trust, audit=audit, clock=clock)
    ontology = OntologyService(bus, audit=audit, proximity_m=proximity_m)
    detector = AnomalyDetector(bus, zones, routes, anomaly_cfg, clock)
    history = TrackHistory(history_path)
    storage = StorageService(bus, history)
    cop = CommonOperatingPicture(bus, zones, history, clock)
    # subscription order is the contract: fusion -> ontology -> intelligence -> storage -> cop -> API push
    fusion.start(); ontology.start(); detector.start(); storage.start(); cop.start()

    users, tokens = UserStore(audit, clock), TokenService(clock=clock)
    policy = PolicyEngine(audit)
    actions = ActionCenter(bus, policy, audit, clock=clock, corridors=zones)
    actions.start()
    executor = QueryExecutor(cop, planner or RuleBasedPlanner(zones), zones, clock)

    def on_detection(payload: Dict[str, Any], env: Dict[str, Any]) -> None:
        # HQ vouches for edge data after verifying the edge signature: re-sign with the ingest key; the edge envelope is audited.
        det = payload["detection"]
        ok = edge_ingest.submit(normalize_generic, det)
        audit.record("hq-ingest", "EDGE_DETECTION", env["node_id"], "OK" if ok else "SKIPPED", {"seq": env["seq"], "sensor": det.get("sensor_id")})

    receiver = HQReceiver(trust, audit=audit, seen=SqliteSeen(seen_path) if seen_path else None, handlers={"detection": on_detection})
    rag = TacticalRAGEngine(cop, graph=ontology.graph, clock=clock)
    swarm_bridge = SwarmOSBridge(bus, ingest=ingest, graph=ontology.graph)
    grid_bridge = GridOSBridge(bus, graph=ontology.graph)
    geoint = GeointIngester(bus=bus, graph=ontology.graph)
    socmint = SocmintIngester(bus=bus, graph=ontology.graph)
    app = GatewayApp(bus, cop, users, tokens, policy, audit, actions, executor, zones, receiver, frontend_dir, clock,
                     graph=ontology.graph, rag=rag, geoint=geoint, socmint=socmint)
    return Stack(bus, audit, trust, zones, routes, ingest, fusion, ontology, detector, history, cop, users, tokens, actions, receiver, app,
                 ingest_signer, audit_signer, rag=rag, swarm_bridge=swarm_bridge, grid_bridge=grid_bridge,
                 geoint=geoint, socmint=socmint)
