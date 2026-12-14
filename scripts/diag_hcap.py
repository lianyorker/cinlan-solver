"""hCaptcha demo 挑战结构诊断：checkbox→challenge iframe→prompt/task 元素。"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"
URL = "https://accounts.hcaptcha.com/demo"
SITEKEY = "a5f74b19-9e45-40e0-b45d-47ff91b7a6c2"

TEMPLATE = """<!DOCTYPE html><html><head><meta charset="UTF-8">
<script src="https://js.hcaptcha.com/1/api.js?render=explicit" async defer></script>
<script>
function renderHcap() {
  if (typeof hcaptcha === 'undefined') { setTimeout(renderHcap, 300); return; }
  hcaptcha.render('hcap', { sitekey: '%s',
    callback: function(t) { document.documentElement.dataset.hcap_token = t; }});
}
renderHcap();</script></head>
<body><div id="hcap"></div></body></html>""" % SITEKEY


async def main() -> None:
    proxy_arg = sys.argv[1] if len(sys.argv) > 1 else ""
    kw = {"headless": True, "executable_path": BROWSER_EXE,
          "args": ["--no-sandbox"]}
    if proxy_arg:
        from urllib.parse import urlparse
        u = urlparse(proxy_arg if "://" in proxy_arg
                     else "http://" + proxy_arg)
        kw["proxy"] = {"server": f"{u.scheme}://{u.hostname}:{u.port or 80}"}
        if u.username:
            kw["proxy"]["username"] = u.username
            kw["proxy"]["password"] = u.password or ""
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(**kw)
        page = await (await browser.new_context(
            viewport={"width": 1280, "height": 800})).new_page()
        page.on("requestfailed", lambda r: print(f"[reqfail] {r.url[:100]}"))
        def _resp(r):
            if "hcaptcha.com" in r.url:
                print(f"[resp {r.status}] {r.url[:95]}")
        page.on("response", _resp)
        await page.route("https://accounts.hcaptcha.com/demo*",
                         lambda r: r.fulfill(body=TEMPLATE, status=200,
                                             content_type="text/html"))
        await page.goto(URL, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)
        print("api.js resp:",
              [r.status for r in getattr(page, "_hcap_resps", [])] or
              await page.evaluate("typeof hcaptcha"))
        print("hcaptcha global:", await page.evaluate("typeof hcaptcha"))

        # 等 checkbox iframe → 点
        afr = None
        for _ in range(90):
            for f in page.frames:
                u = f.url or ""
                if u != URL and ("checkbox" in u or
                                 ("hcaptcha" in u and "challenge" not in u
                                  and u != URL)):
                    afr = f
                    break
            if afr:
                break
            await asyncio.sleep(0.5)
        print("anchor frame:", afr.url[:80] if afr else None)
        if afr:
            # frame 对象先出现，内部 bundle 还在 init——多等文档就绪
            for _ in range(40):
                try:
                    n = await afr.evaluate(
                        "document.body.children.length")
                    if n and n > 1:
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.5)
            # dump anchor 内全部可点元素 + 空则打 innerHTML
            try:
                els = await afr.evaluate(
                    "[...document.querySelectorAll('[role],button,input,a,div[id],span[id]')]"
                    ".slice(0,25).map(e=>({tag:e.tagName,id:e.id,role:e.getAttribute('role'),cls:e.className.slice(0,40)}))")
                for e in els:
                    print("  anchor-el:", e)
                if not els:
                    html = await afr.evaluate("document.body.innerHTML.slice(0,1500)")
                    print("  anchor-html:", html[:1400])
                    print("  nested-iframes:", await afr.evaluate(
                        "document.querySelectorAll('iframe').length"))
            except Exception as e:
                print("anchor dump:", e)
            for sel in ("#checkbox", "[role=checkbox]", ".check", "#box",
                        ".display .check", "input[type=checkbox]"):
                try:
                    loc = afr.locator(sel).first
                    if await loc.count() > 0:
                        await loc.click(timeout=2000, force=True)
                        print(f"clicked {sel}")
                        break
                except Exception:
                    continue
        # challenge iframe 等任务元素（30s），再 dump
        for _ in range(60):
            cfr = None
            for f in page.frames:
                if "challenge" in (f.url or "") and "hcaptcha" in f.url:
                    cfr = f
                    break
            if cfr:
                try:
                    n = await cfr.locator(
                        ".task-image, .task, .challenge-view .task").count()
                    if n:
                        print(f"task tiles ready: {n}")
                        break
                except Exception:
                    pass
            await asyncio.sleep(0.5)
        await asyncio.sleep(2)

        # dump 所有 frame + challenge 内结构
        for f in page.frames:
            u = f.url or ""
            tag = "challenge" if "challenge" in u else ("anchor" if "checkbox" in u else "page")
            print(f"frame[{tag}]: {u[:90]}")
            if "challenge" not in u:
                continue
            for sel in (".prompt-text", ".prompt", ".task-image",
                        ".challenge-view .task", ".challenge-container",
                        ".button-submit", ".display-language",
                        ".task", "img", "canvas", ".challenge-image"):
                try:
                    n = await f.locator(sel).count()
                    if n:
                        txt = ""
                        try:
                            txt = (await f.locator(sel).first.inner_text(timeout=800))[:60]
                        except Exception:
                            pass
                        print(f"   {sel} x{n}  '{txt}'")
                except Exception as e:
                    print(f"   {sel} err: {e}")
            try:
                print("   body children:",
                      await f.evaluate("document.body.children.length"))
                html = await f.evaluate(
                    "document.querySelector('.challenge-container')"
                    "?.innerHTML.slice(0,1200)")
                print("   container:", (html or "(empty)")[:1100])
            except Exception as e:
                print("   container dump:", e)
        print("token:", await page.evaluate(
            "document.documentElement.dataset.hcap_token || '(none)'"))
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
