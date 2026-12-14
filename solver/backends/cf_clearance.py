"""cf_clearance 浏览器 backend：真实打开被 Cloudflare 拦的页面，等挑战自解后
回 cf_clearance cookie + userAgent（与 CapMonster DataDome/CF 交付形态一致）。

适用：5 秒盾（Just a moment）/ managed challenge / waiting room。
解出的 cookie 绑定当时的 UA 与出口 IP——调用方用同一 UA + proxy 才能用。
"""
from __future__ import annotations

import asyncio
import logging
import time

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool

log = logging.getLogger("cinlan-solver.cf_clearance")

_CHALLENGE_SIGNS = (
    "just a moment", "checking your browser", "please wait",
    "ddos protection", "attention required",
)


async def solve_cf_clearance(url: str, user_agent: str = "",
                             proxy: dict | None = None,
                             wait_s: int = 60) -> dict:
    idx, browser = await browser_pool.acquire()
    context = None
    try:
        context = await browser_pool.new_context(browser, user_agent=user_agent, proxy=proxy)
        page = await context.new_page()
        await page.add_init_script(browser_pool.STEALTH_INIT)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            log.warning("goto %s: %s", url, e)

        deadline = time.time() + wait_s
        while time.time() < deadline:
            cookies = await context.cookies()
            clear = next((c for c in cookies if c["name"] == "cf_clearance"), None)
            if clear:
                ua = user_agent or await page.evaluate("navigator.userAgent")
                return {"cf_clearance": clear["value"],
                        "cookies": {c["name"]: c["value"] for c in cookies},
                        "userAgent": ua,
                        "domain": clear.get("domain", "")}
            # 挑战页面也可能卡在交互（turnstile 内嵌）——尝试点 checkbox
            try:
                frame = await (await page.locator(
                    'iframe[src*="challenges.cloudflare.com"]').first.element_handle()).content_frame()
                if frame:
                    box = frame.locator('input[type="checkbox"]')
                    if await box.count() > 0:
                        await box.first.click(timeout=800)
            except Exception:
                pass
            await asyncio.sleep(2)
        raise SolveError(f"{wait_s}s 内未拿到 cf_clearance（可能挑战未过或站点无挑战）")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


@register
class CFClearanceBrowserBackend(Backend):
    name = "cf_clearance_browser"
    handles = ("cf_clearance",)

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
            raise SolveError("cf_clearance 需要 page_url")
        start = time.time()
        meta = req.meta or {}
        wait_s = int(meta.get("wait_seconds", 60))
        sol = await solve_cf_clearance(
            req.page_url, user_agent=meta.get("user_agent", ""),
            proxy=meta.get("proxy"), wait_s=wait_s)
        return SolveOutcome(sol, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
