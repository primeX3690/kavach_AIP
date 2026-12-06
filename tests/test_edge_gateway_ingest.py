import os, tempfile, unittest
from tests import _bootstrap  # noqa
from kavach_shared.audit import AuditLog
from kavach_shared.bus import InMemoryBus
from kavach_shared.crypto import Signer, TrustStore
from kavach_shared.schemas import Topics
from edge_sync import HybridLogicalClock, Outbox, HQReceiver, ConflictResolver
from gateway_service import ActionCenter, ActionError, PolicyEngine, Resource, Subject
from ingestion_service import IngestionPipeline, normalize_adsb, normalize_ais, ValidationError


class TestHLC(unittest.TestCase):
    def test_monotonic_even_if_clock_stalls_or_goes_back(self):
        t = [1000.0]; h = HybridLogicalClock("n", lambda: t[0]); a = h.now(); t[0] = 900.0; b = h.now(); c = h.now()
        self.assertTrue(a < b < c)

    def test_update_orders_after_remote(self):
        h = HybridLogicalClock("a", lambda: 1.0); r = (5_000_000, 3, "b"); self.assertTrue(h.update(r) > r)


class TestEdgeSync(unittest.TestCase):
    def setUp(self):
        self.s = Signer("edge-1"); self.t = TrustStore(); self.t.add("edge-1", self.s.public_bytes())
        self.ob = Outbox(os.path.join(tempfile.mkdtemp(), "o.db"), "edge-1", self.s)
        self.hq = HQReceiver(self.t); self.h = HybridLogicalClock("edge-1")

    def upd(self, **attrs):
        return {"kind": "entity_update", "entity_id": "E1", "hlc": list(self.h.now()), "confidence": 0.7, "attrs": attrs}

    def test_link_down_keeps_queue_then_flushes_in_priority_order(self):
        self.ob.enqueue(self.upd(status="A"), priority=5); self.ob.enqueue(self.upd(status="B"), priority=0)
        self.assertEqual(self.ob.drain(lambda e: False), 0); self.assertEqual(len(self.ob.pending()), 2)
        order = []
        self.assertEqual(self.ob.drain(lambda e: order.append(e["seq"]) or self.hq.receive(e) == "ACCEPTED"), 2)
        self.assertEqual(order, [2, 1]); self.assertEqual(self.ob.pending(), [])

    def test_outbox_survives_restart(self):
        path = os.path.join(tempfile.mkdtemp(), "o.db"); Outbox(path, "edge-1", self.s).enqueue(self.upd(x=1))
        ob2 = Outbox(path, "edge-1", self.s); self.assertEqual(len(ob2.pending()), 1); self.assertEqual(ob2.enqueue(self.upd(x=2)), 2)

    def test_duplicate_forged_tampered_and_revoked(self):
        self.ob.enqueue(self.upd(status="A")); env = self.ob.pending()[0]
        self.assertEqual(self.hq.receive(env), "ACCEPTED"); self.assertEqual(self.hq.receive(env), "DUPLICATE")
        bad = dict(env); bad["payload"] = dict(env["payload"], attrs={"status": "EVIL"})
        self.assertEqual(self.hq.receive(bad), "REJECTED_SIGNATURE")
        impostor = Signer("edge-1").envelope(env["payload"], "edge-1", 1)
        self.assertEqual(self.hq.receive(impostor), "REJECTED_SIGNATURE")
        self.t.revoke("edge-1"); self.ob.enqueue(self.upd(status="B"))
        self.assertEqual(self.hq.receive(self.ob.pending()[-1]), "REJECTED_SIGNATURE")

    def test_same_seq_different_content_is_tamper(self):
        self.ob.enqueue(self.upd(status="A")); env = self.ob.pending()[0]; self.hq.receive(env)
        replay = self.s.envelope(dict(env["payload"], attrs={"status": "Z"}), "edge-1", env["seq"])
        self.assertEqual(self.hq.receive(replay), "REJECTED_TAMPER")

    def test_gap_detection(self):
        for i in range(3): self.ob.enqueue(self.upd(n=i))
        p = self.ob.pending(); self.hq.receive(p[0]); self.hq.receive(p[2])
        self.assertEqual(self.hq.gaps("edge-1"), [2])

    def test_conflict_resolution_lww_union_and_flagging(self):
        r = ConflictResolver(window_ms=5000)
        r.merge({"entity_id": "E", "hlc": [1000, 0, "a"], "confidence": 0.6, "attrs": {"lat": 1.0, "sensors": ["s1"]}})
        r.merge({"entity_id": "E", "hlc": [900_000, 0, "a"], "confidence": 0.6, "attrs": {"lat": 2.0, "sensors": ["s2"]}})  # later, same node: plain LWW
        self.assertEqual(r.view("E"), {"lat": 2.0, "sensors": ["s1", "s2"]}); self.assertEqual(r.conflicts, [])
        r.merge({"entity_id": "E", "hlc": [900_100, 0, "b"], "confidence": 0.9, "attrs": {"lat": 3.0}})                       # concurrent, other node, higher confidence
        self.assertEqual(r.view("E")["lat"], 3.0); self.assertEqual(len(r.conflicts), 1)
        r.merge({"entity_id": "E", "hlc": [900_200, 0, "a"], "confidence": 0.5, "attrs": {"lat": 4.0}})                       # concurrent, lower confidence -> loses
        self.assertEqual(r.view("E")["lat"], 3.0); self.assertEqual(len(r.conflicts), 2)

    def test_out_of_order_delivery_converges(self):
        a = {"entity_id": "E", "hlc": [1000, 0, "n"], "confidence": 0.5, "attrs": {"v": 1}}
        b = {"entity_id": "E", "hlc": [900_000, 0, "n"], "confidence": 0.5, "attrs": {"v": 2}}
        r1, r2 = ConflictResolver(), ConflictResolver(); r1.merge(a); r1.merge(b); r2.merge(b); r2.merge(a)
        self.assertEqual(r1.view("E"), r2.view("E"))


