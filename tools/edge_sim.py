"""Synthetic field-node demonstration and offline telemetry samples.

Run after run_demo.py: python tools/edge_sim.py --hq http://127.0.0.1:8080
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional


def offline_demo_records(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """Return fictional AIS/ADS-B-like records for an offline UI/pipeline demo."""
    ts = time.time() if now is None else float(now)
    return [
        {"sensor_id": "demo-ais-1", "domain": "SEA", "ts": ts, "lat": 18.51, "lon": 72.83,
         "cls": "VESSEL", "confidence": 0.9, "pos_sigma_m": 30.0,
         "identifiers": {"mmsi": "419000900"}, "classification": "UNCLASSIFIED"},
        {"sensor_id": "demo-adsb-1", "domain": "AIR", "ts": ts, "lat": 19.07, "lon": 72.87,
         "cls": "AIRCRAFT", "confidence": 0.9, "pos_sigma_m": 60.0,
         "identifiers": {"icao": "800abc", "callsign": "DEMO01"}, "classification": "UNCLASSIFIED"},
    ]


def main() -> None:
    import argparse
    import sys

    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    sys.path.insert(0, root)
    import kavach_platform  # noqa: F401
    from kavach_shared.crypto import Signer
    from kavach_shared.schemas import Detection
    from edge_sync import Outbox
    from edge_ingestion import EdgeNode, HttpTransport, UdpLineReceiver, decode_nmea, encode_position_report
    from edge_ingestion.mavlink_swarm import DroneTelemetry, MavlinkSwarmIngester, encode_swarm_json
    from edge_ingestion.node import send_udp

    ap = argparse.ArgumentParser()
    ap.add_argument("--hq", default="http://127.0.0.1:8080")
    ap.add_argument("--key", default=os.path.join(root, ".demo-data", "edge-demo-1.key"))
    ap.add_argument("--db", default=os.path.join(root, ".demo-data", "edge-outbox.db"))
    ap.add_argument("--count", type=int, default=60)
    ap.add_argument("--swarm", action="store_true", help="also simulate MAVLink/SwarmOS drone swarm telemetry")
    args = ap.parse_args()
    with open(args.key, "rb") as key_file:
        signer = Signer.from_private_bytes("edge-demo-1", key_file.read())
    node = EdgeNode(Outbox(args.db, "edge-demo-1", signer), HttpTransport(args.hq.rstrip("/") + "/edge/ingest"))
    swarm_ingester = MavlinkSwarmIngester(lambda det: node.on_detection(det, priority=4))

    def handle(line, addr):
        if line.startswith("{") or line.startswith(("MAV,", "SWARM,")):
            swarm_ingester.handle_line(line, addr)
            return
        record = decode_nmea(line)
        node.on_detection(Detection("ais-edge-1", "SEA", time.time(), record["lat"], record["lon"],
                                    "VESSEL", 0.9, pos_sigma_m=15, identifiers={"mmsi": record["mmsi"]}), priority=5)

    receiver = UdpLineReceiver(handle)
    receiver.start()
    try:
        lat, lon = 18.15, 72.70
        for i in range(args.count):
            send_udp(encode_position_report(419000900, lat + 0.0006 * i, lon + 0.0004 * i, 12.0, 30.0), receiver.port)
            if args.swarm:
                for d_idx in range(3):
                    d_telem = DroneTelemetry(
                        drone_id=f"SWARM-UAV-{d_idx + 1}",
                        lat=18.48 + 0.002 * d_idx + 0.0005 * i,
                        lon=72.46 + 0.003 * d_idx + 0.0004 * i,
                        alt_m=140.0 + 15.0 * d_idx,
                        vel_n_mps=12.0, vel_e_mps=8.0,
                        battery_pct=max(10.0, 95.0 - i * 0.4),
                        link_jammed=(d_idx == 2 and i % 10 >= 6),
                        mission_state="RECON",
                        affiliation="HOSTILE" if d_idx == 2 else "FRIEND",
                    )
                    send_udp(encode_swarm_json(d_telem), receiver.port)
            time.sleep(1.0)
            if i % 5 == 4:
                print("[edge] queued=%d acked_this_sync=%d" % (len(node.outbox.pending()), node.sync()))
    finally:
        receiver.stop()
    print("[edge] final sync acked:", node.sync(), "still queued:", len(node.outbox.pending()))


if __name__ == "__main__":
    main()
