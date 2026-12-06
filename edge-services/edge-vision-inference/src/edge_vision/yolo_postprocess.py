"""Pure post-processing for YOLOv8-style detectors (so the INT8 model can be swapped without touching the pipeline)."""
from __future__ import annotations

from typing import List, Sequence, Tuple

Box = Tuple[float, float, float, float]      # x1, y1, x2, y2


def _iou(a: Box, b: Box) -> float:
    ix1, iy1, ix2, iy2 = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def nms(boxes: Sequence[Box], scores: Sequence[float], iou_thr: float = 0.45) -> List[int]:
    order = sorted(range(len(boxes)), key=lambda i: -scores[i])
    keep: List[int] = []
    for i in order:
        if all(_iou(boxes[i], boxes[j]) < iou_thr for j in keep):
            keep.append(i)
    return keep


def decode_yolov8(output, conf_thr: float = 0.25, iou_thr: float = 0.45, class_names: Sequence[str] = ()):
    """output: numpy array (4+C, N) as exported by Ultralytics (cx,cy,w,h + class scores). Returns list of dicts."""
    import numpy as np
    out = np.asarray(output)
    if out.ndim == 3:
        out = out[0]
    preds = out.T                                  # (N, 4+C)
    cls_scores = preds[:, 4:]
    cls_ids = cls_scores.argmax(axis=1)
    conf = cls_scores.max(axis=1)
    m = conf >= conf_thr
    preds, cls_ids, conf = preds[m], cls_ids[m], conf[m]
    boxes = [(float(p[0] - p[2] / 2), float(p[1] - p[3] / 2), float(p[0] + p[2] / 2), float(p[1] + p[3] / 2)) for p in preds]
    keep = nms(boxes, [float(c) for c in conf], iou_thr)
    return [{"box": boxes[i], "score": float(conf[i]), "class_id": int(cls_ids[i]),
             "label": class_names[int(cls_ids[i])] if int(cls_ids[i]) < len(class_names) else str(int(cls_ids[i]))} for i in keep]
