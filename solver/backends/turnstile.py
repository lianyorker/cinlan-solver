"""Turnstile 浏览器 backend：页面打开 → widget 探测/注入 → token 轮询提取。"""
from __future__ import annotations

import asyncio
import logging
import time

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool

log = logging.getLogger("cinlan-solver.turnstile")

async def _click_strategies(page) -> bool:
    for sel in ('iframe[src*="challenges.cloudflare.com"]', 'iframe[src*="turnstile"]',
                '.cf-turnstile', '[data-sitekey]'):
        try:
            el = page.locator(sel).first
            if await el.count() > 0:
                if sel.startswith("iframe"):
                    frame = await (await el.element_handle()).content_frame()
                    if frame:
                        try:
                            await frame.locator('input[type="checkbox"]').first.click(timeout=1500)
                            return True
                        except Exception:
                            pass
                await el.click(timeout=1000)
                return True
        except Exception:
            continue
    try:
        await page.evaluate("document.querySelector('.cf-turnstile')?.click()")
        return True
    except Exception:
        return False


_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<title>Turnstile</title>
<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>
</head><body style="background:#f5f5f5;display:flex;justify-content:center;align-items:center;min-height:80vh">
<div class="cf-turnstile" data-sitekey="{sitekey}"{extra}></div>
</body></html>"""


def _template_html(sitekey: str, action: str, cdata: str) -> str:
    extra = ""
    if action:
        extra += f' data-action="{action}"'
    if cdata:
        extra += f' data-cdata="{cdata}"'
    return _TEMPLATE.format(sitekey=sitekey, extra=extra)


async def solve_turnstile(url: str, sitekey: str, action: str = "", cdata: str = "",
                          user_agent: str = "", proxy: dict | None = None) -> str:
    idx, browser = await browser_pool.acquire()
    context = None
    try:
        context = await browser_pool.new_context(browser, user_agent=user_agent, proxy=proxy)
        page = await context.new_page()
        await page.add_init_script(browser_pool.STEALTH_INIT)
        await page.add_init_script(browser_pool.ANTI_SHADOW_INIT)

        if sitekey:
            # route-fulfill：同 URL 上喂只含 widget 的干净页，token 仍绑定真实
            # 域名+sitekey，且完全绕开站点 JS（懒加载/检测/干扰全跳过）
            html = _template_html(sitekey, action, cdata)
            pattern = "**/*" if url.endswith("/") else url + "*"
            await page.route(pattern, lambda route: route.fulfill(
                body=html, status=200, content_type="text/html"))
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        else:
            # site-rendered：跑真页面，等页面自己的 widget 产出
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            for _ in range(15):
                found = await page.evaluate(
                    "typeof window.turnstile !== 'undefined' || "
                    "document.querySelectorAll('.cf-turnstile,[data-sitekey],"
                    "iframe[src*=\"challenges.cloudflare.com\"]').length > 0")
                if found:
                    break
                await asyncio.sleep(1)
            log.info("site-rendered 模式（无 sitekey），等待页面 widget 输出")

        await asyncio.sleep(3)

        locator = page.locator('input[name="cf-turnstile-response"]')
        clicks = 0
        for attempt in range(30):
            try:
                n = await locator.count()
                for i in range(min(n, 3)):
                    token = await locator.nth(i).input_value(timeout=500)
                    if token:
                        return token
            except Exception:
                pass
            if attempt > 2 and attempt % 3 == 0 and clicks < 10:
                if await _click_strategies(page):
                    clicks += 1
            await asyncio.sleep(min(0.5 + attempt * 0.05, 2.0))
        raise SolveError("turnstile 30 轮未拿到 token")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


@register
class TurnstileBrowserBackend(Backend):
    name = "turnstile_browser"
    handles = ("turnstile",)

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
        if not req.page_url:
            raise SolveError("turnstile 需要 page_url（sitekey 可选，缺省用页面自渲染 widget）")
        start = time.time()
        token = await solve_turnstile(req.page_url, req.sitekey, req.action, req.cdata,
                                    proxy=req.meta.get("proxy"))
        return SolveOutcome({"token": token}, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
