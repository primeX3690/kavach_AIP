import os
import sqlite3
import tempfile
import unittest
import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'services', 'gis-tile-server', 'src'))
from gis_tile_server.server import MBTiles

class TestMBTiles(unittest.TestCase):
    def test_xyz_to_tms_lookup_and_bounds(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "test.mbtiles")
            db = sqlite3.connect(p)
            db.executescript("CREATE TABLE metadata (name TEXT, value TEXT); CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);")
            db.execute("INSERT INTO metadata VALUES ('name','test')")
            # z=1, XYZ y=0 maps to TMS row=1
            db.execute("INSERT INTO tiles VALUES (1,0,1,?)", (sqlite3.Binary(b'pngbytes'),))
            db.commit(); db.close()
            mb = MBTiles(p)
            self.assertEqual(mb.tile(1,0,0), b'pngbytes')
            self.assertIsNone(mb.tile(1,0,1))
            self.assertIsNone(mb.tile(1,2,0))
            self.assertEqual(mb.metadata['name'], 'test')

    def test_rejects_non_mbtiles(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "bad.db")
            sqlite3.connect(p).close()
            with self.assertRaises(ValueError): MBTiles(p)

if __name__ == '__main__': unittest.main()

class TestMBTilesHTTP(unittest.TestCase):
    def test_health_metadata_and_tile_http_endpoints(self):
        import json
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from gis_tile_server.server import Handler
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "http.mbtiles")
            db = sqlite3.connect(p)
            db.executescript("CREATE TABLE metadata (name TEXT, value TEXT); CREATE TABLE tiles (zoom_level INTEGER, tile_column INTEGER, tile_row INTEGER, tile_data BLOB);")
            db.execute("INSERT INTO metadata VALUES ('name','HTTP fixture')")
            db.execute("INSERT INTO tiles VALUES (0,0,0,?)", (sqlite3.Binary(b'fixture-tile'),))
            db.commit(); db.close()
            Handler.tiles = MBTiles(p)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
            base = f"http://127.0.0.1:{server.server_port}"
            try:
                with urllib.request.urlopen(base + "/health") as r:
                    self.assertEqual(r.status, 200)
                    self.assertTrue(json.loads(r.read())["ok"])
                with urllib.request.urlopen(base + "/metadata") as r:
                    self.assertEqual(json.loads(r.read())["name"], "HTTP fixture")
                with urllib.request.urlopen(base + "/tiles/0/0/0.png") as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.read(), b"fixture-tile")
                    self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "*")
            finally:
                server.shutdown(); server.server_close(); thread.join(timeout=2)


class TestBundledAirGappedTileStartup(unittest.TestCase):
    def test_demo_tile_server_serves_bundled_dataset_without_network(self):
        import json
        import urllib.request
        from run_demo import start_tile_server

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        mbtiles_path = os.path.join(root, "data", "mbtiles", "gshhg-global-demo.mbtiles")
        server = start_tile_server("127.0.0.1", 0, mbtiles_path)
        base = "http://127.0.0.1:%d" % server.server_port
        try:
            with urllib.request.urlopen(base + "/health", timeout=5) as response:
                self.assertTrue(json.loads(response.read())["ok"])
            with urllib.request.urlopen(base + "/metadata", timeout=5) as response:
                self.assertIn("name", json.loads(response.read()))
            with urllib.request.urlopen(base + "/tiles/0/0/0.png", timeout=5) as response:
                self.assertEqual(response.status, 200)
                self.assertTrue(response.read())
        finally:
            server.shutdown()
            server.server_close()
