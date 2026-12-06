import os
import sqlite3
import unittest
import sys
from PIL import Image
import io

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
sys.path.insert(0, os.path.join(ROOT, 'services', 'gis-tile-server', 'src'))
from gis_tile_server.server import MBTiles


class TestBundledDemoBasemap(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(ROOT, 'data', 'mbtiles', 'gshhg-global-demo.mbtiles')

    def test_dataset_metadata_and_coverage(self):
        self.assertTrue(os.path.isfile(self.path), 'bundled demo MBTiles missing')
        mb = MBTiles(self.path)
        self.assertEqual(mb.metadata.get('format'), 'png')
        self.assertEqual(mb.metadata.get('scheme'), 'tms')
        self.assertEqual(mb.metadata.get('minzoom'), '0')
        self.assertEqual(mb.metadata.get('maxzoom'), '2')
        self.assertIn('demo', mb.metadata.get('description', '').lower())
        self.assertIn('LGPL-3.0-or-later', mb.metadata.get('attribution', ''))

    def test_tile_matrix_and_png_decoding(self):
        mb = MBTiles(self.path)
        expected = sum((1 << z) ** 2 for z in range(3))
        with sqlite3.connect(self.path) as db:
            count = db.execute('SELECT COUNT(*) FROM tiles').fetchone()[0]
        self.assertEqual(count, expected)
        for z, x, y in [(0, 0, 0), (1, 0, 0), (1, 1, 1), (2, 2, 1)]:
            data = mb.tile(z, x, y)
            self.assertIsNotNone(data, (z, x, y))
            image = Image.open(io.BytesIO(data))
            self.assertEqual(image.size, (256, 256))
            self.assertEqual(image.format, 'PNG')

    def test_bundled_dataset_serves_real_tile_over_http(self):
        import threading
        import urllib.request
        from http.server import ThreadingHTTPServer
        from gis_tile_server.server import Handler
        Handler.tiles = MBTiles(self.path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urllib.request.urlopen(base + "/health") as response:
                self.assertEqual(response.status, 200)
            with urllib.request.urlopen(base + "/tiles/0/0/0.png") as response:
                payload = response.read()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers.get("Content-Type"), "image/png")
            image = Image.open(io.BytesIO(payload))
            self.assertEqual(image.size, (256, 256))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == '__main__':
    unittest.main()
