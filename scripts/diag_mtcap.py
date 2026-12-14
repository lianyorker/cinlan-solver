"""MTCaptcha 活体 DOM 探测：iframe 序列 + checkbox + 挑战 + token 位置。"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"
SITEKEY = "MTPublic-tqNCRE0GS"
URL = "https://www.mtcaptcha.com/"

TEMPLATE = """<!DOCTYPE html><html><head><meta charset="UTF-8">
<script src="https://service.mtcaptcha.com/mtcv1/client/mtcaptcha.min.js" async defer></script>
</head><body><div class="mtcaptcha" data-sitekey="%s"></div></body></html>""" % SITEKEY


async def main() -> None:
    proxy = sys.argv[1] if len(sys.argv) > 1 else ""
    kw = {"headless": True, "executable_path": BROWSER_EXE,
          "args": ["--no-sandbox"]}
    if proxy:
        kw["proxy"] = {"server": proxy}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**kw)
        page = await (await browser.new_context(
            viewport={"width": 1280, "height": 800})).new_page()
        page.on("requestfailed", lambda r: print(f"[reqfail] {r.url[:100]}"))
        # 模板页喂干净 widget（域名走真 www.mtcaptcha.com）
        await page.route("https://www.mtcaptcha.com/*",
                         lambda r: r.fulfill(body=TEMPLATE, status=200,
                                             content_type="text/html"))
        await page.goto(URL, wait_until="domcontentloaded", timeout=30000)

        for i in range(24):
            n_if = await page.evaluate(
                "document.querySelectorAll('iframe').length")
            if n_if:
                break
            await asyncio.sleep(0.5)
        print("iframe count:", n_if)
        for f in page.frames:
            u = f.url or ""
            if u != URL:
                print("frame:", u[:110])
                for sel in ("#mtcaptchaCheckbox", ".mtcaptcha-checkbox",
                            "#mtcaptchaQuestion", ".mtcaptcha-task", ".mtc-image",
                            "img", ".mtc-checkbox", "input[type=checkbox]"):
                    try:
                        n = await f.locator(sel).count()
                        if n:
                            print(f"   {sel} x{n}")
                    except Exception:
                        pass
        # 页面层 token 字段候选
        tok_els = await page.evaluate(
            "[...document.querySelectorAll('textarea,input[type=hidden]')]"
            ".map(e=>({id:e.id,name:e.name,tag:e.tagName}))")
        print("token fields:", tok_els[:8])
        print("verifiedtoken:", await page.evaluate(
            "(document.querySelector('#mtcaptcha-verifiedtoken')||{}).value || '(none)'"))
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
