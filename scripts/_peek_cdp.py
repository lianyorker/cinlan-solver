"""一次性 CDP 窥窗：列出所有 page 的 URL 与正文前 500 字。"""
import asyncio
import sys

from patchright.async_api import async_playwright

STATE = ("() => ({url: location.href, "
         "text: (document.body?.innerText||'').slice(0,800)})")


async def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9301
    pw = await async_playwright().start()
    b = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    for ctx in b.contexts:
        for p in ctx.pages:
            try:
                st = await p.evaluate(STATE)
                print("PAGE", st["url"][:110])
                print(" TXT:", st["text"].encode(
                    "ascii", "replace").decode()[:600])
            except Exception as e:
                print("PAGE", p.url[:80], "eval fail", str(e)[:60])
    await b.close()
    await pw.stop()


asyncio.run(main())
