import json
import os
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET

from tests import _bootstrap  # noqa: F401
from kavach_platform import build
from kavach_shared.bus import InMemoryBus
from kavach_shared.geo import latlon_to_mgrs, bearing_deg
from kavach_shared.schemas import Entity, Relationship, Topics
from kavach_shared.zones import ZoneRegistry
from edge_ingestion.mavlink_swarm import (
    DroneTelemetry, MavlinkSwarmIngester, encode_swarm_json, parse_mavlink_swarm_frame,
)
from ingestion_service import (
    SwarmOSBridge, GridOSBridge, MaritimeAirOSINT, GeointIngester, SocmintIngester,
    extract_socmint_entities,
)
from ontology_engine.graph_store import InMemoryGraph
from intelligence_service.aip import TacticalRAGEngine
from gateway_service.cop import entity_to_cot_xml
from gateway_service.demo import seed_demo_users
from gateway_service.auth.identity import totp
from tools.scenario import DEMO_ZONES, build_scenario


class TestGeoMgrs(unittest.TestCase):
    def test_mgrs_mumbai_format(self):
        m = latlon_to_mgrs(19.0760, 72.8777, precision=5)
        self.assertTrue(m.startswith("43Q"), msg=m)
        parts = m.split()
        self.assertEqual(len(parts), 4)
        self.assertEqual(len(parts[2]), 5)
        self.assertEqual(len(parts[3]), 5)

    def test_bearing_cardinal(self):
        self.assertAlmostEqual(bearing_deg(18.0, 72.0, 19.0, 72.0), 0.0, delta=0.5)
        self.assertAlmostEqual(bearing_deg(18.0, 72.0, 18.0, 73.0), 90.0, delta=0.5)


class TestMavlinkSwarmAndBridges(unittest.TestCase):
    def test_parse_json_and_csv_frames(self):
        t = DroneTelemetry("UAV-42", 18.51, 72.48, alt_m=150.0, battery_pct=78.5, link_jammed=True, mission_state="RECON", affiliation="HOSTILE")
        p = parse_mavlink_swarm_frame(encode_swarm_json(t))
        self.assertEqual(p.drone_id, "UAV-42")
        self.assertTrue(p.link_jammed)
        self.assertEqual(p.affiliation, "HOSTILE")
        p2 = parse_mavlink_swarm_frame("MAV,UAV-9,18.50,72.49,120,85,false,PATROL,GPS")
        self.assertEqual(p2.drone_id, "UAV-9")
        self.assertFalse(p2.link_jammed)

    def test_swarmos_and_gridos_bridges(self):
        bus = InMemoryBus()
        graph = InMemoryGraph()
        events = []
        bus.subscribe(Topics.EVENT, lambda s, m: events.append(m))
        swarm = SwarmOSBridge(bus, graph=graph)
        swarm.ingest_telemetry({"drone_id": "SW-1", "lat": 18.5, "lon": 72.5, "link_jammed": True,
                                "threat_detection": {"cls": "FAST_BOAT", "severity": "CRITICAL"}})
        self.assertIsNotNone(graph.get_entity("SWARM-SW-1"))
        self.assertTrue(any(e["type"] == "DRONE_LINK_JAMMED" for e in events))
        self.assertTrue(any(e["type"] == "SWARM_THREAT_DETECTION" for e in events))

        grid = GridOSBridge(bus, graph=graph)
        grid.ingest_substation_alert({"substation_id": "SUB-1", "name": "Test Sub", "lat": 18.501, "lon": 72.501,
                                      "severity": "CRITICAL", "status": "TRIPPED", "load_pct": 98.0})
        self.assertIsNotNone(graph.get_entity("FAC-GRID-SUB-1"))
        self.assertTrue(any(r.type == "NEAR_INFRASTRUCTURE" for r in graph.relationships("FAC-GRID-SUB-1")))


