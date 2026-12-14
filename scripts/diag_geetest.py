"""GeeTest v4 面板渲染诊断：渲染模板页 → 打印 console + window 状态 + 截图。

用法：python scripts/diag_geetest.py [captcha_id] [wait_s]
"""
import asyncio
import sys

from patchright.async_api import async_playwright

BROWSER_EXE = r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe"

TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>GeeTest</title>
<script src="https://static.geetest.com/v4/gt4.js"></script>
<script>
window.__gt_result = null; window.__gt_error = null; window.__dbg = [];
window.addEventListener('error', function(e) {
  window.__dbg.push('onerror: ' + e.message + ' @' + (e.filename||'').slice(-40));
});
window.addEventListener('unhandledrejection', function(e) {
  window.__dbg.push('rej: ' + (e.reason && e.reason.message || e.reason));
});
function boot() {
  if (typeof initGeetest4 === 'undefined') { setTimeout(boot, 300); return; }
  window.__dbg.push('initGeetest4 defined, calling');
  initGeetest4({
    captchaId: 'CAPTCHA_ID',
    product: 'bind',
    language: 'eng',
    protocol: 'https://'
  }, function(captcha) {
    window.__dbg.push('CB fired, captcha=' + typeof captcha);
    window.__gt_captcha = captcha;
    captcha.onSuccess(function() { window.__gt_result = captcha.getValidate(); });
    captcha.onError(function(e) {
      window.__gt_error = e && (e.msg || JSON.stringify(e)) || 'error';
    });
    captcha.onReady(function() { window.__gt_ready = true; });
    captcha.appendTo('#gt');
    window.__cs_show = function() { captcha.showBox(); };
  });
  window.__dbg.push('initGeetest4 returned');
}
boot();
</script>
</head><body style="background:#f5f5f5"><div id="gt"></div></body></html>"""


async def main() -> None:
    captcha_id = sys.argv[1] if len(sys.argv) > 1 else "647f5ed2ed8acb4be36784e01556bb71"
    wait_s = float(sys.argv[2]) if len(sys.argv) > 2 else 15.0
    url = "https://www.geetest.com/en/demo"

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True, executable_path=BROWSER_EXE, args=["--no-sandbox"])
        context = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await context.new_page()
        page.on("console", lambda m: print(f"[console.{m.type}] {m.text[:200]}"))
        page.on("requestfailed", lambda r: print(f"[reqfail] {r.url[:120]}"))

        html = TEMPLATE.replace("CAPTCHA_ID", captcha_id)
        pattern = "**/*" if url.endswith("/") else url + "*"
        await page.route(pattern, lambda r: r.fulfill(
            body=html, status=200, content_type="text/html"))
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)

        for i in range(int(wait_s)):
            state = await page.evaluate("""({
                gt4: typeof initGeetest4,
                G4: typeof window.Geetest4,
                cs: typeof window.__cs_show,
                captcha: typeof window.__gt_captcha,
                err: window.__gt_error,
                dbg: (window.__dbg || []).slice(-6),
                bg: document.querySelectorAll('.geetest_bg').length,
            })""")
            print(f"[{i+1}s] {state}")
            if state.get("err") or state.get("res") or state.get("cs") == "function":
                break
            await asyncio.sleep(1)

        # 仿 backend：pre_interact ~2.5s 鼠标摇晃，再调 __cs_show
        import random
        for _ in range(5):
            await page.mouse.move(random.uniform(200, 1100), random.uniform(200, 700),
                                  steps=random.randint(8, 20))
            await asyncio.sleep(random.uniform(0.2, 0.4))
        loc = await page.evaluate("location.href")
        scripts = await page.evaluate("[...document.scripts].map(s=>s.src).filter(Boolean)")
        print(f"\n[page] location={loc}\n[page] scripts={scripts}")
        t1 = await page.evaluate("typeof window.__cs_show")
        print(f"[pre-eval] typeof __cs_show = {t1}")
        try:
            await page.evaluate("window.__cs_show()")
            print("[eval] __cs_show() ok")
        except Exception as e:
            print(f"[eval] __cs_show() FAIL: {e}")
        # 面板出现后等 6s
        for i in range(6):
            st2 = await page.evaluate("""({
                cs: typeof window.__cs_show,
                err: window.__gt_error, res: !!window.__gt_result,
                bg: document.querySelectorAll('.geetest_bg').length,
            })""")
            print(f"[post {i+1}s] {st2}")
            if st2.get("bg") or st2.get("err") or st2.get("res"):
                break
            await asyncio.sleep(1)

        png = await page.screenshot()
        with open("scripts/geetest_diag.png", "wb") as f:
            f.write(png)
        body = await page.evaluate("document.body.innerHTML.slice(0,800)")
        print("\nbody[:800]:", body)
        for sel in (".geetest_bg", ".geetest_slice_bg", ".geetest_slider_button",
                    ".geetest_canvas_bg", ".geetest_refresh"):
            try:
                html = await page.evaluate(
                    f"(document.querySelector('{sel}') || {{}}).outerHTML || 'NONE'")
                print(f"\n[{sel}]\n{html[:500]}")
            except Exception as e:
                print(f"\n[{sel}] ERR {e}")
        # 找 slider/btn/track 相关类名
        classes = await page.evaluate("""(() => {
            const s = new Set();
            document.querySelectorAll('[class*=geetest]').forEach(el => {
                el.classList.forEach(c => {
                    if (/slider|btn|track|panel|wrap$|next|bar/i.test(c)) s.add(c);
                });
            });
            return [...s].sort();
        })()""")
        print("\nclasses with slider/btn/track:", classes)
        wrap = await page.evaluate(
            "(document.querySelector('[class*=geetest_wrap]') || {}).outerHTML || 'NONE'")
        print("\n[geetest_wrap]\n", wrap[:1500])
        print("screenshot -> scripts/geetest_diag.png")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
