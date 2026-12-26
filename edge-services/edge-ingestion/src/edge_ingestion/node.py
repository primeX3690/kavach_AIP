"""Edge node glue: detections -> signed outbox -> HTTP forward to HQ; plus a UDP line receiver for local drone/sensor feeds."""
from __future__ import annotations

import json
import socket
import socketserver
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional

from kavach_shared.schemas import Detection
from edge_sync import Outbox


class HttpTransport:
    """POSTs a signed envelope to HQ /edge/ingest. True only when HQ acknowledges ACCEPTED/DUPLICATE (so the item is safe to drop)."""

    def __init__(self, url: str, timeout: float = 5.0, ssl_context=None):
        self.url, self.timeout, self.ctx = url, timeout, ssl_context

    def send(self, env: Dict[str, Any]) -> bool:
        req = urllib.request.Request(self.url, data=json.dumps(env).encode(), headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as r:   # noqa: S310
                return r.status == 200 and json.loads(r.read()).get("status") in ("ACCEPTED", "DUPLICATE")
        except (urllib.error.URLError, OSError, ValueError):
            return False


class EdgeNode:
    def __init__(self, outbox: Outbox, transport, clock: Callable[[], float] = time.time):
        self.outbox, self.transport, self.clock = outbox, transport, clock

    def on_detection(self, det: Detection, priority: int = 5) -> int:
        return self.outbox.enqueue({"kind": "detection", "detection": det.to_dict()}, priority=priority)

    def sync(self, max_items: int = 100) -> int:
        """Call periodically / on link-up. Returns number of items acknowledged by HQ."""
        return self.outbox.drain(self.transport.send, max_items)


class UdpLineReceiver:
    """Receives newline-delimited records (NMEA, SBS-1 or JSON) from nearby sensors/UAVs and hands each line to `handler(line, addr)`."""

    def __init__(self, handler: Callable[[str, Any], None], host: str = "127.0.0.1", port: int = 0):
        outer = handler

        class _H(socketserver.BaseRequestHandler):
            def handle(self):
                data = self.request[0].decode("utf-8", "replace")
                for line in data.splitlines():
                    if line.strip():
                        try:
                            outer(line.strip(), self.client_address)
                        except Exception:  # noqa: BLE001  one bad line must not stop the receiver
                            pass

        self.server = socketserver.ThreadingUDPServer((host, port), _H)
        self.port = self.server.server_address[1]
        self._t: Optional[threading.Thread] = None

    def start(self) -> None:
        self._t = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._t.start()

    def stop(self) -> None:
        self.server.shutdown(); self.server.server_close()


def send_udp(line: str, port: int, host: str = "127.0.0.1") -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto((line + "\n").encode(), (host, port))


class SwarmUdpReceiver(UdpLineReceiver):
    """Convenience UDP receiver wired directly to MavlinkSwarmIngester."""

    def __init__(self, on_detection: Callable[[Detection], None], host: str = "127.0.0.1", port: int = 0,
                 sensor_id: str = "mavlink-swarm-1", on_jammed=None):
        from .mavlink_swarm import MavlinkSwarmIngester
        self.ingester = MavlinkSwarmIngester(on_detection, sensor_id=sensor_id, on_jammed=on_jammed)
        super().__init__(self.ingester.handle_line, host=host, port=port)