class TestGateway(unittest.TestCase):
    def setUp(self):
        self.bus = InMemoryBus(); self.audit = AuditLog(); self.now = [1000.0]
        self.ac = ActionCenter(self.bus, PolicyEngine(self.audit), self.audit, ttl_s=60, clock=lambda: self.now[0])
        self.an = Subject("an", {"ANALYST"}); self.c1 = Subject("c1", {"COMMANDER"}, "SECRET", mfa_verified=True)
        self.c2 = Subject("c2", {"DUTY_OFFICER"}, "SECRET", mfa_verified=True); self.res = Resource("trk", "RESTRICTED")

    def approved(self): return [m for s, m in self.bus.log if s == Topics.ACTION_APPROVED]

    def test_engagement_style_actions_are_not_possible(self):
        for kind in ("ENGAGE", "WEAPON_RELEASE", "FIRE", "STRIKE"):
            with self.assertRaises(ActionError): self.ac.create(self.an, kind, "E1", "reason", self.res)

    def test_two_person_rule_for_escalation(self):
        rid = self.ac.create(self.an, "REPORT_ESCALATE", "E1", "why", self.res)
        self.assertEqual(self.ac.approve(self.c1, rid, self.res), "PENDING"); self.assertEqual(self.approved(), [])
        with self.assertRaises(ActionError): self.ac.approve(self.c1, rid, self.res)      # same approver twice
        self.assertEqual(self.ac.approve(self.c2, rid, self.res), "APPROVED"); self.assertEqual(len(self.approved()), 1)

    def test_no_self_approval_no_mfa_no_clearance_no_role(self):
        c = Subject("cx", {"COMMANDER"}, "SECRET", mfa_verified=True)
        rid = self.ac.create(c, "SENSOR_RETASK", "UAV-1", "re-observe", self.res)
        with self.assertRaises(ActionError): self.ac.approve(c, rid, self.res)
        with self.assertRaises(ActionError): self.ac.approve(Subject("n", {"COMMANDER"}, "SECRET", mfa_verified=False), rid, self.res)
        secret = Resource("s", "TOP_SECRET")
        with self.assertRaises(ActionError): self.ac.approve(self.c1, rid, secret)
        with self.assertRaises(ActionError): self.ac.approve(self.an, rid, self.res)
        self.assertEqual(self.approved(), [])

    def test_expiry_and_audit_trail(self):
        rid = self.ac.create(self.an, "ALERT_DISSEMINATE", "unit-7", "why", self.res); self.now[0] += 120
        with self.assertRaises(ActionError): self.ac.approve(self.c1, rid, self.res)
        self.assertEqual(self.ac.requests[rid]["status"], "EXPIRED")
        self.assertEqual(AuditLog.verify(self.audit.entries), (True, None)); self.assertTrue(self.audit.query(action="ACTION_EXPIRED"))

    def test_need_to_know_and_compartments(self):
        pe = PolicyEngine(); res = Resource("r", "SECRET", {"ALPHA"}, unit="NAVY-WEST")
        s = Subject("u", {"ANALYST"}, "SECRET", {"ALPHA"}, {"NAVY-WEST"})
        self.assertTrue(pe.decide(s, "track:read", res).allow)
        self.assertIn("missing compartment", pe.decide(Subject("u", {"ANALYST"}, "SECRET", set(), {"NAVY-WEST"}), "track:read", res).reasons)
        self.assertIn("outside need-to-know unit", pe.decide(Subject("u", {"ANALYST"}, "SECRET", {"ALPHA"}, {"ARMY"}), "track:read", res).reasons)
        self.assertFalse(pe.decide(Subject("a", {"SYS_ADMIN"}, "TOP_SECRET"), "track:read", Resource("x")).allow)   # admin has no data-plane access


class TestIngestion(unittest.TestCase):
    def setUp(self):
        self.bus = InMemoryBus(); self.now = [1000.0]; self.p = IngestionPipeline(self.bus, clock=lambda: self.now[0])

    def test_valid_ais_adsb_published_by_domain(self):
        self.assertTrue(self.p.submit(normalize_ais, {"mmsi": "419000001", "lat": 18.9, "lon": 72.8, "ts": 999}))
        self.assertTrue(self.p.submit(normalize_adsb, {"icao": "800abc", "lat": 19, "lon": 73, "ts": 999, "callsign": "AI101"}))
        self.assertEqual([s for s, _ in self.bus.log], ["sensor.detection.SEA", "sensor.detection.AIR"])

    def test_rejects_invalid_duplicate_stale_future(self):
        bad = [{"mmsi": "12", "lat": 1, "lon": 1, "ts": 999}, {"mmsi": "419000001", "lat": 99, "lon": 1, "ts": 999},
               {"mmsi": "419000001", "lat": float("nan"), "lon": 1, "ts": 999}]
        for r in bad: self.assertFalse(self.p.submit(normalize_ais, r))
        ok = {"mmsi": "419000001", "lat": 18.9, "lon": 72.8, "ts": 999}
        self.assertTrue(self.p.submit(normalize_ais, ok)); self.assertFalse(self.p.submit(normalize_ais, ok))
        self.assertFalse(self.p.submit(normalize_ais, dict(ok, ts=100)))        # stale
        self.assertFalse(self.p.submit(normalize_ais, dict(ok, ts=2000, lat=19)))  # future
        self.assertEqual(self.p.stats, {"ok": 1, "invalid": 3, "duplicate": 1, "stale": 2})


if __name__ == "__main__":
    unittest.main()
