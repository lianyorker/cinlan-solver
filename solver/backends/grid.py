"""九宫格/网格点选：本地优先（phash→kNN→YOLO-World），全程学习回写。

管线：
  1. label 归一化（学习库别名表 → LLM 一次）
  2. 每格 phash 精确命中
  3. 每格 embedding kNN 命中（覆盖轻微扰动/裁切）
  4. 剩余未知格：整图 YOLO-World 检测 → 框∩格 IoU
  5. 仍无把握：抛给链上下一个（llm backend）——LLM 结果自动落库
"""
from __future__ import annotations

import io
import logging

import cv2
import numpy as np
from PIL import Image

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, \
    decode_b64_images, register
from solver.vision import embedder, store, yolo_world

log = logging.getLogger("cinlan-solver.grid")

# 中文题面常见类别 → 英文 label（YOLO-World/kNN 只吃英文 prompt）
_ZH_LABEL = {
    "交通信号灯": "traffic light", "红绿灯": "traffic light",
    "交通灯": "traffic light",
    "消防栓": "fire hydrant",
    "人行横道": "crosswalk", "斑马线": "crosswalk",
    "停车标志": "stop sign", "停车计时器": "parking meter",
    "自行车": "bicycle", "单车": "bicycle",
    "摩托车": "motorcycle", "摩托": "motorcycle",
    "公共汽车": "bus", "公交车": "bus", "巴士": "bus",
    "校车": "school bus",
    "卡车": "truck", "货车": "truck",
    "出租车": "taxi", "的士": "taxi",
    "小汽车": "car", "汽车": "car", "机动车": "vehicle",
    "火车": "train", "飞机": "airplane", "船": "boat",
    "拖拉机": "tractor",
    "楼梯": "stairs", "桥": "bridge", "山": "mountain",
    "烟囱": "chimney",
    "棕榈树": "palm tree", "树": "tree",
    "车": "vehicle",   # 兜底：仅「车」单字=vehicle
}


def zh_label(text: str) -> str | None:
    """中文题面 → 英文 label；无命中返回 None。长词优先防「公交车」被「车」抢。"""
    for k in sorted(_ZH_LABEL, key=len, reverse=True):
        if k in (text or ""):
            return _ZH_LABEL[k]
    return None


@register
class GridLocalBackend(Backend):
    name = "grid_local"
    handles = ("grid",)

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        raws = decode_b64_images(req.images)
        if not raws:
            raise SolveError("grid 无图片")
        rows = int(req.grid.get("rows") or 3)
        cols = int(req.grid.get("cols") or 3)

        img = Image.open(io.BytesIO(raws[0])).convert("RGB")
        label = store.normalize_label(req.prompt)
        if not label:
            label = await self._label(req.prompt)
        if not label:
            raise SolveError("label 归一化失败且无 LLM")

        w, h = img.size
        cw, ch = w / cols, h / rows
        tiles = [img.crop((int(c * cw), int(r * ch), int((c + 1) * cw), int((r + 1) * ch)))
                 for r in range(rows) for c in range(cols)]

        hits: set[int] = set()
        misses: set[int] = set()
        unknown: list[int] = []

        # 1) phash 精确 → 2) embedding kNN（CLIP 就位且 CS_VISION_KNN 开才有——
        # 默认关，577MB 模型不值得为低命中 kNN 常驻）
        clip_ok = embedder.available() and config.VISION_KNN
        for i, tile in enumerate(tiles):
            ans = store.exact_lookup("grid", label, tile)
            if ans is True:
                hits.add(i); continue
            if ans is False:
                misses.add(i); continue
            if clip_ok:
                emb = embedder.embed_image(tile)
                knn = store.knn_lookup("grid", label, emb)
                if knn is not None:
                    (ans, sim) = knn
                    (hits if ans else misses).add(i)
                    continue
            unknown.append(i)

        # 3) 还有未知格 → YOLO-World 整图检测。仅作无 LLM 时的离线兜底：
        # 实锤 yolov8s-worldv2.onnx 推理输出全员 ~0.5 分无分层（2026-12-03
        # 真实 captcha 截图诊断），任何阈值都切不开，判中必是全格命中——
        # 有 LLM 时让它判答不仅没用，还会堵死更准的 llm backend 兜底链。
        if unknown and yolo_world.available() and not config.llm_configured():
            bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
            det_hits = yolo_world.cells_for_grid(bgr, [label], rows, cols,
                                                 conf=config.YOLO_CONF)
            yolo_hit = det_hits & set(unknown)
            # YOLO 判中的入 hits；它没判中的未知格 → miss（开放词汇检测有把握才到这一步）
            hits |= yolo_hit
            misses |= set(unknown) - yolo_hit
            for i in yolo_hit:
                store.learn("grid", label, tiles[i], True, source="yolo_world",
                            embedding=embedder.embed_image(tiles[i]) if config.VISION_KNN else None)
            for i in set(unknown) - yolo_hit:
                store.learn("grid", label, tiles[i], False, source="yolo_world",
                            embedding=embedder.embed_image(tiles[i]) if config.VISION_KNN else None)
            unknown = []

        if unknown:
            raise SolveError(
                f"{len(unknown)} 格无本地判定（YOLO-World {'未装' if not yolo_world.available() else '也未命中'}）")

        return SolveOutcome({"cells": sorted(hits), "rows": rows, "cols": cols,
                             "label": label},
                            engine=self.name,
                            meta={"hits": sorted(hits), "misses": sorted(misses)})

    async def _label(self, prompt: str) -> str | None:
        """别名表没有 → 问 LLM 归一化；LLM 没配置就提取关键词凑合。"""
        from .llm import normalize_label_llm
        try:
            return await normalize_label_llm(prompt)
        except Exception:
            # 中文题面直接 zh→en 映射
            zh = zh_label(prompt or "")
            if zh:
                store.save_label_alias(prompt, zh)
                return zh
            # 离线兜底：题面里抠 "with/of/containing ..." 的名词段。
            # 先压平空白——reCAPTCHA 题面带换行（"with\nbicycles"），
            # 不带 re.S 的 . 跨不了行，多行题面永远提取失败（12-03 实锤）。
            import re
            flat = re.sub(r"\s+", " ", prompt or "")
            m = re.search(r"(?:with|of|containing)\s+(.+?)(?:\.|$)", flat, re.I)
            if m:
                label = re.sub(r"[^a-z0-9 ]", "", m.group(1).strip().lower())
                # 题尾指令残留（"click verify once there are none left"）一并切除
                label = re.split(r"\bclick\b|\bif there\b", label)[0].strip()
                if label:
                    # 抠出来还是中文 → 再映射
                    zh2 = zh_label(label)
                    label = zh2 or label
                    store.save_label_alias(prompt, label)
                    return label
            return None
