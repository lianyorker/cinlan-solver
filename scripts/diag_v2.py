"""reCAPTCHA v2 anchor iframe 出现状态诊断。"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"
URL = "https://2captcha.com/demo/recaptcha-v2"


async def main() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True, executable_path=BROWSER_EXE, args=["--no-sandbox"])
        page = await (await browser.new_context(
            viewport={"width": 1280, "height": 800})).new_page()
        page.on("requestfailed", lambda r: print(f"[reqfail] {r.url[:100]}"))
        await page.goto(URL, wait_until="domcontentloaded", timeout=30000)

        for i in range(16):
            frames = [f.url for f in page.frames]
            rec = [f[:90] for f in frames if "recaptcha" in f or "google" in f]
            widgets = await page.evaluate(
                "({frames: document.querySelectorAll('iframe').length,"
                " widget: !!document.querySelector('.g-recaptcha,[data-sitekey]'),"
                " scripts: [...document.scripts].filter(s=>s.src.includes('recaptcha')).length})")
            print(f"[{i * 0.5:.1f}s] widgets={widgets} recapt_frames={rec}")
            if any("anchor" in f for f in rec):
                break
            await asyncio.sleep(0.5)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
