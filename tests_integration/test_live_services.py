"""Offline adapter contract checks, or real local integration checks when explicitly enabled.

Run:
  docker compose -f infrastructure/docker-compose.local.yml up -d
  pip install -r requirements-integrations.txt
  KAVACH_INTEGRATION=1 python -m unittest discover -s tests_integration -t . -v

Without KAVACH_INTEGRATION=1 each test uses a small in-process fake and does not
claim that an external service or user-supplied ONNX model was exercised.
"""
import base64
import io
import os
import socket
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import kavach_platform  # noqa
from kavach_shared.schemas import Entity, Relationship

LIVE = os.environ.get("KAVACH_INTEGRATION") == "1"


def wait_port(host, port, timeout=60):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2):
                return
        except OSError as exc:
            last = exc
            time.sleep(1)
    raise RuntimeError(f"service {host}:{port} did not become ready: {last}")


def fake_nats_modules():
    class StorageType:
        FILE = "FILE"

    class StreamConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Message:
        def __init__(self, subject, data):
            self.subject, self.data = subject, data
            self.acked = self.nacked = False

        async def ack(self):
            self.acked = True

        async def nak(self):
            self.nacked = True

    class JetStream:
        def __init__(self):
            self.subscription = None

        async def add_stream(self, config):
            return config

        async def update_stream(self, config):
            return config

        async def subscribe(self, pattern, cb, manual_ack):
            self.subscription = (pattern, cb)

        async def publish(self, subject, data):
            pattern, callback = self.subscription
            if subject.startswith(pattern[:-1]):
                await callback(Message(subject, data))

    class Connection:
        is_closed = False

        def __init__(self):
            self.js = JetStream()

        def jetstream(self):
            return self.js

        async def drain(self):
            self.is_closed = True

    connection = Connection()

    async def connect(url, **kwargs):
        return connection

    nats = types.ModuleType("nats")
    nats.connect = connect
    nats.__path__ = []
    js = types.ModuleType("nats.js")
    js.__path__ = []
    api = types.ModuleType("nats.js.api")
    api.StreamConfig, api.StorageType = StreamConfig, StorageType
    return {"nats": nats, "nats.js": js, "nats.js.api": api}


def fake_neo4j_module():
    state = {"entities": {}, "relationships": []}

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def run(self, query, **params):
            if query.startswith("MERGE (n:Entity"):
                node = state["entities"].setdefault(params["id"], {"id": params["id"]})
                node.update({"kind": params["kind"], "label": params["label"], "classification": params["cl"]})
                node.update(params["attrs"])
                return []
            if "point.distance" in query:
                results = []
                for node in state["entities"].values():
                    if node.get("id") != params["ex"] and "lat" in node and "lon" in node:
                        if abs(node["lat"] - params["la"]) < 0.01 and abs(node["lon"] - params["lo"]) < 0.01:
                            results.append({"n": dict(node)})
                return results
            if "RETURN n" in query:
                node = state["entities"].get(params["id"])
                return [{"n": dict(node)}] if node else []
            if "MERGE (a)-[x:REL" in query:
                state["relationships"].append({"s": params["s"], "d": params["d"], "t": params["t"], "ts": params["ts"]})
                return []
            if "x.type AS t" in query:
                return [{"s": row["s"], "d": row["d"], "t": row["t"], "ts": row["ts"]}
                        for row in state["relationships"] if params["id"] in (row["s"], row["d"])]
            return []

    class Driver:
        def session(self):
            return Session()

        def close(self):
            pass

    module = types.ModuleType("neo4j")
    module.GraphDatabase = types.SimpleNamespace(driver=lambda *args, **kwargs: Driver())
    return {"neo4j": module}


def fake_minio_module():
    objects = {}

    class Minio:
        def __init__(self, *args, **kwargs):
            pass

        def bucket_exists(self, bucket):
            return True

        def make_bucket(self, bucket):
            return None

        def put_object(self, bucket, name, data, length):
            objects[(bucket, name)] = data.read(length)

        def get_object(self, bucket, name):
            return io.BytesIO(objects[(bucket, name)])

    module = types.ModuleType("minio")
    module.Minio = Minio
    return {"minio": module}


