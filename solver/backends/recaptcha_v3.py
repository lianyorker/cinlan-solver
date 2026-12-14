"""reCAPTCHA v3 浏览器 backend：route-fulfill 干净页 + grecaptcha.execute 拿 token。

v3 无交互挑战，纯打分 token——api.js?render=sitekey 加载后
grecaptcha.execute(sitekey, {action}) 直接返回，是四类 token 型中最便宜的一类。
enterprise 版本用 grecaptcha.enterprise.execute，req.meta["enterprise"]=1 指定。
"""
from __future__ import annotations

import asyncio
import logging
import time

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool

log = logging.getLogger("cinlan-solver.recaptcha_v3")

_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>reCAPTCHA v3</title>
<script src="https://www.google.com/recaptcha/{api}.js?render={sitekey}"></script>
</head><body></body></html>"""

# 主 realm 执行脚本：patchright 的 page.evaluate 进隔离世界看不到页面 JS
# 全局——注入 DOM <script src>（同源路由供文件，过 CSP）在主 realm 跑
# execute，结果写 documentElement.dataset（DOM 属性跨 realm 可读）。
_EXEC_JS = """(function go(){
  var o = %s;
  if (typeof o === 'object' && typeof o.execute === 'function') {
    o.ready(function(){
      o.execute(%r, {action: %r})
        .then(function(t){document.documentElement.dataset.v3tok=t;})
        .catch(function(e){document.documentElement.dataset.v3err=String(e);});
    });
  } else setTimeout(go, 200);
})();"""


async def _inject_execute(page, obj: str, sitekey: str, action: str) -> None:
    """DOM 注入 __v3_exec.js（route 供源文件），让主 realm 跑 execute 写 dataset。"""
    await page.evaluate(
        "var s=document.createElement('script');"
        "s.src='/__v3_exec.js';document.head.appendChild(s)")


async def _wait_token(page, timeout_s: float = 15.0) -> str:
    """轮询 dataset.v3tok / v3err。"""
    for _ in range(int(timeout_s / 0.5)):
        tok = await page.evaluate("document.documentElement.dataset.v3tok || ''")
        if tok:
            return tok
        err = await page.evaluate("document.documentElement.dataset.v3err || ''")
        if err:
            raise SolveError(f"grecaptcha.execute 报错: {err[:120]}")
        await asyncio.sleep(0.5)
    return ""


async def solve_recaptcha_v3(url: str, sitekey: str, action: str = "submit",
                             enterprise: bool = False, user_agent: str = "",
                             proxy: dict | None = None) -> str:
    api = "enterprise" if enterprise else "api"
    obj = "grecaptcha.enterprise" if enterprise else "grecaptcha"
    html = _TEMPLATE.format(api=api, sitekey=sitekey)
    exec_js = _EXEC_JS % (obj, sitekey, action)
    idx, browser = await browser_pool.acquire()
    context = None
    last_err: str = ""
    try:
        context = await browser_pool.new_context(browser, user_agent=user_agent, proxy=proxy)
        for mode in ("template", "site"):
            page = await context.new_page()
            try:
                await page.add_init_script(browser_pool.STEALTH_INIT)
                # 同源供主 realm 执行脚本
                await page.route("**/__v3_exec.js", lambda route: route.fulfill(
                    body=exec_js, status=200,
                    content_type="application/javascript"))
                if mode == "template":
                    pattern = "**/*" if url.endswith("/") else url + "*"
                    await page.route(pattern, lambda route: route.fulfill(
                        body=html, status=200, content_type="text/html"))
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)

                await _inject_execute(page, obj, sitekey, action)
                token = await _wait_token(page)
                if token:
                    return token
                last_err = f"grecaptcha.execute 未出 token（{mode}）"
                await page.close()
            except SolveError:
                raise
            except Exception as e:
                last_err = f"{mode}: {type(e).__name__}: {e}"
                try:
                    await page.close()
                except Exception:
                    pass
        raise SolveError(last_err or "recaptcha_v3 两种模式均失败")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


@register
class RecaptchaV3BrowserBackend(Backend):
    name = "recaptcha_v3_browser"
    handles = ("recaptcha_v3", "recaptcha_enterprise_v3")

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
            raise SolveError("recaptcha_v3 需要 page_url + sitekey")
        start = time.time()
        enterprise = (req.type == "recaptcha_enterprise_v3"
                      or bool((req.meta or {}).get("enterprise")))
        action = req.action or (req.meta or {}).get("pageAction") or "submit"
        token = await solve_recaptcha_v3(
            req.page_url, req.sitekey, action=action, enterprise=enterprise,
            proxy=(req.meta or {}).get("proxy"))
        return SolveOutcome({"token": token, "action": action}, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
