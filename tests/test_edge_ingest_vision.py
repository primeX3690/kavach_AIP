import os, random, tempfile, threading, time, unittest, math
from tests import _bootstrap  # noqa
from kavach_shared.crypto import Signer, TrustStore, FileKeyProvider
from kavach_shared.geo import haversine_m
from edge_ingestion import (decode_nmea, encode_position_report, AisDecodeError, SbsParser, DFReport, locate, RFCorrelator,
                            EdgeNode, UdpLineReceiver)
from edge_ingestion.node import send_udp
from edge_sync import Outbox, HQReceiver
from edge_vision import (detect_hotspots, ThermalFrame, Camera, CameraPose, pixel_to_ground, nms, decode_yolov8, EdgeVisionPipeline)
from storage_service import LocalObjectStore


class TestAIS(unittest.TestCase):
    def test_known_real_sample(self):
        r = decode_nmea("!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5C")
        self.assertEqual(r["mmsi"], "477553000"); self.assertAlmostEqual(r["lat"], 47.58283, 4); self.assertAlmostEqual(r["lon"], -122.34583, 4)

    def test_roundtrip_including_southern_western_hemisphere(self):
        for lat, lon in ((18.9123, 72.8456), (-33.85, 151.2), (-12.5, -77.0), (0.0, 0.0)):
            r = decode_nmea(encode_position_report(419000101, lat, lon, 12.3, 87.5))
            self.assertAlmostEqual(r["lat"], lat, 5); self.assertAlmostEqual(r["lon"], lon, 5); self.assertEqual((r["sog_kn"], r["cog"]), (12.3, 87.5))

    def test_bad_checksum_and_garbage(self):
        s = encode_position_report(419000101, 1, 1)
        with self.assertRaises(AisDecodeError): decode_nmea(s[:-2] + "00")
        for bad in ("hello", "!AIVDM,1,1,,B,x*00", ""):
            with self.assertRaises(AisDecodeError): decode_nmea(bad)

    def test_position_not_available_and_multipart_ignored(self):
        self.assertIsNone(decode_nmea(encode_position_report(419000101, 91.0, 181.0)))        # 91/181 = "not available"
        body = "AIVDM,2,1,3,B,55P5TL01VIaAL@7WKO@mBplU@<PDhh000000001S;AJ::4A80?4i@E53,0"
        cs = 0
        for ch in body: cs ^= ord(ch)
        self.assertIsNone(decode_nmea(f"!{body}*{cs:02X}"))


class TestSBS(unittest.TestCase):
    def test_merges_callsign_and_position(self):
        p = SbsParser(clock=lambda: 5.0)
        self.assertIsNone(p.feed("MSG,1,1,1,800ABC,1,2026/11/11,10:00:00.000,2026/11/11,10:00:00.000,AI101,,,,,,,,,,,"))
        r = p.feed("MSG,3,1,1,800ABC,1,2026/11/11,10:00:01.000,2026/11/11,10:00:01.000,,35000,,,19.09,72.86,,,0,0,0,0")
        self.assertEqual((r["icao"], r["callsign"], round(r["alt_m"])), ("800abc", "AI101", 10668)); self.assertEqual((r["lat"], r["lon"]), (19.09, 72.86))
        for bad in ("garbage", "MSG,3,1,1,XYZ,1,,,,,,,,,1,2,,,,,,", "MSG,3,1,1,800ABC,1,,,,,,,,,99.0,72.0,,,,,,"):
            self.assertIsNone(p.feed(bad))


