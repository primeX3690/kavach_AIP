#!/usr/bin/env python3
"""One-command demo: full Kavach AIP stack + synthetic scenario + web COP on http://127.0.0.1:8080
DEV/DEMO ONLY: random demo passwords, plain HTTP on loopback, synthetic data. Use TLS (make_ssl_context) and real identity for anything else."""
import argparse
import math
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "services", "gis-tile-server", "src"))
from kavach_platform import build                                    # noqa: E402
from kavach_platform.stack import AnomalyConfig                      # noqa: E402
from kavach_shared.crypto import Signer                              # noqa: E402
from kavach_shared.zones import ZoneRegistry                         # noqa: E402
from kavach_shared.schemas import Detection, Topics, Track             # noqa: E402
from gateway_service.demo import seed_demo_users                     # noqa: E402
from gateway_service.auth.identity import totp                       # noqa: E402
from gateway_service.server import serve, make_ssl_context           # noqa: E402
from gis_tile_server.server import Handler as TileHandler, MBTiles    # noqa: E402
from edge_ingestion import OrbitalTLE                                 # noqa: E402
from ingestion_service.live_feeds import LiveFeeds                    # noqa: E402
from tools.scenario import DEMO_ZONES, Scenario, build_scenario     # noqa: E402


def start_tile_server(host, port, mbtiles_path):
    """Start the bundled, read-only basemap without Docker or external downloads."""
    handler = type("DemoTileHandler", (TileHandler,), {})
    handler.tiles = MBTiles(mbtiles_path)
    server = ThreadingHTTPServer((host, port), handler)
    thread = threading.Thread(target=server.serve_forever, name="demo-tiles", daemon=True)
    thread.start()
    return server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--scenario", default="indian_border_maritime_ops",
                    choices=["default", "indian_border_maritime_ops"],
                    help="synthetic multi-domain demo scenario")
    ap.add_argument("--no-sim", action="store_true", help="do not run the synthetic scenario")
    ap.add_argument("--no-tiles", action="store_true", help="do not start the bundled offline tile server")
    ap.add_argument("--tile-host", default="127.0.0.1")
    ap.add_argument("--tile-port", type=int, default=8090)
    ap.add_argument("--mbtiles", default=os.path.join(ROOT, "data", "mbtiles", "gshhg-global-demo.mbtiles"))
    ap.add_argument("--tls-cert"); ap.add_argument("--tls-key")
    ap.add_argument("--db-dir", default=os.path.join(ROOT, ".demo-data"))
    a = ap.parse_args()
    os.makedirs(a.db_dir, exist_ok=True)

    tile_server = None
    if not a.no_tiles:
        tile_server = start_tile_server(a.tile_host, a.tile_port, a.mbtiles)
        print(f"Offline basemap ready: http://{a.tile_host}:{a.tile_port}/metadata")

    cfg = AnomalyConfig(dark_after_s=25, loiter_window_s=60, loiter_radius_m=250, loiter_min_points=6, rendezvous_min_s=40, rendezvous_dist_m=500)
    s = build(zones=ZoneRegistry(DEMO_ZONES), history_path=os.path.join(a.db_dir, "history.db"), seen_path=os.path.join(a.db_dir, "seen.db"),
              audit_path=os.path.join(a.db_dir, "audit.jsonl"), frontend_dir=os.path.join(ROOT, "frontend"), anomaly_cfg=cfg)
    creds = seed_demo_users(s.users)

    edge = Signer("edge-demo-1")
    s.trust.add("edge-demo-1", edge.public_bytes())
    key_path = os.path.join(a.db_dir, "edge-demo-1.key")
    with open(key_path, "wb") as fh:
        fh.write(edge.private_bytes())
    os.chmod(key_path, 0o600)

    cred_path = os.path.join(a.db_dir, "demo_credentials.txt")
    with open(cred_path, "w") as fh:
        for u, (pw, secret) in creds.items():
            fh.write(f"{u}\t{pw}\t{secret}\n")
    os.chmod(cred_path, 0o600)
    print("\n=== KAVACH AIP DEMO (synthetic data, dev only) ===")
    print(f"{'user':<16}{'password':<14}{'TOTP secret (base32)':<34}scope")
    for u, (pw, secret) in creds.items():
        print(f"{u:<16}{pw:<14}{secret:<34}{','.join(sorted(s.users.users[u].units)) or '-'}")
    print("\nMFA code now:  python tools/totp.py <secret>        (e.g. joint_commander sees every force)")
    print(f"Credentials also saved to {cred_path}")

    if not a.no_sim:
        sc = build_scenario(a.scenario, s.ingest, a.seed)
        orbital = OrbitalTLE()
        balloon_started = time.time()
        # Seed offline Multi-INT layers (GEOINT change detections, SOCMINT chatter, Grid-OS substation)
        if s.geoint:
            s.geoint.ingest_demo_changes()
        if s.socmint:
            s.socmint.ingest_demo()
        if s.grid_bridge:
            s.grid_bridge.ingest_substation_alert({
                "substation_id": "MUM-COAST-220", "name": "Mumbai Coastal 220kV (DEMO)",
                "lat": 18.938, "lon": 72.835, "voltage_kv": 220.0, "load_pct": 88.0,
                "frequency_hz": 49.72, "status": "DEGRADED", "severity": "WARN",
                "summary": "Coastal substation voltage sag correlated with port drone activity",
            })

        def loop():
            n = 0
            while True:
                time.sleep(1.0)
                with s.lock:
                    sc.tick()
                    n += 1
                    now = time.time()
                    if n % 10 == 0:
                        orb_pos = orbital.positions()
                        for position in orb_pos:
                            s.bus.publish(Topics.TRACK_UPDATED, Track.from_dict(position).to_dict())
                        if s.geoint:
                            s.geoint.ingest_orbital_positions(orb_pos)
                    balloon = Track(
                        track_id="DEMO-WX-BALLOON-1", domain="HIGH_ALTITUDE_TELEMETRY",
                        lat=min(18.55, 18.39 + 0.0015 * (n % 200)), lon=72.79 + 0.02 * (0.5 + 0.5 * math.sin(n / 40.0)),
                        cls="WEATHER_BALLOON", confidence=0.9, status="CONFIRMED",
                        first_ts=balloon_started, last_ts=now, hits=n, pos_sigma_m=100.0,
                        sensors=["demo-weather-balloon"], domains=["HIGH_ALTITUDE_TELEMETRY"],
                        identifiers={"callsign": "DEMO-WX-1"}, classification="UNCLASSIFIED",
                        altitude_km=20.0, velocity_kms=0.01,
                    )
                    s.bus.publish(Topics.TRACK_UPDATED, balloon.to_dict())
                    if n % 5 == 0:
                        s.fusion.sweep(); s.detector.sweep()
        threading.Thread(target=loop, daemon=True).start()
        print(f"Scenario '{a.scenario}' running (dark vessel, rogue drone swarm, LEO satellite swath, GEOINT, SOCMINT, Grid-OS).")

    if os.environ.get("ENABLE_LIVE_FEEDS", "").lower() == "true":
        def accept_live_detection(detection):
            s.ingest.submit(Detection.from_dict, detection.to_dict())

        def feed_loop():
            import asyncio
            asyncio.run(LiveFeeds(accept_live_detection, enabled=True).run())

        threading.Thread(target=feed_loop, name="live-civil-feeds", daemon=True).start()
        print("Live civil telemetry requested; OpenSky and AISStream use synthetic fallback when unavailable.")

    ctx = make_ssl_context(a.tls_cert, a.tls_key) if a.tls_cert and a.tls_key else None
    srv = serve(s.app, a.host, a.port, ctx)
    print(f"\nOpen {'https' if ctx else 'http'}://{a.host}:{a.port}   (Ctrl+C to stop)\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if tile_server:
            tile_server.shutdown()
            tile_server.server_close()


if __name__ == "__main__":
    main()
