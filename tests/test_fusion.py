import unittest
from tests import _bootstrap  # noqa
from kavach_shared.bus import InMemoryBus
from kavach_shared.crypto import Signer, TrustStore
from kavach_shared.audit import AuditLog
from kavach_shared.schemas import Detection, Topics
from fusion_service import FusionService, TrackManager, TrackerConfig


def D(sensor, ts, lat, lon, cls="VESSEL", conf=0.7, dom="SEA", ids=None):
    return Detection(sensor, dom, ts, lat, lon, cls, conf, identifiers=ids or {})


class TestTracker(unittest.TestCase):
    def test_two_sensors_same_object_one_confirmed_track(self):
        m = TrackManager(); a = m.ingest(D("radar", 100, 18.9, 72.8)); c_before = a.confidence; b = m.ingest(D("eo", 102, 18.9003, 72.8002, conf=0.6))
        self.assertEqual(a.track_id, b.track_id); self.assertEqual(b.status, "CONFIRMED")
        self.assertGreater(b.confidence, c_before); self.assertEqual(sorted(b.sensors), ["eo", "radar"])

    def test_far_objects_stay_separate(self):
        m = TrackManager(); m.ingest(D("r", 100, 18.9, 72.8)); m.ingest(D("r", 100, 19.5, 73.5))
        self.assertEqual(len(m.tracks), 2)

    def test_incompatible_class_not_merged(self):
        m = TrackManager(); m.ingest(D("r", 100, 18.9, 72.8, "VESSEL")); m.ingest(D("r", 100, 18.9, 72.8, "AIRCRAFT", dom="AIR"))
        self.assertEqual(len(m.tracks), 2)

    def test_identifier_association_beats_gating(self):
        m = TrackManager(); a = m.ingest(D("ais", 100, 18.9, 72.8, ids={"mmsi": "419000001"}))
        b = m.ingest(D("ais", 160, 19.2, 73.1, ids={"mmsi": "419000001"}))      # far away, same MMSI
        self.assertEqual(a.track_id, b.track_id)

    def test_velocity_estimated_and_prediction_used(self):
        m = TrackManager(); t = None
        for i in range(8): t = m.ingest(D("r", 100 + 10 * i, 18.9 + 0.0001 * i * 1.0, 72.8, ids={"mmsi": "419000002"}))
        self.assertGreater(t.vel_n_mps, 0.3)

    def test_out_of_order_does_not_move_track_backwards(self):
        m = TrackManager(); t = m.ingest(D("r", 100, 18.9, 72.8, ids={"mmsi": "419000003"})); m.ingest(D("r", 110, 18.9005, 72.8, ids={"mmsi": "419000003"}))
        lat, last = t.lat, t.last_ts; m.ingest(D("r", 105, 18.9001, 72.8, ids={"mmsi": "419000003"}))
        self.assertEqual((t.lat, t.last_ts), (lat, last))

    def test_lifecycle_lost_then_dropped(self):
        m = TrackManager(TrackerConfig(lost_after_s=10, drop_after_s=60)); t = m.ingest(D("r", 100, 18.9, 72.8))
        self.assertEqual(len(m.sweep(120)), 1); self.assertEqual(t.status, "LOST")
        m.sweep(200); self.assertEqual(len(m.tracks), 0)

    def test_cross_domain_cueing(self):
        m = TrackManager(); a = m.ingest(D("radar", 100, 18.9, 72.8, "VESSEL")); b = m.ingest(D("sat", 101, 18.9002, 72.8, "UNKNOWN", dom="SPACE"))
        self.assertEqual(a.track_id, b.track_id); self.assertIn("SPACE", b.domains)


class TestOutlierGating(unittest.TestCase):
    def test_spoofed_jump_does_not_teleport_track_but_is_flagged(self):
        m = TrackManager(); t = None
        for i in range(4): t = m.ingest(D("ais", 100 + 6 * i, 18.5, 72.8, ids={"mmsi": "419000010"}))
        lat, lon, hits = t.lat, t.lon, t.hits
        t2 = m.ingest(D("ais", 124, 19.5, 72.8, ids={"mmsi": "419000010"}))               # 111 km in 6 s
        self.assertTrue(m.last_outlier); self.assertEqual((t2.lat, t2.lon, t2.hits), (lat, lon, hits))
        t3 = m.ingest(D("ais", 130, 18.5001, 72.8, ids={"mmsi": "419000010"})); self.assertFalse(m.last_outlier); self.assertGreater(t3.hits, hits)

    def test_long_gap_reacquisition_is_not_an_outlier(self):
        m = TrackManager(); m.ingest(D("ais", 100, 18.5, 72.8, ids={"mmsi": "419000011"}))
        m.ingest(D("ais", 100 + 3600, 18.5, 73.2, ids={"mmsi": "419000011"}))              # 42 km after one hour (~12 m/s) is plausible
        self.assertFalse(m.last_outlier)


class TestFusionServiceSecurity(unittest.TestCase):
    def test_unsigned_and_forged_rejected_when_trust_enforced(self):
        s = Signer("ing"); t = TrustStore(); t.add("ing", s.public_bytes()); audit = AuditLog()
        b = InMemoryBus(); svc = FusionService(b, trust=t, audit=audit); svc.start()
        b.publish("sensor.detection.SEA", D("r", 100, 18.9, 72.8).to_dict())                    # unsigned
        forged = Signer("ing").envelope(D("r", 100, 18.9, 72.8).to_dict(), "ingestion", 1)      # same key id, other key
        b.publish("sensor.detection.SEA", forged)
        good = s.envelope(D("r", 100, 18.9, 72.8).to_dict(), "ingestion", 2)
        b.publish("sensor.detection.SEA", good)
        self.assertEqual(svc.rejected, 2); self.assertEqual(len(svc.tracker.tracks), 1)
        self.assertEqual(len(audit.query(action="REJECT_DETECTION")), 2)


if __name__ == "__main__":
    unittest.main()