class TestRF(unittest.TestCase):
    def bearing(self, s_lat, s_lon, t_lat, t_lon):
        from kavach_shared.geo import to_local_m
        n, e = to_local_m(s_lat, s_lon, t_lat, t_lon); return math.degrees(math.atan2(e, n)) % 360

    def test_triangulation_accuracy_two_and_three_stations(self):
        tgt = (18.60, 72.60); st = [("A", 18.30, 72.40), ("B", 18.30, 72.90), ("C", 18.90, 72.50)]
        rep = lambda s, noise=0.0: DFReport(s[0], s[1], s[2], self.bearing(s[1], s[2], *tgt) + noise, 1.0, 156.8e6, 100.0)
        lat, lon, sig = locate([rep(st[0]), rep(st[1])]); self.assertLess(haversine_m(lat, lon, *tgt), 50); self.assertGreater(sig, 0)
        lat3, lon3, _ = locate([rep(st[0], 0.8), rep(st[1], -0.6), rep(st[2], 0.3)]); self.assertLess(haversine_m(lat3, lon3, *tgt), 3000)

    def test_degenerate_geometry_rejected(self):
        a = DFReport("A", 18.0, 72.0, 45.0, 1.0, 1e8, 0); b = DFReport("B", 18.1, 72.1, 45.5, 1.0, 1e8, 0)     # near-parallel
        self.assertIsNone(locate([a, b])); self.assertIsNone(locate([a, DFReport("A", 18.0, 72.0, 90.0, 1.0, 1e8, 0)]))

    def test_correlator_needs_two_stations_same_freq_in_window(self):
        c = RFCorrelator(); self.assertIsNone(c.add(DFReport("A", 18.3, 72.4, 45.0, 1.0, 156.8e6, 100.0)))
        self.assertIsNone(c.add(DFReport("B", 18.3, 72.9, 315.0, 1.0, 200.0e6, 101.0)))                        # other frequency
        fix = c.add(DFReport("B", 18.3, 72.9, 315.0, 1.0, 156.8e6, 101.0)); self.assertIsNotNone(fix)
        self.assertIsNone(RFCorrelator().add(DFReport("A", 18.3, 72.4, 45.0, 1.0, 156.8e6, 100.0)))


class TestEdgeEndToEnd(unittest.TestCase):
    def test_udp_receiver_to_outbox_to_hq_over_lossy_link(self):
        s = Signer("edge-7"); t = TrustStore(); t.add("edge-7", s.public_bytes()); got = []
        hq = HQReceiver(t, handlers={"detection": lambda payload, env: got.append(payload["detection"])})
        ob = Outbox(os.path.join(tempfile.mkdtemp(), "o.db"), "edge-7", s)
        link_up = [False]; node = EdgeNode(ob, type("T", (), {"send": lambda self, env: link_up[0] and hq.receive(env) in ("ACCEPTED", "DUPLICATE")})())
        from kavach_shared.schemas import Detection
        def handle(line, addr):
            r = decode_nmea(line); node.on_detection(Detection("ais-edge", "SEA", time.time(), r["lat"], r["lon"], "VESSEL", 0.9, identifiers={"mmsi": r["mmsi"]}))
        rx = UdpLineReceiver(handle); rx.start()
        try:
            for i in range(3): send_udp(encode_position_report(419000200 + i, 18.0 + i * 0.01, 72.0), rx.port)
            send_udp("garbage line", rx.port)
            for _ in range(50):
                if len(ob.pending()) == 3: break
                time.sleep(0.02)
        finally:
            rx.stop()
        self.assertEqual(len(ob.pending()), 3); self.assertEqual(node.sync(), 0); self.assertEqual(got, [])       # link down: nothing lost, nothing sent
        link_up[0] = True; self.assertEqual(node.sync(), 3); self.assertEqual(len(got), 3); self.assertEqual(hq.gaps("edge-7"), [])
        self.assertEqual(sorted(d["identifiers"]["mmsi"] for d in got), ["419000200", "419000201", "419000202"])

    def test_handler_failure_keeps_item_queued_then_succeeds(self):
        s = Signer("e"); t = TrustStore(); t.add("e", s.public_bytes()); fail = [True]
        def h(payload, env):
            if fail[0]: raise RuntimeError("bus down")
        hq = HQReceiver(t, handlers={"detection": h}); ob = Outbox(os.path.join(tempfile.mkdtemp(), "o.db"), "e", s)
        ob.enqueue({"kind": "detection", "detection": {}})
        self.assertEqual(ob.drain(lambda env: hq.receive(env) == "ACCEPTED"), 0); self.assertEqual(len(ob.pending()), 1)
        fail[0] = False; self.assertEqual(ob.drain(lambda env: hq.receive(env) == "ACCEPTED"), 1)

    def test_sqlite_seen_survives_hq_restart(self):
        from edge_sync import SqliteSeen
        p = os.path.join(tempfile.mkdtemp(), "seen.db"); s = Signer("e"); t = TrustStore(); t.add("e", s.public_bytes())
        env = s.envelope({"kind": "x"}, "e", 1)
        self.assertEqual(HQReceiver(t, seen=SqliteSeen(p)).receive(env), "ACCEPTED")
        hq2 = HQReceiver(t, seen=SqliteSeen(p)); self.assertEqual(hq2.receive(env), "DUPLICATE")
        self.assertEqual(hq2.receive(s.envelope({"kind": "y"}, "e", 1)), "REJECTED_TAMPER")


