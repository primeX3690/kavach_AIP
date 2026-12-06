"""Read-only MBTiles HTTP server for offline raster basemaps.

This serves only operator-supplied MBTiles files; it never downloads map data.
"""
from __future__ import annotations
import argparse
from contextlib import closing
import json
import mimetypes
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote


class MBTiles:
    def __init__(self, path: str):
        self.path = Path(path).resolve()
        if not self.path.is_file():
            raise FileNotFoundError(f"MBTiles file not found: {self.path}")
        self._validate()

    def _connect(self):
        db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db

    def _validate(self):
        with closing(self._connect()) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "tiles" not in tables or "metadata" not in tables:
                raise ValueError("Invalid MBTiles: expected metadata and tiles tables")
            cols = {r[1] for r in db.execute("PRAGMA table_info(tiles)")}
            if not {"zoom_level", "tile_column", "tile_row", "tile_data"} <= cols:
                raise ValueError("Invalid MBTiles tiles schema")
            self.metadata = {r["name"]: r["value"] for r in db.execute("SELECT name,value FROM metadata")}

    def tile(self, z: int, x: int, y_xyz: int):
        if z < 0 or z > 22:
            return None
        n = 1 << z
        if x < 0 or x >= n or y_xyz < 0 or y_xyz >= n:
            return None
        # MBTiles stores TMS rows; URL uses XYZ rows.
        y_tms = n - 1 - y_xyz
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level=? AND tile_column=? AND tile_row=?",
                (z, x, y_tms),
            ).fetchone()
        return bytes(row[0]) if row else None


class Handler(BaseHTTPRequestHandler):
    tiles: MBTiles | None = None

    def do_GET(self):
        path = unquote(self.path.split("?", 1)[0])
        if path in ("/health", "/healthz"):
            body = json.dumps({"ok": True, "tileset": self.tiles.metadata.get("name", self.tiles.path.name)}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers(); self.wfile.write(body)
            return
        if path == "/metadata":
            body = json.dumps(self.tiles.metadata).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "public, max-age=300")
            self.end_headers(); self.wfile.write(body)
            return
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[0] == "tiles" and parts[3].endswith((".png", ".jpg", ".jpeg")):
            try:
                z, x = int(parts[1]), int(parts[2])
                y = int(parts[3].rsplit(".", 1)[0])
                data = self.tiles.tile(z, x, y)
            except (ValueError, OverflowError):
                data = None
            if data is not None:
                ext = parts[3].rsplit(".", 1)[1].lower()
                mime = "image/png" if ext == "png" else "image/jpeg"
                self.send_response(200); self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=86400, immutable")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers(); self.wfile.write(data); return
        self.send_error(404, "Tile not found")

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args))


def main():
    ap = argparse.ArgumentParser(description="Read-only offline MBTiles server")
    ap.add_argument("--mbtiles", default=os.environ.get("MBTILES_PATH", "/data/gshhg-global-demo.mbtiles"))
    ap.add_argument("--host", default=os.environ.get("TILE_HOST", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("TILE_PORT", "8090")))
    args = ap.parse_args()
    Handler.tiles = MBTiles(args.mbtiles)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Serving {Handler.tiles.path} on http://{args.host}:{args.port}; metadata={Handler.tiles.metadata}")
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close()


if __name__ == "__main__":
    main()
