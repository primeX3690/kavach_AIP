import unittest
from tests import _bootstrap  # noqa
from kavach_shared.bus import InMemoryBus
from kavach_shared.schemas import Detection, Topics, Track
from fusion_service import FusionService
from ontology_engine import OntologyService, InMemoryGraph


def D(sensor, ts, lat, lon, ids=None, cls="VESSEL", dom="SEA", conf=0.7):
    return Detection(sensor, dom, ts, lat, lon, cls, conf, identifiers=ids or {}).to_dict()


class TestOntology(unittest.TestCase):
    def setUp(self):
        self.b = InMemoryBus(); FusionService(self.b).start(); self.o = OntologyService(self.b); self.o.start()

    def events(self, typ=None):
        return [m for s, m in self.b.log if s == Topics.EVENT and (typ is None or m["type"] == typ)]

    def test_entity_created_with_sensor_relationships(self):
        self.b.publish("sensor.detection.SEA", D("r1", 100, 18.9, 72.8, {"mmsi": "419000001"}))
        self.b.publish("sensor.detection.SEA", D("e1", 101, 18.9001, 72.8001, {"mmsi": "419000001"}))
        ent = [e for e in self.o.graph.entities.values() if e.kind != "SENSOR"]
        self.assertEqual(len(ent), 1)
        rels = {r.dst for r in self.o.graph.relationships(ent[0].entity_id) if r.type == "OBSERVED_BY"}
        self.assertEqual(rels, {"S-r1", "S-e1"}); self.assertEqual(len(self.events("NEW_CONFIRMED_TRACK")), 1)

    def test_events_not_repeated(self):
        for i in range(5): self.b.publish("sensor.detection.SEA", D("r1", 100 + i, 18.9, 72.8, {"mmsi": "419000001"}))
        self.assertEqual(len(self.events("NEW_CONFIRMED_TRACK")), 1)

    def test_proximity_event(self):
        for i in range(2):
            self.b.publish("sensor.detection.SEA", D("r1", 100 + i, 18.9, 72.8, {"mmsi": "419000001"}))
            self.b.publish("sensor.detection.SEA", D("r1", 100 + i, 18.905, 72.805, {"mmsi": "419000002"}))
        self.assertGreaterEqual(len(self.events("PROXIMITY")), 1)

    def test_entity_resolution_merges_on_shared_hard_identifier(self):
        g = InMemoryGraph(); o = OntologyService(InMemoryBus(), g)
        t1 = Track(track_id="T1", domain="SEA", lat=1, lon=1, identifiers={"mmsi": "419000009"})
        t2 = Track(track_id="T2", domain="SEA", lat=5, lon=5)                       # no ident yet -> separate entity
        o.on_track("x", t1.to_dict()); o.on_track("x", t2.to_dict())
        self.assertEqual(len([e for e in g.entities.values() if e.kind != "SENSOR"]), 2)
        t2.identifiers = {"mmsi": "419000009"}; o.on_track("x", t2.to_dict())       # identity learned later
        self.assertEqual(len([e for e in g.entities.values() if e.kind != "SENSOR"]), 1)
        self.assertEqual(len(o.resolver.merges), 1)
        survivor = next(e for e in g.entities.values() if e.kind != "SENSOR")
        self.assertEqual(len(survivor.aliases), 1)

    def test_track_lost_event(self):
        self.b.publish("sensor.detection.SEA", D("r1", 100, 18.9, 72.8))
        tr = list(self.o.resolver.track_to_entity)[0]
        self.b.publish(Topics.TRACK_LOST, {"track_id": tr, "origin_ingest_ts": 0})
        self.assertEqual(len(self.events("TRACK_LOST")), 1)


if __name__ == "__main__":
    unittest.main()
