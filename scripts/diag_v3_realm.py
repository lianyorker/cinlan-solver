"""reCAPTCHA v3 realm 隔离验证：DOM 注入 script 读主 realm 的 grecaptcha。"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"
URL = "https://2captcha.com/demo/recaptcha-v3"


async def main() -> None:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True, executable_path=BROWSER_EXE, args=["--no-sandbox"])
        page = await (await browser.new_context(
            viewport={"width": 1280, "height": 800})).new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(5)

        n = await page.evaluate("document.querySelectorAll('iframe').length")
        print("iframes:", n)

        # 往页面 DOM 插 script（跑主 realm），结果写 dataset（跨 realm 可读）
        await page.evaluate(
            "var s=document.createElement('script');"
            "s.text='document.documentElement.dataset.chk="
            "(typeof grecaptcha)+\"|\"+(typeof ___grecaptcha_cfg)+"
            "\"|\"+(typeof grecaptcha===\"object\"?typeof grecaptcha.execute:\"-\")';"
            "document.body.append(s)")
        await asyncio.sleep(1)
        print("main-realm typeof:", await page.evaluate(
            "document.documentElement.dataset.chk"))

        # 再测：主 realm 直接 execute（script 注入版拿 token）
        await page.evaluate(
            "var s=document.createElement('script');"
            "s.text='if(typeof grecaptcha===\"object\"&&grecaptcha.execute){"
            "grecaptcha.execute(\"6Lcyqq8oAAAAAJE7eVJ3aZp_hnJcI6LgGdYD8lge\",{action:\"submit\"})"
            ".then(t=>document.documentElement.dataset.tok=t.slice(0,40))}';"
            "document.body.append(s)")
        await asyncio.sleep(4)
        print("token40:", await page.evaluate(
            "document.documentElement.dataset.tok"))
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
