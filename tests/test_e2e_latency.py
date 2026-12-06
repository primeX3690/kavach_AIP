"""End-to-end: signed ingestion -> fusion -> ontology -> operator event -> human-approved action.
The latency budget here is an IN-PROCESS regression guard, not a field performance claim."""
import time, unittest
from tests import _bootstrap  # noqa
from kavach_shared.audit import AuditLog
from kavach_shared.bus import InMemoryBus
from kavach_shared.crypto import Signer, TrustStore
from kavach_shared.schemas import Topics
from fusion_service import FusionService
from gateway_service import ActionCenter, PolicyEngine, Resource, Subject
from ingestion_service import IngestionPipeline, normalize_ais, normalize_generic
from ontology_engine import OntologyService

BUDGET_MS = 5000.0


class TestE2E(unittest.TestCase):
    def test_pipeline_alert_and_approval_within_budget(self):
        signer = Signer("ingest"); trust = TrustStore(); trust.add("ingest", signer.public_bytes())
        audit = AuditLog(signer=Signer("audit")); bus = InMemoryBus()
        FusionService(bus, trust=trust, audit=audit).start(); OntologyService(bus, audit=audit).start()
        ing = IngestionPipeline(bus, signer=signer, audit=audit)
        now = time.time()
        ing.submit(normalize_ais, {"mmsi": "419123456", "lat": 18.90, "lon": 72.80, "ts": now - 1})
        ing.submit(normalize_generic, {"sensor_id": "eo-1", "domain": "SEA", "ts": now, "lat": 18.9002, "lon": 72.8001,
                                       "cls": "VESSEL", "confidence": 0.7, "identifiers": {"mmsi": "419123456"}})
        events = [m for s, m in bus.log if s == Topics.EVENT and m["type"] == "NEW_CONFIRMED_TRACK"]
        self.assertEqual(len(events), 1); self.assertEqual(bus.dead_letters, [])
        latency_ms = (time.time() - events[0]["origin_ingest_ts"]) * 1000
        self.assertLess(latency_ms, BUDGET_MS)
        ac = ActionCenter(bus, PolicyEngine(audit), audit)
        res = Resource(events[0]["entity_ids"][0]); an = Subject("an", {"ANALYST"})
        rid = ac.create(an, "SENSOR_RETASK", "UAV-3", "confirm vessel identity", res)
        self.assertEqual(ac.approve(Subject("cmd", {"COMMANDER"}, "SECRET", mfa_verified=True), rid, res), "APPROVED")
        self.assertEqual(AuditLog.verify(audit.entries), (True, None)); self.assertGreater(len(audit.entries), 4)


if __name__ == "__main__":
    unittest.main()
