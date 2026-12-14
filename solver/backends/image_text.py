"""字符验证码：ddddocr 本地 ONNX OCR。"""
from __future__ import annotations

import asyncio
import io
import threading

from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, \
    decode_b64_images, register

_ocr = None
_lock = threading.Lock()


def _get_ocr():
    global _ocr
    if _ocr is not None:
        return _ocr
    with _lock:
        if _ocr is None:
            import ddddocr
            _ocr = ddddocr.DdddOcr(show_ad=False)
    return _ocr


@register
class ImageTextBackend(Backend):
    name = "image_ddddocr"
    handles = ("image_text",)

    def available(self) -> bool:
        if not super().available():
            return False
        try:
            import ddddocr  # noqa: F401
            return True
        except ImportError:
            return False

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        raws = decode_b64_images(req.images)
        if not raws:
            raise SolveError("image_text 无图片")
        try:
            text = await asyncio.to_thread(_get_ocr().classification, raws[0])
        except ImportError as e:
            raise SolveError(f"ddddocr 未安装: {e}")
        except Exception as e:
            raise SolveError(f"ddddocr 识别失败: {e}")
        text = (text or "").strip()
        if not text:
            raise SolveError("ddddocr 空结果")
        return SolveOutcome({"text": text}, engine=self.name)
