"""FunCaptcha (Arkose) demo 探测：frame URL 序列 + widget DOM + token 位置。"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"
URL = "https://demo.arkoselabs.com/"


async def main() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True, executable_path=BROWSER_EXE, args=["--no-sandbox"])
        page = await (await browser.new_context(
            viewport={"width": 1280, "height": 800})).new_page()
        page.on("requestfailed", lambda r: print(f"[reqfail] {r.url[:100]}"))
        try:
            await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            print("goto:", e)
        for i in range(30):
            frames = [f.url for f in page.frames]
            n_if = await page.evaluate("document.querySelectorAll('iframe').length")
            print(f"[{i * 0.5:.1f}s] frames={len(frames)} iframe_els={n_if}")
            for u in frames:
                if u != URL:
                    print("   ", u[:110])
            if n_if > 0:
                break
            await asyncio.sleep(0.5)

        # #arkose 容器内 HTML + 回调就位情况
        print("arkose-html:", (await page.evaluate(
            "document.querySelector('#arkose')?.innerHTML || '(empty)'"))[:400])
        print("loadArkose:", await page.evaluate("typeof loadArkose"))
        print("challenge cand:", await page.evaluate(
            "document.querySelectorAll('[data-e2e],[class*=arkose],[id*=fc-],[id*=arkose]').length"))

        # 页面 widget 容器 + 可能的 sitekey
        info = await page.evaluate(
            "({iframes: [...document.querySelectorAll('iframe')].map(e=>({id:e.id,src:e.src.slice(0,90)})),"
            " pkeys: [...document.querySelectorAll('[data-pkey],[data-sitekey]')].map(e=>e.getAttribute('data-pkey')||e.getAttribute('data-sitekey'))})")
        print("iframes:", info["iframes"])
        print("pkeys:", info["pkeys"])
        # 页面源码里抠 key
        html = await page.content()
        import re
        keys = set(re.findall(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}", html))
        print("uuid-keys:", sorted(keys)[:10])
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