class TestMultiIntPipelines(unittest.TestCase):
    def test_maritime_air_osint_dark_gap_and_spoof(self):
        osint = MaritimeAirOSINT()
        t0 = 1000.0
        self.assertEqual(osint.observe({"domain": "SEA", "identifiers": {"mmsi": "419000111"}, "lat": 18.5, "lon": 72.5, "ts": t0}), [])
        # 45 min later, 100 km jump
        evs = osint.observe({"domain": "SEA", "identifiers": {"mmsi": "419000111"}, "lat": 19.5, "lon": 72.5, "ts": t0 + 2700})
        types = {e.type for e in evs}
        self.assertIn("OSINT_AIS_DARK_GAP", types)
        self.assertIn("OSINT_GPS_SPOOF_JUMP", types)

    def test_geoint_swath_and_socmint_linking(self):
        bus = InMemoryBus()
        graph = InMemoryGraph()
        graph.upsert_entity(Entity(entity_id="V-1", kind="VESSEL", label="DARK", attrs={"lat": 18.50, "lon": 72.50}, identifiers={"mmsi": "419000101"}))
        geoint = GeointIngester(bus=bus, graph=graph)
        swaths = geoint.ingest_orbital_positions([{"track_id": "SAT-1", "lat": 18.5, "lon": 72.5, "altitude_km": 550.0}])
        self.assertEqual(len(swaths[0]["polygon"]), 8)
        alerts = geoint.ingest_demo_changes()
        self.assertGreaterEqual(len(alerts), 2)

        soc = SocmintIngester(bus=bus, graph=graph)
        ent = extract_socmint_entities("Dark ship spotted at 18.50, 72.50 MMSI 419000101 near port")
        self.assertEqual(ent["coords"], (18.5, 72.5))
        self.assertIn("419000101", ent["mmsis"])
        soc.ingest_demo()
        self.assertTrue(any(r.type == "SOCMINT_REFERS_TO" for r in graph.relationships("V-1")))


