"""点 Try another way 后枚举选择页选项。"""
import asyncio
import sys

from patchright.async_api import async_playwright


async def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9301
    pw = await async_playwright().start()
    b = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    page = None
    for ctx in b.contexts:
        for p in ctx.pages:
            if "google.com" in p.url:
                page = p
    if page is None:
        print("no google page")
        await b.close()
        await pw.stop()
        return
    print("before:", page.url[:100])
    try:
        await page.evaluate("""() => {
            const els = [...document.querySelectorAll('span,div,button,li,a')];
            const t = els.find(e => /Try another way/i.test(e.innerText||'')
                && (e.innerText||'').length < 30);
            if (t) t.click();
            return !!t;
        }""")
        print("clicked Try another way")
    except Exception as e:
        print("click fail:", str(e)[:80])
    await page.wait_for_timeout(4000)
    print("after:", page.url[:100])
    rows = await page.evaluate("""() => [...document.querySelectorAll(
        '[data-challengeentry],li,div[role="link"],div[role="button"]')]
        .map(e => (e.innerText||'').trim().replace(/\\n/g,' | '))
        .filter(t => t && t.length < 120).slice(0, 15)""")
    import json
    print("ROWS:", json.dumps(rows, ensure_ascii=True)[:600])
    await b.close()
    await pw.stop()


asyncio.run(main())
