"""通用 iframe-widget 浏览器 backend：vendor 表驱动的 checkbox+challenge 流程。

与 recaptcha/hcaptcha 同构（template 注 api.js → anchor 点 checkbox →
challenge iframe 内题面→grid/slide 本地管线 → Verify → 页面隐藏 token 回填），
差异收敛进 VENDORS 表——探到一家实锤一家，没探实的选择器留 TODO
自然 SolveError 落 external 兜底，绝不拿猜的选择器上线。

现状：本机出口 IP 被多家 captcha CDN 入口层打分——
  - Arkose funcaptcha：api.js 加载但 loadArkose 回调不触发（源头拒）
  - mtcaptcha：主 JS 200，widget iframe.html 浏览器内 reqfail（curl 200）
  → 选择器实测解锁依赖干净住宅 IP（meta.proxy）。
"""
from __future__ import annotations

import asyncio
import logging
import time

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool

log = logging.getLogger("cinlan-solver.widget")

# ============================== vendor 表 ==============================
# 字段：
#   api_js        页面注入的 api.js URL（template 模式）
#   widget        页面容器选择器（{key} 替换 sitekey）
#   anchor_iframe anchor iframe src 子串（先 src*= 匹配再 fallback 容器内 iframe）
#   checkbox      anchor 内 checkbox/容器点击选择器
#   challenge_iframe 挑战 iframe src 子串
#   challenge_sels (prompt_sel, task_sel, submit_sel)——probe 实测回填
#   token_sel     页面隐藏 token input/textarea 选择器
VENDORS: dict[str, dict] = {
    "mtcaptcha": {
        "api_js": "https://service.mtcaptcha.com/mtcv1/client/mtcaptcha.min.js",
        "widget": '<div class="mtcaptcha" data-sitekey="{key}"></div>',
        "anchor_iframe": "iframe.html",
        "checkbox": "#mtcaptcha-checkbox, .mtcaptcha-checkbox, input[type=checkbox]",
        "challenge_iframe": "",      # TODO：iframe.html 本机 reqfail 未探到
        "challenge_sels": (None, None, None),
        "token_sel": "input[name='mtcaptcha-verifiedtoken'],"
                   " textarea[id^='mtcaptcha-verifiedtoken']",
    },
    # funcaptcha：Arkose 源头拒本机——等干净环境探完再入表
}

