"""拉取 ONNX 模型到 models/。

- yolov8s-worldv2.onnx   Instemic/yolo-world-onnx（动态 txt_feats 输入，48.8MB）
- clip_vision.onnx       Xenova/clip-vit-base-patch32 → onnx/vision_model.onnx
- clip_text.onnx         Xenova/clip-vit-base-patch32 → onnx/text_model.onnx
- clip_tokenizer.json    Xenova/clip-vit-base-patch32 → tokenizer.json

用法: python scripts/download_models.py [--only yolo|clip]
"""
from __future__ import annotations

import argparse
import shutil
import sys
import urllib.request
from pathlib import Path

MODELS = Path(__file__).resolve().parent.parent / "models"

HF = "https://huggingface.co/{repo}/resolve/main/{path}"

FILES = [
    ("yolo", "yolov8s-worldv2.onnx",
     HF.format(repo="Instemic/yolo-world-onnx", path="yolov8s-worldv2.onnx")),
    ("clip", "clip_vision.onnx",
     HF.format(repo="Xenova/clip-vit-base-patch32", path="onnx/vision_model.onnx")),
    ("clip", "clip_text.onnx",
     HF.format(repo="Xenova/clip-vit-base-patch32", path="onnx/text_model.onnx")),
    ("clip", "clip_tokenizer.json",
     HF.format(repo="Xenova/clip-vit-base-patch32", path="tokenizer.json")),
]


def fetch(url: str, dst: Path) -> None:
    tmp = dst.with_suffix(dst.suffix + ".part")
    print(f"-> {dst.name}  ({url})")
    req = urllib.request.Request(url, headers={"User-Agent": "cinlan-solver"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as f:
        shutil.copyfileobj(resp, f, 1024 * 256)
    tmp.replace(dst)
    print(f"   ok {dst.stat().st_size / 1e6:.1f} MB")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["yolo", "clip"], help="只下某一组")
    args = ap.parse_args()
    MODELS.mkdir(parents=True, exist_ok=True)
    failures = 0
    for group, name, url in FILES:
        if args.only and group != args.only:
            continue
        dst = MODELS / name
        if dst.exists() and dst.stat().st_size > 0:
            print(f"skip {name} (已存在)")
            continue
        try:
            fetch(url, dst)
        except Exception as e:
            print(f"!! {name} 下载失败: {e}")
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
