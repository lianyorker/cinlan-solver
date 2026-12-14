"""hCaptcha 浏览器 backend：route-fulfill 干净页渲染 widget → 点复选框 →
有图片挑战时走 grid/LLM 管线点格 → 提取 h-captcha-response token。

hCaptcha 挑战结构：anchor iframe（checkbox）+ challenge iframe（.task-image 格）。
点选类挑战用本地 grid 管线识别，非点选类（拖拽/新类型）失败回 external。
"""
from __future__ import annotations

import asyncio
import base64
import logging
import time

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool
from solver.backends.grid import GridLocalBackend, zh_label

log = logging.getLogger("cinlan-solver.hcaptcha")

_GRID = GridLocalBackend()

_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>hCaptcha</title>
<script src="https://js.hcaptcha.com/1/api.js?render=explicit" async defer></script>
<script>
window.__hcap_done = false; window.__hcap_token = "";
function renderHcap() {
  if (typeof hcaptcha === 'undefined') { setTimeout(renderHcap, 300); return; }
  hcaptcha.render('hcap', {
    sitekey: '{sitekey}',
    callback: function(t) { document.documentElement.dataset.hcap_token = t; window.__hcap_done = true; }
  });
}
renderHcap();
</script>
</head><body style="background:#f5f5f5;display:flex;justify-content:center;align-items:center;min-height:80vh">
<div id="hcap"></div>
</body></html>"""


async def _token(page) -> str:
    """dataset.hcap_token 主 realm 回写（evaluate 隔离世界读不到 window）→ DOM textarea。"""
    try:
        tok = await page.evaluate("document.documentElement.dataset.hcap_token || ''")
        if tok:
            return tok
        return await page.evaluate(
            "document.querySelector('textarea[name=\"h-captcha-response\"]')?.value || ''")
    except Exception:
        return ""


async def _frame(page, sels: list[str]):
    for sel in sels:
        try:
            el = page.locator(sel).first
            if await el.count() > 0:
                fr = await (await el.element_handle()).content_frame()
                if fr:
                    return fr
        except Exception:
            continue
    return None


async def _solve_nongrid(cframe, prompt: str) -> bool:
    """非网格题（点选/拖拽/定位）：challenge-view 截图 → VLM 取坐标 →
    按页面坐标鼠标执行 → 提交。True=已执行提交；False=不可解（上层换题）。"""
    from solver.backends.llm import solve_any
    try:
        # prompt 先出、画布后画——等 canvas/task-image 挂载再截，否则空壳
        canvas = cframe.locator(
            ".challenge-view canvas, .challenge-view .task-image, "
            ".challenge-view img, .challenge-view .challenge-canvas")
        try:
            await canvas.first.wait_for(state="attached", timeout=8000)
        except Exception:
            pass
        await asyncio.sleep(2)  # canvas 挂载≠画完，补绘制余量
        # 恰好 1 个 canvas 才截本体（去题面头聚焦）；多 canvas 或 DOM 型回落整 view
        view = canvas.first if await canvas.count() == 1 else cframe.locator(
            ".challenge-view").first
        png = await view.screenshot()
        box = await view.bounding_box()
    except Exception:
        return False
    if not box or not png:
        return False
    import io
    from PIL import Image
    img = Image.open(io.BytesIO(png))
    iw, ih = img.size
    if config.DEBUG_SHOTS:
        try:
            import os, time as _t
            os.makedirs("hcap_debug", exist_ok=True)
            img.save(f"hcap_debug/{int(_t.time())}_{prompt[:12]}.png")
        except Exception:
            pass
    log.info("hcaptcha 非网格截图 %dx%d prompt=%r", iw, ih, prompt[:40])
    page = cframe.page
    if page is None:
        return False

    def _in_img(pt) -> bool:
        """模型坐标是否在图内（归一化先还原）。越界=VLM 骗答，丢弃。"""
        x, y = float(pt[0]), float(pt[1])
        if x <= 1.0 and y <= 1.0:
            x, y = x * iw, y * ih
        return 0 <= x <= iw and 0 <= y <= ih

    def _xy(pt) -> tuple[float, float]:
        """模型坐标（像素或归一化）→ 页面坐标。"""
        x, y = float(pt[0]), float(pt[1])
        if x <= 1.0 and y <= 1.0:
            x, y = x * iw, y * ih
        return (box["x"] + x * box["width"] / iw,
                box["y"] + y * box["height"] / ih)

    q = (f"Solve the captcha task in this {iw}x{ih}px image. "
         f"Instruction: {prompt}. All coordinates MUST be pixel coordinates "
         f"in this image (origin top-left).")
    is_drag = any(k in prompt for k in ("拖", "拉", "drag", "drop", "move", "移动"))
    try:
        if is_drag:
            sol = await solve_any(img, "dragdrop", q)
            steps = [s for s in (sol.get("steps") or [])
                     if isinstance(s, dict) and s.get("from") and s.get("to")
                     and _in_img(s["from"]) and _in_img(s["to"])]
            log.info("hcaptcha dragdrop steps=%s (in-bounds)", steps)
            if not steps:
                return False
            for st in steps:
                fx, fy = _xy(st["from"])
                tx, ty = _xy(st["to"])
                await page.mouse.move(fx, fy, steps=8)
                await page.mouse.down()
                await page.mouse.move(tx, ty, steps=18)
                await page.mouse.up()
                await asyncio.sleep(0.5)
        else:
            sol = await solve_any(img, "coordinates", q)
            raw = sol.get("coordinates") or []
            # 扁平 [x,y] 单点先包一层再过滤
            if raw and not isinstance(raw[0], (list, tuple)):
                raw = [raw]
            pts = [p for p in raw
                   if isinstance(p, (list, tuple)) and len(p) >= 2
                   and _in_img(p)]
            log.info("hcaptcha coordinates pts=%s (in-bounds)", pts)
            if not pts:
                return False
            for pt in pts:
                x, y = _xy(pt)
                await page.mouse.click(x, y)
                await asyncio.sleep(0.4)
    except Exception as e:
        log.info("hcaptcha 非网格 VLM 解失败: %s", e)
        return False

    for sel in (".button-submit", "button[type='submit']"):
        try:
            btn = cframe.locator(sel).first
            if await btn.count() > 0:
                await btn.click(timeout=3000)
                break
        except Exception:
            continue
    await asyncio.sleep(3)
    log.info("hcaptcha 非网格题已执行提交 task=%s",
             "dragdrop" if is_drag else "coordinates")
    return True


async def _solve_challenge(cframe, max_rounds: int = 6) -> bool:
    """在 challenge iframe 里解图片点选。hCaptcha 任务多是 3x3 .task 格。"""
    for _ in range(max_rounds):
        try:
            prompt = await cframe.locator(".prompt-text, .prompt").inner_text(timeout=5000)
        except Exception:
            return True  # 题面消失=挑战结束
        label = " ".join(prompt.lower().split())
        zh = zh_label(label)
        if zh:
            label = zh
        log.info("hcaptcha prompt=%r label=%r", prompt[:60], label[:60])

        # 格元素：.task（内含 .image）或 .task-image
        tiles = cframe.locator(".challenge-view .task, .task-image")
        n = await tiles.count()
        if n == 0:
            # 非网格题（点选/拖拽/定位）：先 VLM 坐标解题，不可解才 refresh 换题
            if await _solve_nongrid(cframe, prompt):
                continue
            for sel in (".display-refresh", ".refresh", "button[title*='Refresh']",
                        "button[title*='刷新']", "[data-cy='refresh']"):
                try:
                    btn = cframe.locator(sel).first
                    if await btn.count() > 0:
                        await btn.click(timeout=3000)
                        log.info("hcaptcha 非网格题 VLM 不可解，refresh 换题")
                        break
                except Exception:
                    continue
            else:
                return False
            await asyncio.sleep(2)
            continue
        cols = 4 if n >= 16 else 3
        rows = n // cols or 3

        try:
            view = cframe.locator(".challenge-view").first
            png = await view.screenshot()
        except Exception as e:
            log.warning("hcaptcha 挑战截图失败: %s", e)
            return False

        cells: list[int] = []
        try:
            from solver.backends.base import SolveRequest as _Req
            outcome = await _GRID.solve(_Req(
                type="grid", prompt=f"select all squares containing {label}",
                images=[base64.b64encode(png).decode()],
                grid={"rows": rows, "cols": cols}))
            cells = list(outcome.solution.get("cells") or [])
        except Exception:
            try:
                from solver.backends.llm import classify_grid
                from PIL import Image
                import io
                cells = await classify_grid(
                    Image.open(io.BytesIO(png)),
                    f"select all squares containing {label}", rows, cols)
            except Exception as e:
                log.warning("hcaptcha grid 识别失败: %s", e)
                return False

        for i in cells:
            if i >= n:
                continue
            try:
                await tiles.nth(i).click()
                await asyncio.sleep(0.5)
            except Exception:
                continue

        for sel in (".button-submit", "button[type='submit']"):
            try:
                btn = cframe.locator(sel).first
                if await btn.count() > 0:
                    await btn.click(timeout=3000)
                    break
            except Exception:
                continue
        await asyncio.sleep(3)
        try:
            await cframe.locator(".prompt-text, .prompt").wait_for(timeout=4000)
        except Exception:
            return True
    return True


async def solve_hcaptcha(url: str, sitekey: str, user_agent: str = "",
                         proxy: dict | None = None) -> str:
    html = _TEMPLATE.replace("{sitekey}", sitekey)
    idx, browser = await browser_pool.acquire()
    context = None
    try:
        context = await browser_pool.new_context(browser, user_agent=user_agent, proxy=proxy)
        page = await context.new_page()
        await page.add_init_script(browser_pool.STEALTH_INIT)
        pattern = "**/*" if url.endswith("/") else url + "*"
        await page.route(pattern, lambda route: route.fulfill(
            body=html, status=200, content_type="text/html"))
        # 住宅代理逐请求丢包→整页渲染重试（3 次）
        last_err = "hcaptcha 渲染失败"
        for attempt in range(3):
            try:
                await page.goto(url, wait_until="domcontentloaded",
                                timeout=30000)
                # 等 widget iframe → 点 checkbox（代理渲染 ~20-40s）
                deadline = time.time() + 45
                anchor = None
                while time.time() < deadline:
                    anchor = await _frame(page, [
                        'iframe[src*="hcaptcha.com"][src*="checkbox"]',
                        'iframe[data-hcaptcha-widget-id]',
                    ])
                    if anchor:
                        break
                    await asyncio.sleep(0.5)
                if anchor is None:
                    raise SolveError("hcaptcha anchor iframe 未出现")
                clicked = False
                for sel in ("#checkbox", ".check"):
                    try:
                        await anchor.locator(sel).first.click(timeout=3000)
                        clicked = True
                        break
                    except Exception:
                        continue
                if not clicked:
                    await anchor.evaluate(
                        "document.querySelector('#checkbox, .check')?.click()")

                # 等 token 或挑战任务；checkbox 可能死在 checksiteconfig
                # 未就绪前的空点 → 周期性回点直到武装
                deadline = time.time() + 30
                reclick_at = time.time() + 8
                while time.time() < deadline:
                    token = await _token(page)
                    if token:
                        return token
                    cframe = await _frame(page, [
                        'iframe[src*="hcaptcha.com"][src*="challenge"]'])
                    if cframe:
                        try:
                            # 认题面不认格：非网格题（canvas 点选/拖拽）无 .task
                            if await cframe.locator(
                                    ".prompt-text, .prompt").count():
                                break
                        except Exception:
                            pass
                    if time.time() >= reclick_at:
                        try:
                            await anchor.locator(
                                "#checkbox").first.click(timeout=2000)
                        except Exception:
                            try:
                                await anchor.evaluate(
                                    "document.querySelector('#checkbox')"
                                    "?.click()")
                            except Exception:
                                pass
                        reclick_at = time.time() + 6
                    await asyncio.sleep(0.5)

                cframe = await _frame(
                    page, ['iframe[src*="hcaptcha.com"][src*="challenge"]'])
                if cframe is None:
                    token = await _token(page)
                    if token:
                        return token
                    raise SolveError("复选框后既无 token 也无挑战")

                await _solve_challenge(cframe)
                token = await _token(page)
                if token:
                    return token
                raise SolveError("挑战结束但无 h-captcha-response")
            except SolveError as e:
                last_err = f"attempt{attempt + 1}: {e}"
                log.warning("hcaptcha %s", last_err)
                if attempt < 2:
                    await asyncio.sleep(1)
        raise SolveError(f"hcaptcha 三次渲染均失败: {last_err}")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


@register
class HCaptchaBrowserBackend(Backend):
    name = "hcaptcha_browser"
    handles = ("hcaptcha",)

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
            raise SolveError("hcaptcha 需要 page_url + sitekey")
        start = time.time()
        token = await solve_hcaptcha(req.page_url, req.sitekey,
                                     proxy=(req.meta or {}).get("proxy"))
        return SolveOutcome({"token": token}, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
