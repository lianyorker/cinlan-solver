"""LLM 视觉兜底：OpenAI 兼容 /chat/completions，图片走 base64 data URL。"""
from __future__ import annotations

import base64
import io
import json
import re

import httpx
from PIL import Image

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.vision import store, embedder


def _b64_image(img: Image.Image, fmt: str = "PNG") -> str:
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode()


import asyncio as _asyncio

_LLM_RETRIES = 3  # hub 偶发 502/超时：退避重试，避免烧掉整轮解题


async def _chat(messages: list[dict]) -> str:
    if not config.llm_configured():
        raise SolveError("LLM 未配置（CS_LLM_BASE_URL/CS_LLM_API_KEY）")
    url = f"{config.LLM_BASE_URL}/chat/completions"
    headers = {"Authorization": f"Bearer {config.LLM_API_KEY}"}
    payload = {"model": config.LLM_MODEL, "messages": messages, "temperature": 0}
    last_err: Exception | None = None
    for attempt in range(_LLM_RETRIES):
        try:
            async with httpx.AsyncClient(timeout=config.LLM_TIMEOUT) as cli:
                resp = await cli.post(url, json=payload, headers=headers)
                resp.raise_for_status()
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        except httpx.HTTPStatusError as e:
            # 4xx 不重试（认证/请求错）；5xx/网关错重试
            last_err = e
            if e.response.status_code < 500:
                raise
        except (httpx.TimeoutException, httpx.ConnectError,
                httpx.RemoteProtocolError, httpx.ReadError) as e:
            last_err = e
        if attempt < _LLM_RETRIES - 1:
            await _asyncio.sleep(1 << attempt)  # 1s/2s
    raise SolveError(f"LLM 请求重试 {_LLM_RETRIES} 次仍失败: {last_err}")


async def classify_grid(image: Image.Image, prompt: str, rows: int, cols: int) -> list[int]:
    """整图 + 题面 → 命中格索引。图上加编号网格线帮 LLM 定位。"""
    from PIL import ImageDraw

    g = image.convert("RGB").copy()
    w, h = g.size
    cw, ch = w / cols, h / rows
    draw = ImageDraw.Draw(g)
    for i in range(1, cols):
        draw.line([(i * cw, 0), (i * cw, h)], fill=(255, 0, 0), width=2)
    for i in range(1, rows):
        draw.line([(0, i * ch), (w, i * ch)], fill=(255, 0, 0), width=2)
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            draw.text((c * cw + 4, r * ch + 4), str(idx), fill=(255, 0, 0))

    sys_prompt = (
        "You solve image-grid captchas. The image is a {r}x{c} grid; each cell is "
        "labeled 0..{n} (row-major). Instruction: \"{q}\". "
        "Reply with ONLY a JSON array of matching cell indices, e.g. [0,3,7]. "
        "No explanation."
    ).format(r=rows, c=cols, n=rows * cols - 1, q=prompt or "select the matching tiles")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": sys_prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_b64_image(g)}"}},
        ],
    }]
    text = await _chat(messages)
    m = re.search(r"\[[\d\s,]*\]", text)
    if not m:
        raise SolveError(f"LLM 返回非 JSON: {text[:100]}")
    cells = [int(x) for x in json.loads(m.group(0)) if 0 <= int(x) < rows * cols]
    return cells


async def solve_any(image: Image.Image, task: str, prompt: str = "") -> dict:
    """简单图任务统一入口：text/coordinates/rotate/boundingbox/drawaround/dragdrop。

    返回 {key: value}，key 与类型同名（与外部 API solution 形状一致）。
    """
    spec = {
        "text": ("answer", "the answer text"),
        "coordinates": ("coordinates", "JSON array of [x,y] pixel coordinates"),
        "rotate": ("angle", "rotation angle in degrees as a number"),
        "boundingbox": ("bbox", "JSON object {x,y,w,h} or array of such objects"),
        "drawaround": ("contour", "JSON array of [x,y] points tracing the object"),
        "dragdrop": ("steps", "JSON array of {from:[x,y],to:[x,y]} drag steps"),
    }
    key, shape = spec.get(task, ("answer", "the answer"))
    q = (prompt or "Solve this captcha image task.")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text",
             "text": f"{q} Reply with ONLY JSON like {{\"{key}\": ...}} "
                     f"where value is {shape}. No explanation."},
            {"type": "image_url",
             "image_url": {"url": f"data:image/png;base64,{_b64_image(image)}"}},
        ],
    }]
    text = await _chat(messages)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise SolveError(f"LLM {task} 返回非 JSON: {text[:80]}")
    try:
        data = json.loads(m.group(0))
    except Exception:
        raise SolveError(f"LLM {task} JSON 解析失败: {text[:80]}")
    if key not in data:
        # 模型没按形状答——兜底取第一个值
        vals = list(data.values())
        if not vals:
            raise SolveError(f"LLM {task} 返回空")
        data = {key: vals[0]}
    return {key: data[key]}


