import os, tempfile, unittest
from tests import _bootstrap  # noqa
from kavach_shared.bus import InMemoryBus
from kavach_shared.crypto import FileKeyProvider
from kavach_shared.zones import Zone, ZoneRegistry
from storage_service import TrackHistory, LocalObjectStore, IntegrityError, StorageService
from intelligence_service.aip import (RuleBasedPlanner, LLMPlanner, QueryExecutor, validate_intent, IntentError)

NOW = 1_000_000.0
ZONES = ZoneRegistry([Zone("Z1", "Restricted ALPHA", "RESTRICTED", [(18.4, 72.7), (18.4, 72.9), (18.6, 72.9), (18.6, 72.7)])])


class FakeSource:
    def __init__(self):
        self.ents = [
            {"entity_id": "E-1", "key": "419000101", "kind": "VESSEL", "domain": "SEA", "status": "CONFIRMED", "lat": 18.5, "lon": 72.8, "last_ts": NOW - 60, "identifiers": {"mmsi": "419000101"}, "unit": "NAVY", "classification": "RESTRICTED"},
            {"entity_id": "E-2", "key": "T-9", "kind": "VESSEL", "domain": "SEA", "status": "CONFIRMED", "lat": 15.0, "lon": 70.0, "last_ts": NOW - 7200, "identifiers": {}, "unit": "NAVY", "classification": "RESTRICTED"},
            {"entity_id": "E-3", "key": "800abc", "kind": "AIRCRAFT", "domain": "AIR", "status": "CONFIRMED", "lat": 19.0, "lon": 73.0, "last_ts": NOW - 10, "identifiers": {"icao": "800abc"}, "unit": "IAF", "classification": "SECRET"}]
        self.evs = [{"ts": NOW - 100, "event_id": "a", "type": "AIS_DARK", "severity": "WARN", "summary": "dark", "entity_ids": ["E-1"], "details": {"lat": 18.5, "lon": 72.8}},
                    {"ts": NOW - 90, "event_id": "b", "type": "LOITERING", "severity": "INFO", "summary": "loiter", "entity_ids": ["E-2"], "details": {"lat": 15.0, "lon": 70.0}}]

    def entities(self): return self.ents
    def events(self, since_ts, type, severity, limit): return [e for e in self.evs if e["ts"] >= since_ts and (not type or e["type"] == type) and (not severity or e["severity"] == severity)][:limit]
    def history(self, key, since_ts): return [{"ts": NOW - 50, "lat": 18.5, "lon": 72.8}] if key == "419000101" else []


class TestStorage(unittest.TestCase):
    def test_history_roundtrip_downsampling_prune(self):
        h = TrackHistory(min_interval_s=5)
        trk = lambda ts: {"track_id": "T1", "last_ts": ts, "lat": 1.0, "lon": 2.0, "vel_n_mps": 3.0, "vel_e_mps": 4.0, "identifiers": {"mmsi": "419000001"}, "domain": "SEA", "cls": "VESSEL", "status": "CONFIRMED", "classification": "RESTRICTED", "sensors": ["ais"]}
        self.assertTrue(h.record(trk(100))); self.assertFalse(h.record(trk(102))); self.assertTrue(h.record(trk(110)))
        rows = h.since("419000001", 0); self.assertEqual(len(rows), 2); self.assertAlmostEqual(rows[0]["speed"], 5.0)
        self.assertEqual(len(h.window(0, 200, bbox=(0, 0, 3, 3))), 2); self.assertEqual(len(h.window(0, 200, bbox=(10, 10, 11, 11))), 0)
        self.assertEqual(h.prune(105), 1); self.assertEqual(h.count(), 1)

    def test_service_persists_tracks_and_events(self):
        b = InMemoryBus(); h = TrackHistory(); StorageService(b, h).start()
        b.publish("fusion.track.updated", {"track_id": "T1", "last_ts": 5.0, "lat": 1, "lon": 2, "identifiers": {}})
        b.publish("ontology.event", {"ts": 6.0, "event_id": "e1", "type": "AIS_DARK", "severity": "WARN", "summary": "s", "entity_ids": [], "details": {}})
        self.assertEqual(h.count(), 1); self.assertEqual(len(h.events_since(0, type="AIS_DARK")), 1)

    def test_object_store_encrypted_integrity_and_traversal(self):
        d = tempfile.mkdtemp(); s = LocalObjectStore(os.path.join(d, "o"), FileKeyProvider(os.path.join(d, "k")))
        ref = s.put(b"FRAME-BYTES", {"sensor": "uav1"}); self.assertEqual(s.get(ref), b"FRAME-BYTES"); self.assertEqual(s.meta(ref)["sensor"], "uav1")
        with open(s._path(ref.replace("obj://", "")), "rb") as fh: raw = fh.read()
        self.assertNotIn(b"FRAME-BYTES", raw)       # encrypted at rest
        with open(s._path(ref.replace("obj://", "")), "r+b") as fh: fh.seek(20); fh.write(b"\x00\x00")           # corrupt
        with self.assertRaises(IntegrityError): s.get(ref)
        for bad in ("obj://../../etc/passwd", "obj://zz", "obj://" + "a" * 64):
            with self.assertRaises((IntegrityError, FileNotFoundError)): s.get(bad)