_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<script src="{api_js}" async defer></script>
</head><body style="background:#f5f5f5;display:flex;justify-content:center;align-items:center;min-height:80vh">
{widget}
</body></html>"""


async def _iframe_by_src(page, frag: str):
    if not frag:
        return None
    for f in page.frames:
        if frag in (f.url or ""):
            return f
    return None


async def _iframe_in_widget(page, widget_sel: str):
    """anchor iframe src 模糊匹配失败 → 容器内第一个 iframe 的 frame 对象。"""
    try:
        el = page.locator(f"{widget_sel} iframe").first
        if await el.count() > 0:
            return await (await el.element_handle()).content_frame()
    except Exception:
        pass
    return None


async def solve_widget(req: SolveRequest, vend: dict,
                       user_agent: str = "", proxy: dict | None = None) -> str:
    """vendor 表驱动 checkbox+challenge 通式流程。"""
    widget_sel = vend["widget"].split(" ")[0].replace("[", "").split("=")[0]
    widget_sel = widget_sel if widget_sel.startswith(".") else "." + widget_sel.lstrip("<").split('"')[1] \
        if '<div class="' in vend["widget"] else vend["widget"]
    # 简化：统一取 widget HTML 里的首个 class
    import re
    cls = re.search(r'class="([^"]+)"', vend["widget"])
    widget_sel = "." + cls.group(1).split()[0] if cls else vend["widget"]

    idx, browser = await browser_pool.acquire()
    context = None
    try:
        context = await browser_pool.new_context(
            browser, user_agent=user_agent, proxy=proxy)
        page = await context.new_page()
        await page.add_init_script(browser_pool.STEALTH_INIT)
        await page.add_init_script(browser_pool.ANTI_SHADOW_INIT)

        html = _TEMPLATE.format(api_js=vend["api_js"], widget=vend["widget"])
        html = html.replace("{key}", req.sitekey)
        pattern = "**/*" if req.page_url.endswith("/") else req.page_url + "*"
        await page.route(pattern, lambda r: r.fulfill(
            body=html, status=200, content_type="text/html"))
        await page.goto(req.page_url, wait_until="domcontentloaded", timeout=30000)

        # 等 anchor iframe 出现（src 匹配 → 容器内 iframe 兜底）
        anchor = None
        deadline = time.time() + 15
        while time.time() < deadline:
            anchor = await _iframe_by_src(page, vend["anchor_iframe"]) \
                or await _iframe_in_widget(page, widget_sel)
            if anchor is not None:
                break
            await asyncio.sleep(0.5)
        if anchor is None:
            raise SolveError(f"{req.type} anchor iframe 未出现")

        # 点 checkbox → 可能直接过或出挑战
        try:
            await anchor.locator(vend["checkbox"]).first.click(timeout=5000)
        except Exception as e:
            log.info("checkbox 点击失败(%s)，继续等 token", e)

        # 轮 token / 挑战 iframe
        deadline = time.time() + 10
        while time.time() < deadline:
            tok = await page.evaluate(
                f"document.querySelector({vend['token_sel']!r})?.value || ''")
            if tok:
                return tok
            cfr = await _iframe_by_src(page, vend["challenge_iframe"]) \
                or await _iframe_in_widget(page, widget_sel)
            if cfr is not None and cfr is not anchor:
                return await _solve_challenge(
                    req, vend, cfr, page)
            await asyncio.sleep(0.5)

        # 最后一轮 token 检查
        tok = await page.evaluate(
            f"document.querySelector({vend['token_sel']!r})?.value || ''")
        if tok:
            return tok
        raise SolveError(f"{req.type} 未拿到 token")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


async def _solve_challenge(req: SolveRequest, vend: dict, cframe, page) -> str:
    """challenge iframe 内解点选。选择器未实测 → SolveError 落 external。"""
    prompt_sel, task_sel, submit_sel = vend["challenge_sels"]
    if not all((prompt_sel, task_sel, submit_sel)):
        raise SolveError(f"{req.type} challenge 选择器未实测（需干净环境 probe）")
    # 题面→grid 本地管线（与 recaptcha/hcaptcha 同管线）
    from solver.backends.grid import GridLocalBackend, zh_label
    for _ in range(6):
        try:
            prompt = await cframe.locator(prompt_sel).inner_text(timeout=5000)
        except Exception:
            return ""  # 题面消失=挑战结束，回外层轮 token
        label = " ".join(prompt.lower().split())
        zh = zh_label(label)
        if zh:
            label = zh
        tiles = cframe.locator(task_sel)
        n = await tiles.count()
        if not n:
            raise SolveError(f"{req.type} 挑战无格元素")
        cols = 4 if n >= 16 else 3
        rows = n // cols or 3
        # 截图整格区域 → grid 判定
        imgs = []
        for i in range(n):
            try:
                imgs.append(await tiles.nth(i).screenshot())
            except Exception:
                pass
        if not imgs:
            raise SolveError(f"{req.type} 格截图失败")
        import base64
        from solver.backends.base import SolveRequest as _SR
        greq = _SR(type="grid",
                   images=[base64.b64encode(b).decode() for b in imgs],
                   prompt=f"select all squares containing {label}",
                   grid={"rows": rows, "cols": cols})
        outcome = await GridLocalBackend().solve(greq)
        cells = outcome.solution.get("cells") or []
        for i in cells:
            try:
                await tiles.nth(i).click(timeout=2000)
            except Exception:
                pass
        try:
            await cframe.locator(submit_sel).first.click(timeout=3000)
        except Exception:
            pass
    return ""


@register
class WidgetBrowserBackend(Backend):
    name = "widget_browser"
    handles = tuple(VENDORS)

    def available(self) -> bool:
        if not super().available():
            return False
        try:
            import patchright  # noqa: F401
            return True
        except ImportError:
            return False

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        vend = VENDORS.get(req.type)
        if not vend:
            raise SolveError(f"widget 未收录 {req.type}")
        if not req.page_url or not req.sitekey:
            raise SolveError(f"{req.type} 需要 page_url + sitekey")
        start = time.time()
        token = await solve_widget(req, vend,
                                   proxy=(req.meta or {}).get("proxy"))
        return SolveOutcome({"token": token}, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
