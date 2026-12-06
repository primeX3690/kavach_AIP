import unittest
from tests import _bootstrap  # noqa
from kavach_shared.bus import InMemoryBus
from kavach_shared.schemas import Detection, Topics
from kavach_shared.zones import Zone, ZoneRegistry
from fusion_service import FusionService
from ontology_engine import OntologyService
from intelligence_service import AnomalyDetector, AnomalyConfig, RouteRegistry

BOX = [(18.0, 72.0), (18.0, 72.2), (18.2, 72.2), (18.2, 72.0)]


class Rig:
    def __init__(self, zones=None, routes=None, cfg=None):
        self.bus = InMemoryBus(); FusionService(self.bus).start(); OntologyService(self.bus).start()
        self.det = AnomalyDetector(self.bus, ZoneRegistry(zones or []), routes, cfg); self.det.start()

    def feed(self, sensor, ts, lat, lon, ids=None, cls="VESSEL", dom="SEA", conf=0.8):
        d = Detection(sensor, dom, ts, lat, lon, cls, conf, identifiers=ids or {}, ingest_ts=ts)
        self.bus.publish(f"sensor.detection.{dom}", d.to_dict())

    def types(self): return [e.type for e in self.det.emitted]


class TestAnomaly(unittest.TestCase):
    def test_geofence_breach_once_and_rearms(self):
        small = [(18.000, 72.0), (18.000, 72.02), (18.010, 72.02), (18.010, 72.0)]          # 1.1 km tall box
        r = Rig([Zone("Z1", "Restricted ALPHA", "RESTRICTED", small, "CRITICAL")])
        lats = [17.990 + 0.002 * i for i in range(16)] + [18.020 - 0.002 * i for i in range(1, 16)] + [17.990 + 0.002 * i for i in range(1, 16)]
        for i, lat in enumerate(lats): r.feed("ais", 100 + 10 * i, lat, 72.01, {"mmsi": "419000001"})     # realistic ~22 m/s transits
        self.assertEqual(r.types().count("GEOFENCE_BREACH"), 3)          # one alert per ENTRY: north-bound, south-bound re-entry, north-bound again
        ev = [e for e in r.det.emitted if e.type == "GEOFENCE_BREACH"][0]; self.assertEqual(ev.severity, "CRITICAL")
        self.assertNotIn("POSSIBLE_SPOOFING", r.types())

    def test_loitering(self):
        r = Rig()
        for i in range(14): r.feed("ais", 100 + 50 * i, 18.50 + 0.0001 * (i % 2), 72.80, {"mmsi": "419000002"})
        self.assertIn("LOITERING", r.types())

    def test_moving_vessel_not_loitering(self):
        r = Rig()
        for i in range(14): r.feed("ais", 100 + 50 * i, 18.50 + 0.002 * i, 72.80, {"mmsi": "419000003"})
        self.assertNotIn("LOITERING", r.types())

    def test_ais_dark_and_resumed(self):
        r = Rig()
        for i in range(4): r.feed("ais", 100 + 10 * i, 18.5 + 0.0005 * i, 72.8, {"mmsi": "419000004"})
        for i in range(1, 30): r.feed("radar", 130 + 20 * i, 18.5015 + 0.0006 * i, 72.8)           # AIS stops, radar continues
        r.det.sweep(now=130 + 20 * 29)
        self.assertIn("AIS_DARK", r.types()); self.assertEqual(r.types().count("AIS_DARK"), 1)
        t = r.det.last_track["419000004"]
        r.feed("ais", 130 + 20 * 29 + 5, t.lat, t.lon, {"mmsi": "419000004"})
        self.assertIn("AIS_RESUMED", r.types())

    def test_dark_not_raised_in_port(self):
        port = Zone("P1", "Port X", "PORT", [(18.4, 72.7), (18.4, 72.9), (18.6, 72.9), (18.6, 72.7)])
        r = Rig([port])
        for i in range(4): r.feed("ais", 100 + 10 * i, 18.5, 72.8, {"mmsi": "419000005"})
        for i in range(1, 12): r.feed("radar", 130 + 20 * i, 18.5, 72.8)
        r.det.sweep(now=130 + 20 * 11); self.assertNotIn("AIS_DARK", r.types())

    def test_non_cooperative_contact(self):
        r = Rig()
        r.feed("radar", 100, 18.9, 72.8); r.feed("eo", 102, 18.9002, 72.8001)
        self.assertIn("NON_COOPERATIVE_CONTACT", r.types())

    def test_spoofing_jump(self):
        r = Rig()
        for i in range(3): r.feed("ais", 100 + 10 * i, 18.5, 72.8, {"mmsi": "419000006"})
        r.feed("ais", 130, 19.5, 72.8, {"mmsi": "419000006"})                                    # 111 km in 10 s
        self.assertIn("POSSIBLE_SPOOFING", r.types())

    def test_route_deviation(self):
        routes = RouteRegistry(); routes.set_route("419000007", [(18.0, 72.0), (18.0, 73.0)], 1000)
        r = Rig(routes=routes)
        for i in range(3): r.feed("ais", 100 + 10 * i, 18.0, 72.5, {"mmsi": "419000007"})
        self.assertNotIn("ROUTE_DEVIATION", r.types())
        for i in range(1, 9): r.feed("ais", 120 + 10 * i, 18.0 + 0.002 * i, 72.5, {"mmsi": "419000007"})      # drifts north ~22 m/s
        self.assertIn("ROUTE_DEVIATION", r.types()); self.assertEqual(r.types().count("ROUTE_DEVIATION"), 1)

    def test_rendezvous_and_compound_threat(self):
        zone = Zone("Z", "Restricted ALPHA", "RESTRICTED", [(18.45, 72.75), (18.45, 72.85), (18.55, 72.85), (18.55, 72.75)], "WARN")
        r = Rig([zone])
        for i in range(12):                                          # two vessels meeting inside the restricted zone, stopped
            r.feed("ais", 100 + 40 * i, 18.500, 72.800, {"mmsi": "419000008"})
            r.feed("ais", 100 + 40 * i, 18.502, 72.801, {"mmsi": "419000009"})
        self.assertIn("RENDEZVOUS", r.types()); self.assertIn("GEOFENCE_BREACH", r.types())
        self.assertIn("THREAT_SCORE_HIGH", r.types())
        threat = [e for e in r.det.emitted if e.type == "THREAT_SCORE_HIGH"][0]
        self.assertEqual(threat.severity, "CRITICAL"); self.assertGreaterEqual(threat.details["score"], 6)

    def test_alert_events_reference_entity_and_carry_explanation(self):
        r = Rig()
        r.feed("radar", 100, 18.9, 72.8); r.feed("eo", 102, 18.9002, 72.8001)
        ev = [e for e in r.det.emitted if e.type == "NON_COOPERATIVE_CONTACT"][0]
        self.assertTrue(ev.entity_ids[0].startswith("E-")); self.assertEqual(ev.details["rule"], "NON_COOPERATIVE_CONTACT")


if __name__ == "__main__":
    unittest.main()
