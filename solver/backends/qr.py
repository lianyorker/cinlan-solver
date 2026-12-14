"""QR 解码：cv2.QRCodeDetector，纯本地无需 fallback。"""
from __future__ import annotations

import asyncio
import io

import numpy as np

from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, \
    decode_b64_images, register


@register
class QRBackend(Backend):
    name = "qr_cv"
    handles = ("qr",)

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        raws = decode_b64_images(req.images)
        if not raws:
            raise SolveError("qr 无图片")
        import cv2
        img = cv2.imdecode(np.frombuffer(raws[0], np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise SolveError("图片解码失败")
        det = cv2.QRCodeDetector()
        ok, texts, _, _ = await asyncio.to_thread(det.detectAndDecodeMulti, img)
        if ok and texts:
            return SolveOutcome({"qr": [t for t in texts if t]}, engine=self.name)
        text, _, _ = await asyncio.to_thread(det.detectAndDecode, img)
        if text:
            return SolveOutcome({"qr": [text]}, engine=self.name)
        raise SolveError("图中无 QR")
