import json, os, tempfile, time, unittest
from tests import _bootstrap  # noqa
from kavach_platform import build
from kavach_shared.crypto import Signer
from kavach_shared.schemas import Detection
from kavach_shared.zones import Zone, ZoneRegistry
from edge_sync import Outbox, HybridLogicalClock
from edge_ingestion import EdgeNode
from gateway_service import totp, hash_password, verify_password, TokenService, AuthError, UserStore, RateLimiter

NOW = [1_700_000_000.0]
clock = lambda: NOW[0]


def req(app, method, path, token=None, body=None, ip="1.2.3.4", raw=None):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    b = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    r = app.handle(method, path, h, b, ip)
    return r.status, (json.loads(r.body) if r.body and r.headers.get("Content-Type", "").startswith("application/json") else r.body), r


class Base(unittest.TestCase):
    def setUp(self):
        NOW[0] = 1_700_000_000.0
        zones = ZoneRegistry([Zone("Z1", "Restricted ALPHA", "RESTRICTED", [(18.4, 72.7), (18.4, 72.9), (18.6, 72.9), (18.6, 72.7)], "CRITICAL")])
        self.s = build(zones=zones, clock=clock, frontend_dir=os.path.join(os.path.dirname(__file__), "..", "frontend"))
        self.sec = {}
        for name, roles, clr, comp, units in [("navy", {"ANALYST"}, "RESTRICTED", set(), {"NAVY"}), ("iaf", {"ANALYST"}, "SECRET", set(), {"IAF"}),
                                              ("cmd", {"COMMANDER"}, "SECRET", set(), {"JOINT"}), ("duty", {"DUTY_OFFICER"}, "SECRET", set(), {"JOINT"}),
                                              ("aud", {"AUDITOR"}, "RESTRICTED", set(), set()), ("admin", {"SYS_ADMIN"}, "TOP_SECRET", set(), {"JOINT"})]:
            self.sec[name] = self.s.users.add(name, "pw-" + name, roles, clr, comp, units)
        self.app = self.s.app

    def login(self, name):
        st, body, _ = req(self.app, "POST", "/api/login", body={"username": name, "password": "pw-" + name, "totp": totp(self.sec[name], clock())})
        self.assertEqual(st, 200, body); return body["token"]

    def feed_sea(self, mmsi="419000001", n=3, lat=18.5, lon=72.8):
        for i in range(n):
            self.s.ingest.submit(__import__("ingestion_service").normalize_generic, {"sensor_id": "ais-1", "domain": "SEA", "ts": NOW[0] - 5 + i, "lat": lat, "lon": lon, "cls": "VESSEL", "confidence": 0.9, "identifiers": {"mmsi": mmsi}})

    def feed_air(self, icao="800abc", n=3):
        for i in range(n):
            self.s.ingest.submit(__import__("ingestion_service").normalize_generic, {"sensor_id": "adsb-1", "domain": "AIR", "ts": NOW[0] - 5 + i, "lat": 19.0, "lon": 73.0, "cls": "AIRCRAFT", "confidence": 0.9, "identifiers": {"icao": icao}, "classification": "SECRET"})


