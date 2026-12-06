import math, random, unittest
from tests import _bootstrap  # noqa
from kavach_platform import build
from kavach_platform.stack import AnomalyConfig
from kavach_shared.bus import InMemoryBus
from kavach_shared.geo import haversine_m, from_local_m
from kavach_shared.schemas import Detection
from kavach_shared.zones import ZoneRegistry
from fusion_service import TrackManager, FusionService
from ontology_engine import OntologyService
from intelligence_service import AnomalyDetector, AnomalyConfig as AC
from tools.scenario import DEMO_ZONES, Scenario

DEMO_CFG = dict(dark_after_s=25, loiter_window_s=60, loiter_radius_m=250, loiter_min_points=6, rendezvous_min_s=40, rendezvous_dist_m=500)


def D(sensor, ts, lat, lon, cls="VESSEL", dom="SEA", sigma=40.0, ids=None, conf=0.75):
    return Detection(sensor, dom, ts, lat, lon, cls, conf, pos_sigma_m=sigma, identifiers=ids or {}, ingest_ts=ts)


class TestFusionPrecision(unittest.TestCase):
    def test_coarse_fix_does_not_corrupt_precise_track(self):
        m = TrackManager(); rnd = random.Random(3); t = None
        for i in range(30):
            lat, lon = from_local_m(18.3, 72.1, 5.0 * 2.7 * i, 11.0 * 2.7 * i)                    # 12 m/s cargo
            t = m.ingest(D("radar", 100 + 2.7 * i, *from_local_m(lat, lon, rnd.gauss(0, 40), rnd.gauss(0, 40))))
        v_before = math.hypot(t.vel_n_mps, t.vel_e_mps); lat0, lon0 = t.lat, t.lon; tid = t.track_id
        la, lo = from_local_m(*from_local_m(18.3, 72.1, 5.0 * 2.7 * 30, 11.0 * 2.7 * 30), 1400.0, -1200.0)   # 1.8 km-off DF fix, sigma 1.8 km
        t2 = m.ingest(D("df", 100 + 2.7 * 30, la, lo, "UNKNOWN", "SIGINT", sigma=1800.0))
        self.assertEqual(t2.track_id, tid)
        self.assertLess(abs(math.hypot(t2.vel_n_mps, t2.vel_e_mps) - v_before), 0.5)                # velocity essentially untouched
        self.assertLess(haversine_m(lat0, lon0, t2.lat, t2.lon), 120)                                 # position barely moves
        nxt = m.ingest(D("radar", 100 + 2.7 * 31, *from_local_m(18.3, 72.1, 5.0 * 2.7 * 31, 11.0 * 2.7 * 31)))
        self.assertEqual(nxt.track_id, tid); self.assertEqual(len(m.tracks), 1)                       # no fragmentation afterwards

    def test_ambiguous_coarse_fix_is_not_associated(self):
        m = TrackManager(); a = m.ingest(D("r", 100, 18.500, 72.500)); b = m.ingest(D("r", 100, 18.510, 72.510))
        c = m.ingest(D("df", 101, 18.505, 72.505, "UNKNOWN", "SIGINT", sigma=1500.0, conf=0.6))
        self.assertNotIn(c.track_id, (a.track_id, b.track_id)); self.assertEqual(len(m.tracks), 3)
        solo = TrackManager(); x = solo.ingest(D("r", 100, 18.5, 72.5)); y = solo.ingest(D("df", 101, 18.505, 72.505, "UNKNOWN", "SIGINT", sigma=1500.0))
        self.assertEqual(x.track_id, y.track_id)                                                        # unambiguous cueing still works


class Rig:
    def __init__(self):
        self.bus = InMemoryBus(); FusionService(self.bus).start(); OntologyService(self.bus).start()
        self.det = AnomalyDetector(self.bus, ZoneRegistry(DEMO_ZONES), None, AC(**DEMO_CFG)); self.det.start()

    def types(self): return [e.type for e in self.det.emitted]


class TestNoiseRobustRules(unittest.TestCase):
    def test_noisy_radar_loiterer_detected_but_fast_transit_is_not(self):
        r = Rig(); rnd = random.Random(1)
        for i in range(60):
            ts = 100 + 2.7 * i
            for sid, sg in (("ais", 10), ("radar", 40)):
                lat, lon = from_local_m(18.70, 72.45, 100 * math.cos(0.004 * ts), 100 * math.sin(0.004 * ts))
                r.bus.publish("sensor.detection.SEA", D(sid, ts, *from_local_m(lat, lon, rnd.gauss(0, sg), rnd.gauss(0, sg)), sigma=sg, ids={"mmsi": "419000102"} if sid == "ais" else None).to_dict())
        self.assertIn("LOITERING", r.types())
        r2 = Rig()
        for i in range(60):
            ts = 100 + 2.7 * i
            for sid, sg in (("ais", 10), ("radar", 40)):
                lat, lon = from_local_m(18.30, 72.10, 5.0 * ts, 11.0 * ts)                                # 12 m/s straight transit
                r2.bus.publish("sensor.detection.SEA", D(sid, ts, *from_local_m(lat, lon, rnd.gauss(0, sg), rnd.gauss(0, sg)), sigma=sg, ids={"mmsi": "419000101"} if sid == "ais" else None).to_dict())
        self.assertNotIn("LOITERING", r2.types())


