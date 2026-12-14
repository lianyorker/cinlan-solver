"""reCAPTCHA v3 诊断：真实页 + 模板页两种模式下 grecaptcha/api.js 状态。"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"
SITEKEY = "6LfB5_IbAAAAAMCtsjEHEHKqcB9iQocwwxTiihJu"
URL = "https://2captcha.com/demo/recaptcha-v3"

TEMPLATE = f"""<!DOCTYPE html><html><head><meta charset="UTF-8">
<script src="https://www.google.com/recaptcha/api.js?render={SITEKEY}"></script>
</head><body></body></html>"""


async def probe(page, label: str, wait_s: int = 12) -> None:
    for i in range(wait_s):
        st = await page.evaluate("""({
            grecaptcha: typeof grecaptcha,
            execute: typeof grecaptcha === 'object' && typeof grecaptcha.execute,
            cfg: typeof ___grecaptcha_cfg,
            api_scripts: [...document.scripts].filter(s => s.src.includes('recaptcha')).map(s => s.src.slice(0, 80)),
        })""")
        print(f"[{label} {i+1}s] {st}")
        if st.get("execute"):
            break
        await asyncio.sleep(1)
    if st.get("execute"):
        tok = await page.evaluate(
            f"grecaptcha.execute({SITEKEY!r}, {{action: 'submit'}})")
        print(f"[{label}] token={str(tok)[:60]}...")


async def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "both"
    proxy = sys.argv[2] if len(sys.argv) > 2 else ""
    launch_kw = {"headless": True, "executable_path": BROWSER_EXE,
                 "args": ["--no-sandbox"]}
    if proxy:
        launch_kw["proxy"] = {"server": proxy}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**launch_kw)
        context = await browser.new_context(viewport={"width": 1280, "height": 800})

        def _watch(page, tag):
            page.on("requestfailed", lambda r: print(f"[{tag} reqfail] {r.url[:110]}"))
            page.on("response", lambda r: print(f"[{tag} resp {r.status}] {r.url[:110]}")
                    if ("google.com/recaptcha" in r.url or "gstatic" in r.url) else None)
            page.on("console", lambda m: print(f"[{tag} console.{m.type}] {m.text[:140]}")
                    if "recaptcha" in m.text.lower() else None)

        if mode in ("both", "site"):
            page = await context.new_page()
            _watch(page, "site")
            await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            await probe(page, "site")
            await page.close()

        if mode in ("both", "template"):
            page = await context.new_page()
            _watch(page, "tpl")
            await page.route(URL + "*", lambda r: r.fulfill(
                body=TEMPLATE, status=200, content_type="text/html"))
            await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            await probe(page, "template")
            await page.close()

        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