def fake_hvac_module(key):
    class FakeClient:
        def __init__(self, **kwargs):
            self.sys = types.SimpleNamespace(list_mounted_secrets_engines=lambda: {"data": {"kavach/": {}}})
            self.secrets = types.SimpleNamespace(kv=types.SimpleNamespace(v2=types.SimpleNamespace(
                read_secret_version=lambda **params: {"data": {"data": {"key_b64": base64.b64encode(key).decode("ascii")}}}
            )))

        def is_authenticated(self):
            return True

    module = types.ModuleType("hvac")
    module.Client = FakeClient
    return {"hvac": module}


class TestNats(unittest.TestCase):
    def test_publish_subscribe_roundtrip(self):
        from kavach_shared.bus import NatsBus
        if not LIVE:
            got = []
            with patch.dict(sys.modules, fake_nats_modules()):
                bus = NatsBus()
                try:
                    bus.subscribe("kavach.test.>", lambda subject, message: got.append((subject, message)))
                    bus.publish("kavach.test.roundtrip", {"a": 1})
                finally:
                    bus.close()
            self.assertEqual(got, [("kavach.test.roundtrip", {"a": 1})])
            return
        host = os.environ.get("NATS_HOST", "127.0.0.1")
        port = int(os.environ.get("NATS_PORT", "4222"))
        wait_port(host, port)
        bus = NatsBus(os.environ.get("NATS_URL", f"nats://{host}:{port}")); got = []
        try:
            bus.subscribe("kavach.test.>", lambda s, m: got.append((s, m)))
            bus.publish("kavach.test.roundtrip", {"a": 1})
            deadline = time.monotonic() + 10
            while not got and time.monotonic() < deadline:
                bus._loop.run_until_complete(__import__("asyncio").sleep(0.05))
            self.assertEqual(got, [("kavach.test.roundtrip", {"a": 1})])
        finally:
            bus.close()


class TestNeo4j(unittest.TestCase):
    def test_graph_store_contract(self):
        from ontology_engine import Neo4jGraph
        if not LIVE:
            with patch.dict(sys.modules, fake_neo4j_module()):
                graph = Neo4jGraph("bolt://offline", "user", "password")
                try:
                    graph.upsert_entity(Entity("IT-1", "VESSEL", "t", {"lat": 18.5, "lon": 72.8}))
                    graph.upsert_entity(Entity("IT-2", "VESSEL", "u", {"lat": 18.5005, "lon": 72.8005}))
                    graph.add_relationship(Relationship("IT-1", "IT-2", "NEAR"))
                    self.assertEqual(graph.get_entity("IT-1").kind, "VESSEL")
                    self.assertTrue(any(entity.entity_id == "IT-2" for entity in graph.near(18.5, 72.8, 500, exclude="IT-1")))
                    self.assertTrue(any(rel.type == "NEAR" for rel in graph.relationships("IT-1")))
                finally:
                    graph.close()
            return
        wait_port("127.0.0.1", int(os.environ.get("NEO4J_BOLT_PORT", "7687")))
        g = Neo4jGraph(os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687"),
                       os.environ.get("NEO4J_USER", "neo4j"),
                       os.environ.get("NEO4J_PASSWORD", "dev-only-change-me"))
        try:
            g.upsert_entity(Entity("IT-1", "VESSEL", "t", {"lat": 18.5, "lon": 72.8}))
            g.upsert_entity(Entity("IT-2", "VESSEL", "u", {"lat": 18.5005, "lon": 72.8005}))
            g.add_relationship(Relationship("IT-1", "IT-2", "NEAR"))
            self.assertEqual(g.get_entity("IT-1").kind, "VESSEL")
            self.assertTrue(any(e.entity_id == "IT-2" for e in g.near(18.5, 72.8, 500, exclude="IT-1")))
            self.assertTrue(any(r.type == "NEAR" for r in g.relationships("IT-1")))
        finally:
            g.close()


