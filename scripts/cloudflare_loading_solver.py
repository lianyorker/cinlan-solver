"""Cloudflare 懒加载挑战诊断：渲染页面 → dump DOM → 交互触发（填表+提交）→
观察 widget 是否出现 / SDK 是否被拉 / token 是否产出。

用法: python scripts/cloudflare_loading_solver.py <url> [--wait 8000] [--headed]
     [--browser msedge|chrome|chromium]
"""
from __future__ import annotations

import argparse
import asyncio
import json

EXTRACT_JS = """
() => ({
  title: document.title,
  url: location.href,
  iframes: [...document.querySelectorAll('iframe')].map(f => f.src).slice(0, 10),
  tsInput: !!document.querySelector('input[name="cf-turnstile-response"]'),
  cfDiv: !!document.querySelector('.cf-turnstile'),
  sitekeyEls: [...document.querySelectorAll('[data-sitekey]')].map(e => e.getAttribute('data-sitekey')),
  turnstile: typeof window.turnstile,
  scripts: [...document.querySelectorAll('script[src]')].map(s => s.src).filter(u => /turnstile|recaptcha|hcaptcha|cloudflare|challenge/i.test(u)),
  bodyStart: (document.body?.innerText || '').slice(0, 300),
})
"""


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--wait", type=int, default=8000)
    ap.add_argument("--browser", default="msedge",
                    choices=["msedge", "chrome", "chromium"])
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()

    from patchright.async_api import async_playwright
    pw = await async_playwright().start()
    browser = await pw.chromium.launch(channel=args.browser,
                                       headless=not args.headed)
    ctx = await browser.new_context()
    page = await ctx.new_page()
    errors: list[str] = []
    captcha_reqs: list[str] = []
    page.on("console", lambda m: errors.append(f"[console.{m.type}] {m.text[:200]}")
            if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: errors.append(f"[pageerror] {str(e)[:300]}"))
    page.on("request", lambda r: captcha_reqs.append(r.url[:200])
            if any(k in r.url for k in ("challenges.cloudflare", "recaptcha",
                                        "hcaptcha", "turnstile")) else None)
    try:
        await page.goto(args.url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(args.wait)
        info = await page.evaluate(EXTRACT_JS)
        mounts = await page.evaluate("""
            () => ({appChildren: document.getElementById('app')?.childElementCount ?? -1,
                    rootChildren: document.getElementById('root')?.childElementCount ?? -1,
                    bodyChildren: document.body?.childElementCount ?? -1,
                    html: document.body?.innerHTML?.slice(0, 400) || ''})
        """)
        info["mounts"] = mounts
        info["errors"] = errors[:20]
        print(json.dumps(info, ensure_ascii=True, indent=1))

        # 可疑 iframe 的 outerHTML
        iframe_html = await page.evaluate("""
            () => [...document.querySelectorAll('iframe')].map(f => f.outerHTML.slice(0, 400))
        """)
        print("IFRAME_HTML:", json.dumps(iframe_html, ensure_ascii=True))

        # 交互触发懒加载 widget
        print("--- interactive probe ---")
        for sel in ('input[type="email"]', 'input[name="email"]', 'input[autocomplete="username"]',
                    'input'):
            loc = page.locator(sel).first
            if await loc.count() > 0:
                try:
                    await loc.click(timeout=2000)
                    await loc.fill("test@example.com")
                    print("filled:", sel)
                    break
                except Exception:
                    continue
        for sel in ('input[type="password"]', 'input[autocomplete="current-password"]'):
            loc = page.locator(sel).first
            if await loc.count() > 0:
                try:
                    await loc.fill("TestPass123!")
                    print("filled password:", sel)
                    break
                except Exception:
                    continue
        for sel in ('button[type="submit"]', 'button:has-text("登录")', 'button:has-text("登")',
                    'form button'):
            loc = page.locator(sel).first
            if await loc.count() > 0:
                try:
                    await loc.click(timeout=2000)
                    print("clicked submit:", sel)
                    break
                except Exception:
                    continue
        for _ in range(6):
            await page.wait_for_timeout(2000)
            info2 = await page.evaluate(EXTRACT_JS)
            if (info2["tsInput"] or info2["cfDiv"] or info2["sitekeyEls"]
                    or info2["turnstile"] != "undefined" or info2["iframes"]):
                print(json.dumps(info2, ensure_ascii=True, indent=1))
                break
        else:
            print("no widget after interaction")
        print("captcha_reqs:", captcha_reqs[:20])
        print("errors2:", errors[:20])
    except Exception as e:  # noqa: BLE001
        print("GOTO_FAILED:", type(e).__name__, e)
        print("errors:", errors[:20])
    finally:
        await ctx.close()
        await browser.close()
        await pw.stop()


if __name__ == "__main__":
    asyncio.run(main())