class TestGraphTraversalAndApiUpgrades(unittest.TestCase):
    def test_k_hop_and_shortest_path(self):
        g = InMemoryGraph()
        for eid in ("A", "B", "C", "D"):
            g.upsert_entity(Entity(entity_id=eid, kind="OBJECT", label=eid))
        g.add_relationship(Relationship(src="A", dst="B", type="LINK"))
        g.add_relationship(Relationship(src="B", dst="C", type="LINK"))
        g.add_relationship(Relationship(src="C", dst="D", type="LINK"))
        self.assertEqual(g.find_path("A", "D", max_hops=4), ["A", "B", "C", "D"])
        sg = g.k_hop_subgraph("A", max_hops=2)
        node_ids = {n["id"] for n in sg["nodes"]}
        self.assertEqual(node_ids, {"A", "B", "C"})

    def test_gateway_cot_graph_sitrep_playbooks_and_border_scenario(self):
        s = build(zones=ZoneRegistry(DEMO_ZONES))
        creds = seed_demo_users(s.users)
        sc = build_scenario("indian_border_maritime_ops", s.ingest, seed=19)
        for _ in range(3):
            sc.tick()
        s.geoint.ingest_demo_changes()
        s.socmint.ingest_demo()

        pw, secret = creds["joint_commander"]
        resp = s.app.handle("POST", "/api/login", {}, json.dumps({"username": "joint_commander", "password": pw, "totp": totp(secret)}).encode())
        self.assertEqual(resp.status, 200)
        tok = json.loads(resp.body)["token"]
        hdr = {"Authorization": "Bearer " + tok}

        # CoT XML
        cot = s.app.handle("GET", "/api/cot", hdr)
        self.assertEqual(cot.status, 200)
        root = ET.fromstring(cot.body.decode("utf-8"))
        self.assertEqual(root.tag, "events")
        self.assertGreater(len(list(root)), 0)

        # Multi-INT layers
        layers = s.app.handle("GET", "/api/layers/int", hdr)
        self.assertEqual(layers.status, 200)
        ld = json.loads(layers.body)
        self.assertGreaterEqual(len(ld["geoint_alerts"]), 2)
        self.assertGreaterEqual(len(ld["socmint_reports"]), 3)

        # SITREP
        sr = s.app.handle("GET", "/api/sitrep", hdr)
        self.assertEqual(sr.status, 200)
        srd = json.loads(sr.body)
        self.assertTrue(srd["ok"])
        self.assertIn("SITREP", srd["sitrep"])

        # Playbooks
        pbs = s.app.handle("GET", "/api/playbooks", hdr)
        self.assertEqual(pbs.status, 200)
        ent_id = s.cop.entities()[0]["entity_id"]
        trig = s.app.handle("POST", "/api/playbooks/trigger", hdr,
                            json.dumps({"playbook_id": "DARK_VESSEL_RF_RESPONSE", "entity_id": ent_id, "justification": "test"}).encode())
        self.assertEqual(trig.status, 201)
        self.assertEqual(len(json.loads(trig.body)["created_action_ids"]), 3)

        # Graph & Replay
        gr = s.app.handle("GET", f"/api/graph/{ent_id}?hops=2", hdr)
        self.assertEqual(gr.status, 200)
        rp = s.app.handle("GET", "/api/replay?since_s=3600", hdr)
        self.assertEqual(rp.status, 200)

    def test_airgapped_pki_generator(self):
        from scripts.gen_airgapped_certs import generate_airgapped_pki
        with tempfile.TemporaryDirectory() as td:
            manifest = generate_airgapped_pki(td, services=["gateway-service", "fusion-service"], days=30)
            self.assertTrue(os.path.isfile(os.path.join(td, "ca.crt")))
            self.assertTrue(os.path.isfile(os.path.join(td, "gateway-service.crt")))
            self.assertTrue(os.path.isfile(os.path.join(td, "jwt.secret")))
            self.assertTrue(os.path.isfile(os.path.join(td, "totp.seed")))
            self.assertEqual(len(manifest["services"]), 2)

    def test_semantic_layer_and_mode_isolation_and_legacy_ontology(self):
        from ontology_engine.semantic_layer import SemanticOntologyLayer
        from kavach_shared.schemas import Track

        # 1. Semantic Ontology Layer
        sem = SemanticOntologyLayer()
        concepts = [c.name for c in sem.resolve_concepts("dark vessel near substation")]
        self.assertIn("Vessel", concepts)
        self.assertIn("Substation", concepts)
        compiled = sem.compile_intent_to_sql({"op": "list_events", "params": {"type": "AIS_DARK", "limit": 10}}, mode="DEFENSE_MODE")
        self.assertIn("SELECT event_id", compiled["sql"])
        self.assertEqual(compiled["tables"], ["events"])
        self.assertTrue(compiled["lineage"])

        # 2. Legacy MissileTrack / LaunchSite / OrbitalAsset in ontology
        s = build(zones=ZoneRegistry(DEMO_ZONES))
        creds = seed_demo_users(s.users)
        bm = Track(
            track_id="BM-DEMO-1", domain="BALLISTIC_MISSILE", lat=19.2, lon=72.9,
            cls="UNKNOWN", confidence=0.95, status="CONFIRMED", first_ts=100.0, last_ts=105.0,
            hits=3, pos_sigma_m=50.0, sensors=["radar-1"], domains=["BALLISTIC_MISSILE"],
            identifiers={"missile_id": "M-101", "launch_site_id": "SITE-ALPHA"},
            classification="SECRET", altitude_km=120.0, velocity_kms=2.4,
        )
        s.bus.publish(Topics.TRACK_UPDATED, bm.to_dict())
        s.geoint.ingest_demo_changes()
        s.socmint.ingest_demo()
        eid = s.ontology.resolver.track_to_entity["BM-DEMO-1"]
        self.assertEqual(s.ontology.graph.get_entity(eid).kind, "MissileTrack")
        self.assertIsNotNone(s.ontology.graph.get_entity("LS-SITE-ALPHA"))
        self.assertTrue(any(r.type == "LAUNCHED_FROM" for r in s.ontology.graph.relationships(eid)))

        # 3. DEFENSE_MODE vs CIVILIAN_SAFETY_MODE isolation
        pw_c, sec_c = creds["joint_commander"]
        r_c = s.app.handle("POST", "/api/login", {}, json.dumps({"username": "joint_commander", "password": pw_c, "totp": totp(sec_c)}).encode())
        tok_c = json.loads(r_c.body)["token"]
        st_c = json.loads(s.app.handle("GET", "/api/state", {"Authorization": "Bearer " + tok_c}).body)
        self.assertEqual(st_c["me"]["mode"], "DEFENSE_MODE")
        self.assertTrue(any(e["domain"] == "BALLISTIC_MISSILE" for e in st_c["entities"]))

        pw_p, sec_p = creds["police_analyst"]
        r_p = s.app.handle("POST", "/api/login", {}, json.dumps({"username": "police_analyst", "password": pw_p, "totp": totp(sec_p)}).encode())
        tok_p = json.loads(r_p.body)["token"]
        st_p = json.loads(s.app.handle("GET", "/api/state", {"Authorization": "Bearer " + tok_p}).body)
        self.assertEqual(st_p["me"]["mode"], "CIVILIAN_SAFETY_MODE")
        self.assertFalse(any(e["domain"] == "BALLISTIC_MISSILE" for e in st_p["entities"]))

        layers_p = json.loads(s.app.handle("GET", "/api/layers/int", {"Authorization": "Bearer " + tok_p}).body)
        self.assertEqual(layers_p["swaths"], [])
        self.assertEqual(layers_p["geoint_alerts"], [])
        self.assertGreaterEqual(len(layers_p["socmint_reports"]), 1)

        # 4. QueryExecutor attaches deterministic semantic SQL
        qr = json.loads(s.app.handle("POST", "/api/query", {"Authorization": "Bearer " + tok_c},
                                     json.dumps({"q": "show all vessels"}).encode()).body)
        self.assertTrue(qr["ok"])
        self.assertIn("semantic_sql", qr)
        self.assertIn("SELECT", qr["semantic_sql"]["sql"])


if __name__ == "__main__":
    unittest.main()
