"""Frame + telemetry -> geolocated Detections -> signed outbox. Detector-agnostic: pass any callable returning
blobs ({'cx','cy','confidence','label'?}) such as detect_hotspots or OnnxDetector (convert boxes with `boxes_to_blobs`)."""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional

from kavach_shared.schemas import Detection

from .geo_project import Camera, CameraPose, pixel_to_ground


def boxes_to_blobs(dets: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"cx": (d["box"][0] + d["box"][2]) / 2, "cy": (d["box"][1] + d["box"][3]) / 2, "confidence": d["score"], "label": d["label"]} for d in dets]


class EdgeVisionPipeline:
    def __init__(self, sensor_id: str, camera: Camera, detector: Callable[[Any], List[Dict[str, Any]]], node,
                 domain: str = "LAND", object_store=None, clock: Callable[[], float] = time.time, min_conf: float = 0.3):
        self.sensor_id, self.camera, self.detector, self.node = sensor_id, camera, detector, node
        self.domain, self.store, self.clock, self.min_conf = domain, object_store, clock, min_conf

    def process(self, frame: Any, pose: CameraPose, ts: Optional[float] = None, frame_bytes: Optional[bytes] = None) -> List[Detection]:
        ts = self.clock() if ts is None else ts
        ref = self.store.put(frame_bytes, {"sensor": self.sensor_id, "ts": ts}) if (self.store and frame_bytes) else None
        out: List[Detection] = []
        for b in self.detector(frame):
            if b["confidence"] < self.min_conf:
                continue
            g = pixel_to_ground(self.camera, pose, b["cx"], b["cy"])
            if g is None:
                continue
            lat, lon, _rng, sigma = g
            det = Detection(self.sensor_id, self.domain, ts, lat, lon, cls=b.get("label", "UNKNOWN"), confidence=float(b["confidence"]),
                            pos_sigma_m=sigma, object_ref=ref, ingest_ts=self.clock())
            self.node.on_detection(det, priority=3 if b["confidence"] > 0.8 else 5)
            out.append(det)
        return out