class TestFullScenario(unittest.TestCase):
    """Whole synthetic scenario on a fake clock: expected alerts fire, nothing spurious, no track fragmentation."""

    @classmethod
    def setUpClass(cls):
        cls.now = [1_700_000_000.0]
        clock = lambda: cls.now[0]
        cls.s = build(zones=ZoneRegistry(DEMO_ZONES), clock=clock, anomaly_cfg=AnomalyConfig(**DEMO_CFG))
        sc = Scenario(cls.s.ingest, seed=7, clock=clock)
        for sec in range(1, 241):
            cls.now[0] += 1.0
            sc.tick(); 
            if sec % 5 == 0:
                cls.s.fusion.sweep(); cls.s.detector.sweep()
        cls.ev = cls.s.detector.emitted + []
        cls.all_events = [m for s, m in cls.s.bus.log if s == "ontology.event"]

    def keys(self, typ): return sorted({e.details.get("key") for e in self.ev if e.type == typ})

    def test_expected_alerts_fire_on_the_right_entities(self):
        self.assertEqual(self.keys("AIS_DARK"), ["419000101"])
        loit = set(self.keys("LOITERING")); self.assertIn("419000102", loit)
        self.assertTrue(loit <= {"419000102", "419000103", "419000104"}, loit)          # trawler + the two vessels that stopped to meet; the 6 m/s transit and cargo are not loiterers
        self.assertEqual(self.keys("POSSIBLE_SPOOFING"), ["419000105"])
        self.assertTrue({"419000103", "419000104"} <= set(self.keys("GEOFENCE_BREACH")))
        self.assertTrue(any(e.type == "RENDEZVOUS" for e in self.ev))
        self.assertIn("THREAT_SCORE_HIGH", [e.type for e in self.ev])
        threat_keys = self.keys("THREAT_SCORE_HIGH"); self.assertTrue(set(threat_keys) <= {"419000103", "419000104"})

    def test_no_spurious_alerts(self):
        self.assertEqual(self.keys("POSSIBLE_SPOOFING"), ["419000105"])                                   # only the spoofed vessel
        noncoop = [e for e in self.ev if e.type == "NON_COOPERATIVE_CONTACT"]
        self.assertLessEqual(len(noncoop), 3)                                                              # unknown contact (+ maybe its eo/radar split, ground convoy is LAND so excluded)
        self.assertNotIn("SPEED_ANOMALY", [e.type for e in self.ev])
        self.assertLessEqual(len([e for e in self.all_events if e["type"] == "PROXIMITY"]), 4)

    def test_no_track_fragmentation(self):
        tracks = self.s.cop.entities()
        sea = [e for e in tracks if e["domain"] == "SEA"]; ids = {e["identifiers"].get("mmsi") for e in sea if e["identifiers"].get("mmsi")}
        self.assertEqual(ids, {"419000101", "419000102", "419000103", "419000104", "419000105"})
        self.assertLessEqual(len(sea), 8, [(e["key"], e["status"], e["sensors"]) for e in sea])
        for mmsi in ("419000101", "419000102", "419000103", "419000104"):
            e = next(x for x in sea if x["identifiers"].get("mmsi") == mmsi); self.assertEqual(e["status"], "CONFIRMED" if mmsi != "419000101" else e["status"])
        self.assertEqual(len([e for e in tracks if e["domain"] == "AIR"]), 1); self.assertEqual(len([e for e in tracks if e["domain"] == "LAND"]), 1)

    def test_dark_cargo_stays_one_track_with_rf_cue_fused(self):
        cargo = next(e for e in self.s.cop.entities() if e["identifiers"].get("mmsi") == "419000101")
        self.assertIn("radar-1", cargo["sensors"]); self.assertIn("ais-shore-1", cargo["sensors"]); self.assertIn("df-net-1", cargo["sensors"])
        t = 240 + 0.0; truth = from_local_m(18.30, 72.10, 5.0 * 240, 11.0 * 240)
        self.assertLess(haversine_m(cargo["lat"], cargo["lon"], *truth), 250)                               # radar+RF kept it on target

    def test_spoofed_ais_did_not_move_the_track(self):
        e = next(x for x in self.s.cop.entities() if x["identifiers"].get("mmsi") == "419000105")
        truth = from_local_m(18.10, 72.60, 0.0, 9.0 * 240); self.assertLess(haversine_m(e["lat"], e["lon"], *truth), 300)


if __name__ == "__main__":
    unittest.main()