class TestQuery(unittest.TestCase):
    def setUp(self):
        self.src = FakeSource(); self.pl = RuleBasedPlanner(ZONES); self.ex = QueryExecutor(self.src, self.pl, ZONES, clock=lambda: NOW)
        self.all = lambda item: True; self.navy = lambda item: item.get("unit", "NAVY") == "NAVY" and item.get("classification", "RESTRICTED") != "SECRET"

    def test_english_and_hinglish_planning(self):
        self.assertEqual(self.pl.plan("show all vessels")["op"], "list_entities")
        i = self.pl.plan("AIS dark vessels in last 24 hours"); self.assertEqual((i["op"], i["params"]["type"], i["params"]["since_s"]), ("list_events", "AIS_DARK", 86400))
        i = self.pl.plan("pichhle 48 ghante mein loitering jahaaz"); self.assertEqual((i["params"]["type"], i["params"]["since_s"]), ("LOITERING", 48 * 3600))
        i = self.pl.plan("history of 419000101 last 6 hours"); self.assertEqual((i["op"], i["params"]["ref"], i["params"]["since_s"]), ("history", "419000101", 6 * 3600))
        self.assertEqual(self.pl.plan("events in Restricted ALPHA")["params"]["in_zone"], "Restricted ALPHA")
        self.assertEqual(self.pl.plan("how many aircraft")["op"], "count_by"); self.assertIsNone(self.pl.plan("what is the meaning of life"))

    def test_results_come_from_data_and_filters_apply(self):
        r = self.ex.execute("show all vessels", self.all); self.assertEqual({e["entity_id"] for e in r["results"]}, {"E-1", "E-2"})
        r = self.ex.execute("show vessels last 1 hour", self.all); self.assertEqual([e["entity_id"] for e in r["results"]], ["E-1"])
        r = self.ex.execute("show vessels in Restricted ALPHA", self.all); self.assertEqual([e["entity_id"] for e in r["results"]], ["E-1"])
        r = self.ex.execute("show vessels within 50 km of 18.5,72.8", self.all); self.assertEqual([e["entity_id"] for e in r["results"]], ["E-1"])
        r = self.ex.execute("history of 419000101 last 6 hours", self.all); self.assertEqual(len(r["results"]), 1)

    def test_access_policy_hides_rows_and_does_not_leak_counts(self):
        r = self.ex.execute("show all aircraft", self.navy); self.assertEqual(r["results"], []); self.assertNotIn("hidden", r["summary"].lower())
        r = self.ex.execute("details of icao 800abc", self.navy); self.assertEqual(r["results"], [])
        r = self.ex.execute("how many entities", self.navy)
        self.assertEqual(sum(g["count"] for g in r["results"]), 2)

    def test_llm_output_is_untrusted(self):
        good = LLMPlanner(lambda p: 'Sure! {"op":"list_events","params":{"type":"AIS_DARK","since_s":3600}}', self.pl)
        self.assertEqual(good.plan("x")["params"]["type"], "AIS_DARK"); self.assertEqual(good.last_source, "llm")
        for evil in ['{"op":"cypher","params":{"q":"MATCH (n) DETACH DELETE n"}}', '{"op":"list_entities","params":{"kind":"VESSEL; DROP TABLE"}}',
                     '{"op":"list_entities","params":{"limit":10000000}}', '{"op":"list_events","params":{"since_s":-5}}', "not json at all",
                     '{"op":"history","params":{}}', '{"op":"list_entities","params":{"near":{"lat":999,"lon":0,"radius_km":1}}}']:
            p = LLMPlanner(lambda _, e=evil: e, self.pl); out = p.plan("show all vessels")
            self.assertEqual(p.last_source, "rules"); self.assertEqual(out["op"], "list_entities")          # fell back to the safe planner
        down = LLMPlanner(lambda p: (_ for _ in ()).throw(ConnectionError("server down")), self.pl); self.assertEqual(down.plan("show all vessels")["op"], "list_entities")

    def test_validate_rejects(self):
        for bad in (None, {"op": "list_entities", "params": {"x": 1}}, {"op": "list_entities", "extra": 1}, {"op": "nope"}, {"op": "count_by", "params": {"field": "classification"}}):
            with self.assertRaises(IntentError): validate_intent(bad)
        self.assertEqual(validate_intent({"op": "count_by"})["params"]["field"], "domain")


if __name__ == "__main__":
    unittest.main()
