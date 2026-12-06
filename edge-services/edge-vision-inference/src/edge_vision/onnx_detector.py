"""INT8/FP16 ONNX detector adapter (onnxruntime; CUDA/TensorRT/OpenVINO providers on Jetson / rugged laptop).
NOT validated against a real model in this repo: supply a quantised YOLOv8 .onnx exported for 640x640 input and benchmark on target hardware."""
from __future__ import annotations

from typing import Dict, List, Sequence

from .yolo_postprocess import decode_yolov8


class OnnxDetector:
    def __init__(self, model_path: str, class_names: Sequence[str] = (), providers: Sequence[str] = ("CPUExecutionProvider",),
                 size: int = 640, conf_thr: float = 0.3):
        import onnxruntime as ort  # type: ignore
        self.sess = ort.InferenceSession(model_path, providers=list(providers))
        self.inp = self.sess.get_inputs()[0].name
        self.size, self.names, self.conf = size, class_names, conf_thr

    def __call__(self, image_rgb) -> List[Dict]:
        """image_rgb: HxWx3 uint8 numpy array. Returns boxes in ORIGINAL image pixels."""
        import numpy as np
        h, w = image_rgb.shape[:2]
        s = self.size / max(h, w)                                   # letterbox (nearest-neighbour resize keeps deps minimal)
        nh, nw = int(h * s), int(w * s)
        ys = (np.arange(nh) / s).astype(int).clip(0, h - 1); xs = (np.arange(nw) / s).astype(int).clip(0, w - 1)
        canvas = np.full((self.size, self.size, 3), 114, dtype=np.uint8)
        canvas[:nh, :nw] = image_rgb[ys][:, xs]
        x = canvas.transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        dets = decode_yolov8(self.sess.run(None, {self.inp: x})[0], self.conf, class_names=self.names)
        for d in dets:
            d["box"] = tuple(v / s for v in d["box"])
        return dets
