"""滑块验证码：ddddocr slide_match 缺口定位。"""
from __future__ import annotations

import asyncio

from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, \
    decode_b64_images, register


@register
class SlideBackend(Backend):
    name = "slide_cv"
    handles = ("slide",)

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
        if len(raws) < 2:
            raise SolveError("slide 需要两张图：[滑块块, 背景图]")
        import ddddocr
        ocr = ddddocr.DdddOcr(ocr=False, show_ad=False)
        try:
            res = await asyncio.to_thread(ocr.slide_match, raws[0], raws[1], True)
        except Exception as e:
            raise SolveError(f"slide_match 失败: {e}")
        # ddddocr 返回 {"target_x","target_y","target":[x1,y1,x2,y2]}
        target = res.get("target") or []
        if not target:
            raise SolveError(f"slide_match 无缺口: {res}")
        return SolveOutcome({"offset_x": int(target[0]), "offset_y": int(target[1]),
                             "raw": res}, engine=self.name)