class TestMinio(unittest.TestCase):
    def test_sealed_blob_roundtrip(self):
        import tempfile, uuid
        from kavach_shared.crypto import FileKeyProvider
        from storage_service import MinioObjectStore
        if not LIVE:
            with patch.dict(sys.modules, fake_minio_module()):
                store = MinioObjectStore("offline", "user", "password", FileKeyProvider(tempfile.mkdtemp()),
                                         bucket="offline", secure=False)
                self.assertEqual(store.get(store.put(b"frame")), b"frame")
            return
        wait_port("127.0.0.1", int(os.environ.get("MINIO_PORT", "9000")))
        bucket = "kavach-it-" + uuid.uuid4().hex[:12]
        s = MinioObjectStore(os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000"),
                             os.environ.get("MINIO_ACCESS_KEY", "kavach-dev"),
                             os.environ.get("MINIO_SECRET_KEY", "dev-only-change-me"),
                             FileKeyProvider(tempfile.mkdtemp()), bucket=bucket, secure=False)
        self.assertEqual(s.get(s.put(b"frame")), b"frame")


if __name__ == "__main__":
    unittest.main()


class TestVault(unittest.TestCase):
    def test_kv_v2_key_roundtrip(self):
        import os
        from kavach_shared.crypto import VaultKeyProvider
        if not LIVE:
            expected = os.urandom(32)
            with patch.dict(sys.modules, fake_hvac_module(expected)):
                self.assertEqual(VaultKeyProvider("http://offline", "token").get_key("test/key"), expected)
            return
        import base64
        import hvac
        wait_port("127.0.0.1", int(os.environ.get("VAULT_PORT", "8200")))
        url = os.environ.get("VAULT_ADDR", "http://127.0.0.1:8200")
        token = os.environ.get("VAULT_TOKEN", "dev-only-token")
        mount = os.environ.get("VAULT_KV_MOUNT", "kavach")
        client = hvac.Client(url=url, token=token)
        if not client.is_authenticated():
            self.fail("Vault authentication failed; check VAULT_ADDR / VAULT_TOKEN")
        mounts = client.sys.list_mounted_secrets_engines().get("data", {})
        if mount + "/" not in mounts:
            client.sys.enable_secrets_engine(backend_type="kv", path=mount, options={"version": "2"})
        name = "integration/" + __import__("uuid").uuid4().hex
        expected = os.urandom(32)
        client.secrets.kv.v2.create_or_update_secret(path=name, mount_point=mount,
            secret={"key_b64": base64.b64encode(expected).decode("ascii")})
        self.assertEqual(VaultKeyProvider(url, token, mount=mount).get_key(name), expected)


class TestOnnxModel(unittest.TestCase):
    def test_model_load_and_inference(self):
        import numpy as np
        from edge_vision import onnx_detector
        if not LIVE:
            session = types.SimpleNamespace(
                get_inputs=lambda: [types.SimpleNamespace(name="images")],
                run=lambda outputs, inputs: [object()],
            )
            module = types.ModuleType("onnxruntime")
            module.InferenceSession = lambda model, providers: session
            with patch.dict(sys.modules, {"onnxruntime": module}):
                with patch.object(onnx_detector, "decode_yolov8", return_value=[{"box": (1.0, 2.0, 3.0, 4.0)}]):
                    detector = onnx_detector.OnnxDetector("offline-mock.onnx")
                    detections = detector(np.zeros((480, 640, 3), dtype=np.uint8))
            self.assertEqual(detections, [{"box": (1.0, 2.0, 3.0, 4.0)}])
            return
        model = os.environ.get("KAVACH_ONNX_MODEL")
        if not model:
            self.skipTest("set KAVACH_ONNX_MODEL to a validated ONNX model")
        from edge_vision.onnx_detector import OnnxDetector
        self.assertTrue(os.path.isfile(model), f"ONNX model does not exist: {model}")
        detector = OnnxDetector(model, providers=[os.environ.get("KAVACH_ONNX_PROVIDER", "CPUExecutionProvider")])
        detections = detector(np.zeros((480, 640, 3), dtype=np.uint8))
        self.assertIsInstance(detections, list)
        for detection in detections:
            self.assertIn("box", detection)
            self.assertEqual(len(detection["box"]), 4)
