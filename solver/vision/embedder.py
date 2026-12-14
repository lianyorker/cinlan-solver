"""CLIP ViT-B/32 ONNX 双用途编码器。

- image embedding：学习库 kNN 相似复用
- text embedding：YOLO-World txt_feats（开放词汇检测的类别 prompt）

模型文件（scripts/download_models.py 拉取）：
  models/clip_text.onnx   输入 input_ids[batch,77] → text_embeds[batch,512]
  models/clip_vision.onnx 输入 pixel_values[batch,3,224,224] → image_embeds[batch,512]
  models/clip_tokenizer.json
"""
from __future__ import annotations

import io
import threading

import numpy as np
from PIL import Image

from solver import config

_lock = threading.Lock()
_vis_sess = None
_txt_sess = None
_tokenizer = None

_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)


def _load() -> tuple:
    global _vis_sess, _txt_sess, _tokenizer
    if _vis_sess is not None:
        return _vis_sess, _txt_sess, _tokenizer
    with _lock:
        if _vis_sess is not None:
            return _vis_sess, _txt_sess, _tokenizer
        import onnxruntime as ort
        from tokenizers import Tokenizer

        vis = config.MODELS_DIR / "clip_vision.onnx"
        txt = config.MODELS_DIR / "clip_text.onnx"
        tok = config.MODELS_DIR / "clip_tokenizer.json"
        missing = [p.name for p in (vis, txt, tok) if not p.exists()]
        if missing:
            raise RuntimeError(
                f"CLIP 模型缺失: {missing}，先跑 scripts/download_models.py")
        so = ort.SessionOptions()
        so.intra_op_num_threads = max(1, (os_cpu() or 4) // 2)
        _vis_sess = ort.InferenceSession(str(vis), sess_options=so,
                                       providers=["CPUExecutionProvider"])
        _txt_sess = ort.InferenceSession(str(txt), sess_options=so,
                                         providers=["CPUExecutionProvider"])
        _tokenizer = Tokenizer.from_file(str(tok))
        _tokenizer.enable_truncation(max_length=77)
        _tokenizer.enable_padding(length=77, pad_id=0)
    return _vis_sess, _txt_sess, _tokenizer


def os_cpu() -> int | None:
    import os
    return os.cpu_count()


def _preprocess(img: Image.Image) -> np.ndarray:
    img = img.convert("RGB").resize((224, 224), Image.BICUBIC)
    a = np.asarray(img, dtype=np.float32) / 255.0
    a = (a - _MEAN) / _STD
    return a.transpose(2, 0, 1)[np.newaxis].astype(np.float32)


def _norm(v: np.ndarray) -> np.ndarray:
    return v / np.clip(np.linalg.norm(v, axis=-1, keepdims=True), 1e-9, None)


def available() -> bool:
    m = config.MODELS_DIR
    return all((m / n).exists() for n in
               ("clip_vision.onnx", "clip_text.onnx", "clip_tokenizer.json"))


def embed_image(img: Image.Image) -> np.ndarray:
    vis, _, _ = _load()
    out = vis.run(None, {vis.get_inputs()[0].name: _preprocess(img)})[0]
    return _norm(out.astype(np.float32))[0]


def embed_image_bytes(raw: bytes) -> np.ndarray:
    return embed_image(Image.open(io.BytesIO(raw)))


def embed_texts(texts: list[str]) -> np.ndarray:
    """→ [N,512] L2 归一化文本向量，YOLO-World txt_feats 直接用。"""
    _, txt_sess, tokenizer = _load()
    enc = tokenizer.encode_batch(texts)
    ids = np.array([e.ids for e in enc], dtype=np.int64)
    input_name = txt_sess.get_inputs()[0].name
    feed = {input_name: ids}
    # 部分导出带 attention_mask
    for i in txt_sess.get_inputs():
        if i.name == "attention_mask":
            feed["attention_mask"] = np.array([e.attention_mask for e in enc], dtype=np.int64)
    out = txt_sess.run(None, feed)[0]
    if out.ndim == 3:          # [B,77,512] → CLS 池化
        out = out[:, 0, :]
    return _norm(out.astype(np.float32))