async def solve_text(image: Image.Image, prompt: str = "") -> str:
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt or
             "Read the captcha text in this image. Reply with ONLY the characters."},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{_b64_image(image)}"}},
        ],
    }]
    text = (await _chat(messages)).strip()
    if not text or len(text) > 32:
        raise SolveError(f"LLM 字符码结果异常: {text[:50]}")
    return text


def label_for_prompt(prompt: str) -> str | None:
    """题面 → 规范标签（先查学习库别名表，没有再问 LLM 一次并记库）。"""
    cached = store.normalize_label(prompt)
    if cached:
        return cached
    return None


async def normalize_label_llm(prompt: str) -> str:
    messages = [{
        "role": "user",
        "content": (
            "Extract the target object class from this captcha instruction. "
            "Reply with ONLY a short English noun phrase (e.g. 'traffic light', "
            "'crosswalk', 'fire hydrant'), nothing else.\n\n"
            f"Instruction: {prompt}"
        ),
    }]
    label = (await _chat(messages)).strip().lower()
    label = re.sub(r"[^a-z0-9 ]", "", label)
    if not label or len(label) > 60:
        raise SolveError(f"LLM 标签归一化失败: {prompt[:60]}")
    store.save_label_alias(prompt, label)
    return label


@register
class LLMBackend(Backend):
    name = "llm"
    handles = ("grid", "image_text", "slide", "text", "coordinates",
               "rotate", "boundingbox", "drawaround", "dragdrop")

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        from solver.backends.base import decode_b64_images
        raws = decode_b64_images(req.images)
        if req.type == "grid":
            if not raws:
                raise SolveError("grid 无图片")
            rows = int(req.grid.get("rows") or 3)
            cols = int(req.grid.get("cols") or 3)
            img = Image.open(io.BytesIO(raws[0]))
            cells = await classify_grid(img, req.prompt, rows, cols)
            # 学习：把 LLM 答案的切片样本落库，下回 kNN/phash 直接命中
            await self._record_grid(img, req.prompt, rows, cols, set(cells))
            return SolveOutcome({"cells": sorted(cells), "rows": rows, "cols": cols},
                                engine=self.name)
        if req.type == "image_text":
            if not raws:
                raise SolveError("image_text 无图片")
            text = await solve_text(Image.open(io.BytesIO(raws[0])), req.prompt)
            return SolveOutcome({"text": text}, engine=self.name)
        if req.type in ("text", "coordinates", "rotate", "boundingbox",
                        "drawaround", "dragdrop"):
            if not raws:
                raise SolveError(f"{req.type} 无图片")
            sol = await solve_any(Image.open(io.BytesIO(raws[0])),
                                  req.type, req.prompt)
            return SolveOutcome(sol, engine=self.name)
        raise SolveError(f"llm backend 不支持 {req.type}")

    async def _record_grid(self, img: Image.Image, prompt: str, rows: int, cols: int,
                           hits: set[int]) -> None:
        try:
            label = store.normalize_label(prompt) or await normalize_label_llm(prompt)
            cw, ch = img.size[0] / cols, img.size[1] / rows
            for r in range(rows):
                for c in range(cols):
                    tile = img.crop((int(c * cw), int(r * ch), int((c + 1) * cw), int((r + 1) * ch)))
                    emb = embedder.embed_image(tile) if config.VISION_KNN else None
                    store.learn("grid", label, tile, (r * cols + c) in hits, source="llm",
                                embedding=emb)
        except Exception:
            pass  # 学习失败不影响返回


@register
class ManualBackend(Backend):
    name = "manual"
    handles = ("manual",)

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        raise SolveError("manual 兜底未接人工队列，请配置 LLM 或外部 API")
