"""YOLO-World v2 ONNX 开放词汇检测。

文本 prompt → CLIP txt_feats → 检测框 → 与网格 IoU → 命中格子。
任意新类别不用训练：换 prompt 即可，正好配合学习库的 label 归一化。

模型文件：models/yolov8s-worldv2.onnx（scripts/download_models.py 拉取，
来源 Instemic/yolo-world-onnx，动态 txt_feats 输入）。
"""
from __future__ import annotations

import threading

import cv2
import numpy as np

from solver import config
from solver.vision import embedder

_lock = threading.Lock()
_sess = None


def _load():
    global _sess
    if _sess is not None:
        return _sess
    with _lock:
        if _sess is not None:
            return _sess
        import onnxruntime as ort
        path = config.MODELS_DIR / "yolov8s-worldv2.onnx"
        if not path.exists():
            raise RuntimeError("YOLO-World 模型缺失，先跑 scripts/download_models.py")
        _sess = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return _sess


def available() -> bool:
    return (config.MODELS_DIR / "yolov8s-worldv2.onnx").exists()


def _letterbox(img: np.ndarray, size: int = 640):
    h, w = img.shape[:2]
    scale = min(size / w, size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(img, (nw, nh))
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    dx, dy = (size - nw) // 2, (size - nh) // 2
    canvas[dy:dy + nh, dx:dx + nw] = resized
    return canvas, scale, dx, dy


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float = 0.5):
    idxs = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), 0.0, iou_thr)
    return np.asarray(idxs).flatten() if len(idxs) else np.array([], dtype=int)


def detect(image_bgr: np.ndarray, labels: list[str], conf: float | None = None
           ) -> list[tuple[np.ndarray, float, int]]:
    """返回 [(xyxy 原图坐标, score, label_idx)]。"""
    conf = config.YOLO_CONF if conf is None else conf
    sess = _load()
    canvas, scale, dx, dy = _letterbox(image_bgr)
    blob = canvas[:, :, ::-1].astype(np.float32) / 255.0
    blob = blob.transpose(2, 0, 1)[np.newaxis]
    txt_feats = embedder.embed_texts(labels)   # [N,512]
    txt_feats = txt_feats[np.newaxis].astype(np.float32)  # [1,N,512]

    inputs = {i.name: i for i in sess.get_inputs()}
    feed = {}
    for name in inputs:
        if "txt" in name or "text" in name:
            feed[name] = txt_feats
        else:
            feed[name] = blob
    out = sess.run(None, feed)[0]              # [1, 4+N, anchors]
    pred = out[0].T                            # [anchors, 4+N]
    boxes_xywh, cls = pred[:, :4], pred[:, 4:]
    scores = 1 / (1 + np.exp(-cls))            # sigmoid
    label_scores = scores.max(axis=1)
    label_ids = scores.argmax(axis=1)
    keep = label_scores >= conf
    if not keep.any():
        return []
    boxes_xywh, label_scores, label_ids = boxes_xywh[keep], label_scores[keep], label_ids[keep]

    # xywh(center)→xyxy，还原到原图坐标
    x1 = (boxes_xywh[:, 0] - boxes_xywh[:, 2] / 2 - dx) / scale
    y1 = (boxes_xywh[:, 1] - boxes_xywh[:, 3] / 2 - dy) / scale
    x2 = (boxes_xywh[:, 0] + boxes_xywh[:, 2] / 2 - dx) / scale
    y2 = (boxes_xywh[:, 1] + boxes_xywh[:, 3] / 2 - dy) / scale
    boxes = np.stack([x1, y1, x2, y2], axis=1)
    boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, image_bgr.shape[1])
    boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, image_bgr.shape[0])

    idxs = _nms(boxes, label_scores)
    return [(boxes[i], float(label_scores[i]), int(label_ids[i])) for i in idxs]


def cells_for_grid(image_bgr: np.ndarray, labels: list[str], rows: int, cols: int,
                   iou_min: float = 0.05, conf: float | None = None) -> set[int]:
    """整张网格图检测 → 框与格 IoU>阈值 → 命中格索引集。"""
    dets = detect(image_bgr, labels, conf=conf)
    if not dets:
        return set()
    h, w = image_bgr.shape[:2]
    cw, ch = w / cols, h / rows
    hit: set[int] = set()
    for box, score, _ in dets:
        bx1, by1, bx2, by2 = box
        for r in range(rows):
            for c in range(cols):
                cx1, cy1, cx2, cy2 = c * cw, r * ch, (c + 1) * cw, (r + 1) * ch
                ix1, iy1 = max(bx1, cx1), max(by1, cy1)
                ix2, iy2 = min(bx2, cx2), min(by2, cy2)
                iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
                inter = iw * ih
                box_area = max(1.0, (bx2 - bx1) * (by2 - by1))
                cell_area = cw * ch
                # 框覆盖率：目标跨格时露边也算命中
                if inter / min(box_area, cell_area) >= iou_min or inter / cell_area >= 0.3:
                    hit.add(r * cols + c)
    return hit