class TestVision(unittest.TestCase):
    def frame(self, hot=((20, 15), (50, 40)), w=80, h=60, seed=1):
        rnd = random.Random(seed); px = [20 + rnd.gauss(0, 0.5) for _ in range(w * h)]
        for cx, cy in hot:
            for dy in range(-2, 3):
                for dx in range(-2, 3): px[(cy + dy) * w + cx + dx] = 60.0
        return ThermalFrame(w, h, px)

    def test_detects_hotspots_with_subpixel_centroids_and_ignores_noise(self):
        b = detect_hotspots(self.frame()); self.assertEqual(len(b), 2)
        self.assertAlmostEqual(sorted(b, key=lambda x: x["cx"])[0]["cx"], 20, delta=0.3); self.assertTrue(all(x["confidence"] > 0.5 for x in b))
        self.assertEqual(detect_hotspots(self.frame(hot=())), [])
        with self.assertRaises(ValueError): detect_hotspots(ThermalFrame(10, 10, [0.0] * 5))

    def test_projection_geometry(self):
        cam = Camera(640, 480, 60, 45)
        lat, lon, rng, sig = pixel_to_ground(cam, CameraPose(18.0, 72.0, 100.0, 0, 90), 320, 240)       # nadir centre
        self.assertLess(haversine_m(lat, lon, 18.0, 72.0), 0.5); self.assertAlmostEqual(rng, 100, 0)
        lat, lon, _, _ = pixel_to_ground(cam, CameraPose(18.0, 72.0, 100.0, 90, 45), 320, 240)          # 45 deg down, heading east
        self.assertAlmostEqual(haversine_m(18.0, 72.0, lat, lon), 100.0, delta=1.0); self.assertGreater(lon, 72.0); self.assertAlmostEqual(lat, 18.0, 5)
        self.assertIsNone(pixel_to_ground(cam, CameraPose(18.0, 72.0, 100.0, 0, 10), 320, 0))            # above horizon
        a = pixel_to_ground(cam, CameraPose(18.0, 72.0, 100.0, 0, 90), 480, 240); self.assertGreater(a[1], 72.0)  # right of centre = east

    def test_nms_and_yolo_decode(self):
        self.assertEqual(nms([(0, 0, 10, 10), (1, 1, 11, 11), (50, 50, 60, 60)], [0.9, 0.8, 0.7]), [0, 2])
        import numpy as np
        out = np.zeros((6, 4)); out[:, 0] = (50, 50, 20, 20, 0.1, 0.9); out[:, 1] = (52, 51, 20, 20, 0.2, 0.8); out[:, 2] = (200, 200, 30, 30, 0.7, 0.1); out[:, 3] = (5, 5, 5, 5, 0.01, 0.02)
        d = decode_yolov8(out, 0.25, 0.45, ["boat", "plane"]); self.assertEqual(sorted(x["label"] for x in d), ["boat", "plane"])

    def test_pipeline_geolocates_signs_and_stores_frame(self):
        s = Signer("uav1"); d = tempfile.mkdtemp(); ob = Outbox(os.path.join(d, "o.db"), "uav1", s)
        store = LocalObjectStore(os.path.join(d, "o"), FileKeyProvider(os.path.join(d, "k")))
        pipe = EdgeVisionPipeline("thermal-uav1", Camera(80, 60, 50, 40), lambda f: [dict(b, label="HOTSPOT") for b in detect_hotspots(f)],
                                  EdgeNode(ob, None), "LAND", store, clock=lambda: 100.0)
        dets = pipe.process(self.frame(), CameraPose(18.5, 72.8, 120.0, 45, 60), frame_bytes=b"RAWFRAME")
        self.assertEqual(len(dets), 2); self.assertEqual(len(ob.pending()), 2)
        self.assertTrue(all(x.object_ref and store.get(x.object_ref) == b"RAWFRAME" for x in dets))
        self.assertTrue(all(10 < haversine_m(18.5, 72.8, x.lat, x.lon) < 2000 and x.pos_sigma_m > 0 for x in dets))


if __name__ == "__main__":
    unittest.main()
