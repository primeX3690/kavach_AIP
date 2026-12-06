"""Classical thermal hotspot detector (no GPU/ML needed): adaptive threshold + connected components.
Runs on the weakest rugged laptop; used as the always-on fallback next to the INT8 neural detector."""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence


@dataclass
class ThermalFrame:
    width: int
    height: int
    pixels: Sequence[float]            # row-major, e.g. degrees C or raw counts

    def at(self, x: int, y: int) -> float:
        return self.pixels[y * self.width + x]


def detect_hotspots(frame: ThermalFrame, k_sigma: float = 4.0, min_area: int = 3, max_area: int = 5000,
                    abs_min: Optional[float] = None) -> List[Dict]:
    n = frame.width * frame.height
    if n == 0 or len(frame.pixels) != n:
        raise ValueError("frame size mismatch")
    mean = sum(frame.pixels) / n
    var = sum((p - mean) ** 2 for p in frame.pixels) / n
    std = math.sqrt(var) or 1e-9
    thr = mean + k_sigma * std
    if abs_min is not None:
        thr = max(thr, abs_min)
    w, h = frame.width, frame.height
    seen = bytearray(n)
    blobs: List[Dict] = []
    for start in range(n):
        if seen[start] or frame.pixels[start] < thr:
            continue
        q, comp = deque([start]), []
        seen[start] = 1
        while q:
            i = q.popleft()
            comp.append(i)
            x, y = i % w, i // w
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    nx, ny = x + dx, y + dy
                    if (dx or dy) and 0 <= nx < w and 0 <= ny < h:
                        j = ny * w + nx
                        if not seen[j] and frame.pixels[j] >= thr:
                            seen[j] = 1
                            q.append(j)
        if not (min_area <= len(comp) <= max_area):
            continue
        xs, ys = [i % w for i in comp], [i // w for i in comp]
        wts = [frame.pixels[i] - thr + 1e-9 for i in comp]
        sw = sum(wts)
        peak = max(frame.pixels[i] for i in comp)
        contrast = (peak - mean) / std
        blobs.append({"cx": sum(x * wt for x, wt in zip(xs, wts)) / sw, "cy": sum(y * wt for y, wt in zip(ys, wts)) / sw,
                      "area": len(comp), "peak": peak, "bbox": (min(xs), min(ys), max(xs), max(ys)),
                      "confidence": round(1.0 - math.exp(-contrast / (2 * k_sigma)), 3)})
    return sorted(blobs, key=lambda b: -b["confidence"])
