"""进程内浏览器池：Camoufox（默认）或 patchright chromium。

池里常驻 browser 实例；每次求解开新 context（独立 UA / sec-ch-ua / 可选代理），
用完归还，断连自动换新。lazy 启动——第一次 token 类任务才拉起。
"""
from __future__ import annotations

import asyncio
import logging

from solver import config

log = logging.getLogger("cinlan-solver.browser")

_pool: asyncio.Queue | None = None
_playwright = None
_camoufox = None
_lock = asyncio.Lock()


async def _start_one():
    """起一个新浏览器实例，进池。"""
    global _playwright, _camoufox
    if config.BROWSER_KIND == "camoufox":
        from camoufox.async_api import AsyncCamoufox
        if _camoufox is None:
            _camoufox = AsyncCamoufox(headless=config.BROWSER_HEADLESS)
        return await _camoufox.start()
    from patchright.async_api import async_playwright
    if _playwright is None:
        _playwright = await async_playwright().start()
    args = ["--window-position=0,0", "--force-device-scale-factor=1"]
    if config.BROWSER_EXE:
        # 自定义可执行路径（如 ungoogled-chromium）优先于 channel
        return await _playwright.chromium.launch(
            executable_path=config.BROWSER_EXE,
            headless=config.BROWSER_HEADLESS, args=args)
    channel = config.BROWSER_KIND if config.BROWSER_KIND in ("chrome", "msedge") else "chromium"
    if channel == "msedge":
        args.append("--disable-features=msTrackingPrevention")
    return await _playwright.chromium.launch(
        channel=channel, headless=config.BROWSER_HEADLESS, args=args)


async def get_pool() -> asyncio.Queue:
    global _pool
    if _pool is not None:
        return _pool
    async with _lock:
        if _pool is None:
            _pool = asyncio.Queue()
            for i in range(config.BROWSER_POOL_SIZE):
                browser = await _start_one()
                await _pool.put((i + 1, browser))
            log.info("browser pool ready: %s x%d", config.BROWSER_KIND, config.BROWSER_POOL_SIZE)
    return _pool


async def acquire():
    pool = await get_pool()
    return await pool.get()


async def release(item) -> None:
    idx, browser = item
    try:
        if hasattr(browser, "is_connected") and not browser.is_connected():
            browser = await _start_one()
        await _pool.put((idx, browser))
    except Exception:
        try:
            await _pool.put((idx, await _start_one()))
        except Exception:
            pass


async def new_context(browser, user_agent: str = "", proxy: dict | None = None):
    opts: dict = {}
    if user_agent:
        opts["user_agent"] = user_agent
    if proxy:
        opts["proxy"] = proxy
    return await browser.new_context(**opts)


STEALTH_INIT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = window.chrome || {runtime: {}, loadTimes: function(){}, csi: function(){}};
"""

ANTI_SHADOW_INIT = """
(function(){
  const orig = Element.prototype.attachShadow;
  Element.prototype.attachShadow = function(init){
    const root = orig.call(this, init);
    if (init.mode === 'closed') window.__lastClosedShadowRoot = root;
    return root;
  };
})();
"""