class TestAuth(Base):
    def test_password_hashing_and_totp_rfc_vector(self):
        h = hash_password("x"); self.assertTrue(verify_password("x", h)); self.assertFalse(verify_password("y", h)); self.assertNotEqual(h, hash_password("x"))
        self.assertEqual(totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", t=59, digits=8), "94287082")

    def test_login_requires_password_and_totp(self):
        good = {"username": "navy", "password": "pw-navy", "totp": totp(self.sec["navy"], clock())}
        self.assertEqual(req(self.app, "POST", "/api/login", body=good)[0], 200)
        for bad in (dict(good, password="nope"), dict(good, totp="000000"), dict(good, username="ghost")):
            self.assertEqual(req(self.app, "POST", "/api/login", body=bad)[0], 401)

    def test_lockout_after_repeated_failures_even_with_right_creds(self):
        for _ in range(5): req(self.app, "POST", "/api/login", body={"username": "navy", "password": "bad", "totp": "000000"})
        good = {"username": "navy", "password": "pw-navy", "totp": totp(self.sec["navy"], clock())}
        self.assertEqual(req(self.app, "POST", "/api/login", body=good)[0], 401)
        NOW[0] += 301; good["totp"] = totp(self.sec["navy"], clock()); self.assertEqual(req(self.app, "POST", "/api/login", body=good)[0], 200)

    def test_tokens_tamper_expiry_revocation(self):
        tok = self.login("navy"); self.assertEqual(req(self.app, "GET", "/api/me", tok)[0], 200)
        v, p, sig = tok.split("."); self.assertEqual(req(self.app, "GET", "/api/me", f"{v}.{p}.{sig[:-2]}AA")[0], 401)
        self.assertEqual(req(self.app, "GET", "/api/me")[0], 401)
        req(self.app, "POST", "/api/logout", tok); self.assertEqual(req(self.app, "GET", "/api/me", tok)[0], 401)
        t2 = self.login("navy"); NOW[0] += 3601; self.assertEqual(req(self.app, "GET", "/api/me", t2)[0], 401)

    def test_login_audited_without_secrets(self):
        self.login("navy"); req(self.app, "POST", "/api/login", body={"username": "navy", "password": "SUPERSECRETGUESS", "totp": "1"})
        blob = json.dumps(self.s.audit.entries); self.assertIn("LOGIN", blob); self.assertNotIn("SUPERSECRETGUESS", blob)


class TestAccessControl(Base):
    def test_each_force_sees_only_its_domain_and_clearance(self):
        self.feed_sea(); self.feed_air()
        navy, iaf, cmd, admin = (self.login(x) for x in ("navy", "iaf", "cmd", "admin"))
        kinds = lambda tok: sorted({e["domain"] for e in req(self.app, "GET", "/api/state", tok)[1]["entities"]})
        self.assertEqual(kinds(navy), ["SEA"]); self.assertEqual(kinds(iaf), ["AIR"]); self.assertEqual(kinds(cmd), ["AIR", "SEA"])
        self.assertEqual(kinds(admin), [])                                   # sysadmin has no data-plane access

    def test_cross_domain_history_and_query_denied(self):
        self.feed_air(); navy = self.login("navy")
        self.assertEqual(req(self.app, "GET", "/api/history/800abc", navy)[0], 404)
        st, body, _ = req(self.app, "POST", "/api/query", navy, {"q": "show all aircraft"}); self.assertEqual(body["results"], [])
        st, body, _ = req(self.app, "POST", "/api/query", navy, {"q": "details of icao 800abc"}); self.assertEqual(body["results"], [])

    def test_events_filtered_like_entities(self):
        self.feed_sea(); self.feed_air()
        cmd, iaf = self.login("cmd"), self.login("iaf")
        evs = lambda tok: {e["details"].get("key") for e in req(self.app, "GET", "/api/state", tok)[1]["events"]}
        self.assertNotIn("419000001", evs(iaf)); self.assertIn("419000001", evs(cmd))

    def test_audit_endpoint_only_for_auditor_and_chain_verifies(self):
        self.feed_sea(); tok = self.login("navy"); aud = self.login("aud")
        self.assertEqual(req(self.app, "GET", "/api/audit/verify", tok)[0], 403)
        st, body, _ = req(self.app, "GET", "/api/audit/verify", aud); self.assertEqual((st, body["ok"]), (200, True)); self.assertGreaterEqual(body["entries"], 3)
        self.s.audit.entries[2]["actor"] = "tampered"; self.assertFalse(req(self.app, "GET", "/api/audit/verify", aud)[1]["ok"])


class TestActionsViaApi(Base):
    def test_two_person_rule_end_to_end_over_http(self):
        self.feed_sea(); navy, cmd, duty = self.login("navy"), self.login("cmd"), self.login("duty")
        ent = req(self.app, "GET", "/api/state", navy)[1]["entities"][0]["entity_id"]
        st, body, _ = req(self.app, "POST", "/api/actions", navy, {"kind": "REPORT_ESCALATE", "entity_id": ent, "justification": "AIS dark near zone"}); self.assertEqual(st, 201)
        rid = body["id"]
        self.assertEqual(req(self.app, "POST", f"/api/actions/{rid}/approve", navy)[0], 403)              # analyst can't approve
        self.assertEqual(req(self.app, "POST", f"/api/actions/{rid}/approve", cmd)[1]["status"], "PENDING")
        self.assertEqual(req(self.app, "POST", f"/api/actions/{rid}/approve", duty)[1]["status"], "APPROVED")
        self.assertTrue(any(s == "action.approved" for s, _ in self.s.bus.log))

    def test_weapon_kinds_rejected_and_invisible_entity_404(self):
        self.feed_sea(); self.feed_air(); navy = self.login("navy")
        ent = req(self.app, "GET", "/api/state", navy)[1]["entities"][0]["entity_id"]
        for kind in ("ENGAGE", "WEAPON_RELEASE"):
            self.assertEqual(req(self.app, "POST", "/api/actions", navy, {"kind": kind, "entity_id": ent, "justification": "x"})[0], 400)
        air = [e for e in self.s.cop.entities() if e["domain"] == "AIR"][0]["entity_id"]
        self.assertEqual(req(self.app, "POST", "/api/actions", navy, {"kind": "SENSOR_RETASK", "entity_id": air, "justification": "x"})[0], 404)


class TestStreamAndEdge(Base):
    def test_sse_receives_only_authorised_updates(self):
        navy, iaf = self.login("navy"), self.login("iaf")
        cn = req(self.app, "GET", "/api/stream?token=" + navy)[2].stream; ci = req(self.app, "GET", "/api/stream?token=" + iaf)[2].stream
        self.feed_sea(); self.feed_air()
        drain = lambda c: [d for k, d in iter(lambda: (c.q.get_nowait() if not c.q.empty() else (None, None)), (None, None)) if k == "track"]
        self.assertEqual({d["domain"] for d in drain(cn)}, {"SEA"}); self.assertEqual({d["domain"] for d in drain(ci)}, {"AIR"})

    def test_slow_client_never_blocks_pipeline(self):
        c = req(self.app, "GET", "/api/stream?token=" + self.login("cmd"))[2].stream
        for i in range(700): self.s.app.hub.push("track", {"i": i}, lambda s: True)
        self.assertLessEqual(c.q.qsize(), 500)

    def test_edge_ingest_end_to_end_with_late_data_and_forgery(self):
        edge = Signer("edge-9"); self.s.trust.add("edge-9", edge.public_bytes())
        ob = Outbox(os.path.join(tempfile.mkdtemp(), "o.db"), "edge-9", edge)
        old = NOW[0] - 3 * 86400                                          # 3-day-old store-and-forward data must still be accepted
        for i in range(3):
            ob.enqueue({"kind": "detection", "detection": Detection("uav-eo", "LAND", old + i, 25.0, 75.0, "VEHICLE", 0.8, ingest_ts=old).to_dict()})
        sent = lambda env: req(self.app, "POST", "/edge/ingest", body=env)[0] == 200
        self.assertEqual(ob.drain(sent), 3); self.assertEqual(len(self.s.cop.tracks), 1)
        forged = Signer("edge-9").envelope({"kind": "detection", "detection": {}}, "edge-9", 99)
        self.assertEqual(req(self.app, "POST", "/edge/ingest", body=forged)[0], 403)
        unknown = Signer("edge-unknown")                                   # key id never enrolled in the trust store
        self.assertEqual(req(self.app, "POST", "/edge/ingest", body=unknown.envelope({"kind": "detection"}, "edge-unknown", 1))[0], 403)

    def test_edge_duplicate_ack_is_idempotent(self):
        edge = Signer("edge-8"); self.s.trust.add("edge-8", edge.public_bytes())
        env = edge.envelope({"kind": "detection", "detection": Detection("e", "LAND", NOW[0], 25.0, 75.0, "VEHICLE", 0.8).to_dict()}, "edge-8", 1)
        self.assertEqual(req(self.app, "POST", "/edge/ingest", body=env)[1]["status"], "ACCEPTED"); self.assertEqual(req(self.app, "POST", "/edge/ingest", body=env)[1]["status"], "DUPLICATE")


class TestHardening(Base):
    def test_rate_limit_body_limit_bad_json_static_traversal_headers(self):
        s2 = build(clock=clock); s2.app.rate = RateLimiter(burst=3, per_s=0.0, clock=clock)
        codes = [req(s2.app, "POST", "/api/login", body={}, ip="9.9.9.9")[0] for _ in range(5)]; self.assertEqual(codes[-1], 429)
        self.assertEqual(req(self.app, "POST", "/api/login", raw=b"x" * 1_100_000)[0], 413)
        self.assertEqual(req(self.app, "POST", "/api/login", raw=b"{not json")[0], 400)
        for bad in ("/static/../kavach_platform/stack.py", "/static/..%2Fsecret", "/static/%2e%2e/x"): self.assertEqual(req(self.app, "GET", bad)[0], 404)
        st, _, r = req(self.app, "GET", "/healthz"); self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff"); self.assertEqual(r.headers["X-Frame-Options"], "DENY")

    def test_security_headers_csp_on_html(self):
        st, body, r = req(self.app, "GET", "/")
        if st == 200: self.assertIn("script-src 'self'", r.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
