"""reCAPTCHA v2 浏览器 backend：checkbox → 图片挑战循环 → g-recaptcha-response。

流程（v0 基础实现）：
1. 开页面 → 点 .recaptcha-checkbox-border（anchor iframe）
2. 可能直接过（无挑战）→ 读 textarea#g-recaptcha-response
3. 出现挑战（bframe iframe）→ 循环：
   - 读题面 rc-imageselect-instructions
   - 若是 4x4 动态格（rc-imageselect-dynamic）：点中后格子会刷新重判
   - 截 challenge 区域 → 调内部 grid 识别（与 grid backend 同管线）
   - 点击 td 命中格 → Verify
   - 直到 anchor 重新出现 token / 挑战消失
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
import time

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool
from solver.backends.grid import GridLocalBackend, zh_label
from solver.vision import store

log = logging.getLogger("cinlan-solver.recaptcha")

_GRID = GridLocalBackend()


def _normalize_prompt(text: str) -> str:
    t = " ".join((text or "").lower().split())
    m = re.search(r"(?:containing|with)\s+(.+?)(?:\.|click verify|$)", t)
    label = re.sub(r"[^a-z0-9 ]", "", m.group(1)) if m else ""
    if label.strip():
        return label.strip()
    # 中文题面（"请选择包含 车 的图片"）→ zh→en 映射
    zh = zh_label(text or "")
    if zh:
        return zh
    return t


async def _get_frame(page, selectors: list[str]):
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if await el.count() > 0:
                frame = await (await el.element_handle()).content_frame()
                if frame:
                    return frame
        except Exception:
            continue
    return None


async def _anchor_frame(page):
    return await _get_frame(page, [
        'iframe[src*="recaptcha"][src*="anchor"]',
        'iframe[title*="reCAPTCHA"][src*="anchor"]',
        'iframe[src*="api2/anchor"]',
        'iframe[src*="enterprise/anchor"]',
    ])


async def _bframe(page):
    return await _get_frame(page, [
        'iframe[src*="recaptcha"][src*="bframe"]',
        'iframe[src*="api2/bframe"]',
        'iframe[src*="enterprise/bframe"]',
    ])


async def _token(page) -> str:
    try:
        v = await page.evaluate(
            "(() => { const t = document.querySelector('textarea#g-recaptcha-response') "
            "|| document.querySelector('[name=\"g-recaptcha-response\"]'); "
            "return t ? t.value : ''; })()")
        return v or ""
    except Exception:
        return ""


async def _solve_challenge(bframe, max_rounds: int = 8) -> bool:
    """在 bframe 内解图片挑战。返回 True=Verify 后挑战结束。"""
    for round_i in range(max_rounds):
        # 题面
        try:
            prompt = await bframe.locator(".rc-imageselect-instructions").inner_text(timeout=5000)
        except Exception:
            return True  # 题面没了=挑战结束
        label = _normalize_prompt(prompt)
        log.info("round %d prompt=%r label=%r", round_i, prompt[:80], label)

        # 4x4 动态格 vs 3x3 静态格
        dynamic = await bframe.locator(".rc-imageselect-dynamic").count() > 0
        table_sel = ".rc-imageselect-table-33" if not dynamic else ".rc-imageselect-table-44"
        cols = 3 if not dynamic else 4

        if dynamic:
            # 动态格：边点边刷，直到没有新命中
            for _ in range(12):
                cells = await _detect_cells(bframe, table_sel, label, cols, cols)
                if not cells:
                    break
                clicked = False
                for i in cells:
                    td = bframe.locator(f"{table_sel} td").nth(i)
                    # 跳过已选中的格
                    try:
                        cls = await td.get_attribute("class") or ""
                        if "rc-imageselect-tileselected" in cls:
                            continue
                        await td.click()
                        clicked = True
                        await asyncio.sleep(1.2)
                    except Exception:
                        continue
                if not clicked:
                    break
        else:
            cells = await _detect_cells(bframe, table_sel, label, cols, cols)
            for i in cells:
                try:
                    td = bframe.locator(f"{table_sel} td").nth(i)
                    cls = await td.get_attribute("class") or ""
                    if "rc-imageselect-tileselected" in cls:
                        continue
                    await td.click()
                    await asyncio.sleep(0.4)
                except Exception:
                    continue

        # Verify / Next
        for sel in ("#recaptcha-verify-button", ".rc-button-default"):
            try:
                btn = bframe.locator(sel).first
                if await btn.count() > 0:
                    await btn.click(timeout=3000)
                    break
            except Exception:
                continue
        await asyncio.sleep(3)

        # 挑战是否结束（出现新题面=继续循环；否则返回）
        try:
            await bframe.locator(".rc-imageselect-instructions").wait_for(timeout=4000)
        except Exception:
            return True
    return True


async def _detect_cells(bframe, table_sel: str, label: str, rows: int, cols: int) -> list[int]:
    """截整个 challenge 表格 → 走 grid 本地管线 → 命中格。"""
    try:
        table = bframe.locator(table_sel).first
        png = await table.screenshot()
    except Exception as e:
        log.warning("challenge 截图失败: %s", e)
        return []

    req = _grid_req(png, label, rows, cols)
    try:
        outcome = await _GRID.solve(req)
        cells = list(outcome.solution.get("cells") or [])
        log.info("grid_local cells=%s label=%r", cells, label)
        return cells
    except Exception as ge:
        log.info("grid_local 无判定(%s)，走 LLM 兜底", type(ge).__name__)
        # 本地无把握 → LLM 兜底（走 llm backend 同款视觉）
        try:
            from solver.backends.llm import classify_grid
            from PIL import Image
            import io
            img = Image.open(io.BytesIO(png))
            cells = await classify_grid(img, f"select all squares containing {label}", rows, cols)
            # 学习回写
            try:
                w, h = img.size
                cw, ch = w / cols, h / rows
                from solver.vision import embedder
                for r in range(rows):
                    for c in range(cols):
                        tile = img.crop((int(c * cw), int(r * ch), int((c + 1) * cw), int((r + 1) * ch)))
                        emb = embedder.embed_image(tile) if config.VISION_KNN else None
                        store.learn("grid", label, tile, (r * cols + c) in cells,
                                    source="llm", embedding=emb)
            except Exception:
                pass
            return cells
        except Exception as e:
            log.warning("grid LLM 兜底失败: %s", e)
            return []


def _grid_req(png: bytes, label: str, rows: int, cols: int):
    from solver.backends.base import SolveRequest
    return SolveRequest(type="grid", prompt=f"select all squares containing {label}",
                        images=[base64.b64encode(png).decode()],
                        grid={"rows": rows, "cols": cols})


async def solve_recaptcha(url: str, sitekey: str, user_agent: str = "",
                          proxy: dict | None = None) -> str:
    idx, browser = await browser_pool.acquire()
    context = None
    try:
        context = await browser_pool.new_context(browser, user_agent=user_agent, proxy=proxy)
        page = await context.new_page()
        await page.add_init_script(browser_pool.STEALTH_INIT)
        await page.add_init_script(browser_pool.ANTI_SHADOW_INIT)
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)

        # widget 渲染要几秒（实测 ~3.5s），轮询等 anchor iframe
        anchor = None
        deadline = time.time() + 15
        while time.time() < deadline:
            anchor = await _anchor_frame(page)
            if anchor is not None:
                break
            await asyncio.sleep(0.5)
        if anchor is None:
            raise SolveError("未找到 recaptcha anchor iframe")
        try:
            await anchor.locator(".recaptcha-checkbox-border").first.click(timeout=5000)
        except Exception:
            await anchor.locator("#recaptcha-anchor").first.click(timeout=3000)

        # 等 token 或挑战出现
        deadline = time.time() + 8
        while time.time() < deadline:
            token = await _token(page)
            if token:
                return token
            if await _bframe(page) is not None:
                break
            await asyncio.sleep(0.5)

        bframe = await _bframe(page)
        if bframe is None:
            # 无挑战直接过
            token = await _token(page)
            if token:
                return token
            raise SolveError("anchor 点击后既无 token 也无挑战")

        await _solve_challenge(bframe)

        token = await _token(page)
        if token:
            return token
        raise SolveError("挑战结束但无 g-recaptcha-response")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


@register
class RecaptchaBrowserBackend(Backend):
    name = "recaptcha_browser"
    handles = ("recaptcha_v2", "recaptcha_enterprise")

    def available(self) -> bool:
        if not super().available():
            return False
        try:
            if config.BROWSER_KIND == "camoufox":
                import camoufox  # noqa: F401
            else:
                import patchright  # noqa: F401
            return True
        except ImportError:
            return False

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        if not req.page_url or not req.sitekey:
            raise SolveError("recaptcha_v2 需要 page_url + sitekey")
        start = time.time()
        token = await solve_recaptcha(req.page_url, req.sitekey,
                                      proxy=req.meta.get("proxy"))
        return SolveOutcome({"token": token}, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
