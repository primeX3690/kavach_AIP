import unittest, tempfile, os
from tests import _bootstrap  # noqa
from kavach_shared.bus import InMemoryBus, subject_matches
from kavach_shared.crypto import Signer, TrustStore, SignatureError, seal, unseal, FileKeyProvider
from kavach_shared.audit import AuditLog


class TestBus(unittest.TestCase):
    def test_wildcards(self):
        self.assertTrue(subject_matches("sensor.detection.>", "sensor.detection.SEA"))
        self.assertTrue(subject_matches("a.*.c", "a.b.c"))
        self.assertFalse(subject_matches("a.*.c", "a.b.c.d"))
        self.assertFalse(subject_matches("sensor.detection.>", "sensor.detection"))

    def test_failing_subscriber_goes_to_deadletter(self):
        b = InMemoryBus(); b.subscribe("x", lambda s, m: 1 / 0)
        got = []; b.subscribe("x", lambda s, m: got.append(m))
        b.publish("x", 1)
        self.assertEqual(got, [1]); self.assertEqual(len(b.dead_letters), 1)


class TestCrypto(unittest.TestCase):
    def setUp(self):
        self.s = Signer("k1"); self.t = TrustStore(); self.t.add("k1", self.s.public_bytes())

    def test_roundtrip_and_tamper(self):
        env = self.s.envelope({"a": 1}, "n", 1)
        self.assertEqual(self.t.verify(env), {"a": 1})
        env["payload"]["a"] = 2
        with self.assertRaises(SignatureError): self.t.verify(env)

    def test_unknown_and_revoked_key(self):
        other = Signer("k2")
        with self.assertRaises(SignatureError): self.t.verify(other.envelope({}, "n", 1))
        self.t.revoke("k1")
        with self.assertRaises(SignatureError): self.t.verify(self.s.envelope({}, "n", 2))

    def test_seal(self):
        k = os.urandom(32); blob = seal(k, b"frame", b"aad")
        self.assertEqual(unseal(k, blob, b"aad"), b"frame")
        with self.assertRaises(Exception): unseal(k, blob, b"other")

    def test_file_key_provider(self):
        kp = FileKeyProvider(tempfile.mkdtemp()); self.assertEqual(kp.get_key("a"), kp.get_key("a")); self.assertEqual(len(kp.get_key("a")), 32)


class TestAudit(unittest.TestCase):
    def test_chain_detects_tamper_and_deletion(self):
        s = Signer("a"); t = TrustStore(); t.add("a", s.public_bytes())
        log = AuditLog(signer=s)
        for i in range(4): log.record("u", "act", str(i))
        self.assertEqual(AuditLog.verify(log.entries, t), (True, None))
        e = [dict(x) for x in log.entries]; e[1]["actor"] = "evil"
        self.assertEqual(AuditLog.verify(e, t), (False, 1))
        del_e = [x for i, x in enumerate(log.entries) if i != 1]
        self.assertFalse(AuditLog.verify(del_e, t)[0])

    def test_persistence_continues_chain(self):
        p = os.path.join(tempfile.mkdtemp(), "audit.jsonl")
        AuditLog(p).record("u", "a"); l2 = AuditLog(p); l2.record("u", "b")
        self.assertEqual(AuditLog.verify(AuditLog(p).entries), (True, None))


if __name__ == "__main__":
    unittest.main()
