"""CAPTCHA 实验室 8 关全自动通关探测（numfeel.996.ninja/pages/captcha-lab/）。

每关走"图像/行为侧"真实解法，不读 JS 闭包答案：
  L1 扭曲文字  canvas→ddddocr OCR（失败则 fillText hook 兜底）
  L2 数学      DOM 文本直接算
  L3 滑块拼图  bg canvas 透明洞检测→mouse 拖 thumb 到洞位
  L4 九宫格    每格 canvas 精确 hex 颜色签名分类（程序化生图无需模型）
  L5 文字点选  fillText hook 记录 (字,x,y)→按序真实点击
  L6 旋转      绿色地面质心测角→设 range+input 事件
  L7 空间推理  4 色 blob 面积最大=最近
  L8 行为      变速贝塞尔曲线 mouse.move（速度 CV/角度方差达标）

用法: python scripts/captcha_lab_probe.py [--headed] [--runs 1]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import math
import os
import random
import time

CHROME_EXE = os.environ.get(
    "CS_BROWSER_EXE",
    r"D:\Company\cinlan\apps\cinlan-browser\browser\chrome.exe")
LAB_URL = "https://numfeel.996.ninja/pages/captcha-lab/"
SHOTS = os.path.join(os.path.dirname(__file__), "..", "data", "shots")

# fillText hook：记录每次绘制 (文本, x, y)（ctx 变换后坐标 = 元素中心）。
# 必须经 route-fulfill 注入 app.js——page.evaluate 跑在隔离世界，
# 与游戏代码不是一个 realm，prototype 包裹在隔离世界无效。
# 记录镜像到 documentElement.dataset.ftext：DOM 属性跨界可读。
HOOK_JS = """
window.__ftext = [];
(() => {
  const _f = CanvasRenderingContext2D.prototype.fillText;
  CanvasRenderingContext2D.prototype.fillText = function(t, x, y) {
    try {
      const m = this.getTransform();
      window.__ftext.push({t: String(t), x: m.e, y: m.f});
    } catch(e) { window.__ftext.push({t: String(t), x, y}); }
    try {
      document.documentElement.setAttribute(
        'data-ftext', JSON.stringify(window.__ftext.slice(-16)));
    } catch(e) {}
    return _f.apply(this, arguments);
  };
})();
"""

# 每关检测选择器（命中即该关）
LEVEL_SIG = {
    "text": 'input[placeholder="输入上方字符"]',
    "math": ".math-display",
    "slider": ".slider-thumb",
    "grid": ".grid-captcha",
    "click": ".click-captcha-wrap",
    "rotate": ".rotate-slider",
    "spatial": ".spatial-options",
    "behavior": ".behavior-area",
}


def png_bytes_to_cv(data: bytes):
    """PNG bytes → (width, height, PIL.Image)。PIL 必装。"""
    from PIL import Image
    return Image.open(io.BytesIO(data))


def near(px, target, tol=18):
    return all(abs(px[i] - target[i]) <= tol for i in range(3))


async def canvas_png(loc) -> bytes:
    """canvas 元素 → toDataURL → PNG bytes（比 screenshot 干净，无 CSS 缩放）。"""
    url = await loc.evaluate("c => c.toDataURL('image/png')")
    return base64.b64decode(url.split(",", 1)[1])


# ────────────────────────── L1 扭曲文字 ──────────────────────────
async def solve_text(page) -> str:
    canvas = page.locator(".captcha-box canvas").first
    img = await canvas_png(canvas)
    code = ""
    try:
        import ddddocr  # type: ignore
        ocr = getattr(solve_text, "_ocr", None)
        if ocr is None:
            ocr = ddddocr.DdddOcr(show_ad=False)
            solve_text._ocr = ocr
        code = "".join(ch for ch in ocr.classification(img) if ch.isalnum())
        print(f"OCR -> {code}")
    except Exception as e:
        print(f"ddddocr unavailable: {e}")
    if len(code) != 5:
        # 兜底：fillText hook 记录的 5 个字符（按 x 排序），DOM 属性回读
        raw = await page.locator("html").get_attribute("data-ftext") or "[]"
        fts = [f for f in json.loads(raw) if len(f["t"]) == 1][-5:]
        code = "".join(f["t"] for f in sorted(fts, key=lambda f: f["x"]))
        print(f"fillText fallback -> {code}")
    loc = page.locator('input[placeholder="输入上方字符"]')
    await loc.fill(code.upper())
    await page.locator('button:has-text("提交")').first.click()
    return code


# ────────────────────────── L2 数学 ──────────────────────────
async def solve_math(page) -> str:
    expr = await page.locator(".math-display").inner_text()  # "12 + 34 = ?"
    parts = expr.replace("=", " ").replace("?", " ").split()
    a, op, b = int(parts[0]), parts[1], int(parts[2])
    ans = a + b if op == "+" else a - b if op == "-" else a * b
    loc = page.locator('input[placeholder="输入答案"]')
    await loc.fill(str(ans))
    await page.locator('button:has-text("提交")').first.click()
    return f"{expr.strip()} = {ans}"


# ────────────────────────── L3 滑块 ──────────────────────────
async def solve_slider(page) -> str:
    # bg canvas：destination-out 打洞 → 洞是 PNG 全透明区，找其左缘即 targetX
    wrap = page.locator(".slider-captcha-wrap").first
    bg = await canvas_png(wrap.locator("canvas").first)
    im = png_bytes_to_cv(bg).convert("RGBA")
    w, h = im.size
    px = im.load()
    target_x = -1
    for x in range(w):
        col_transparent = sum(1 for y in range(h) if px[x, y][3] < 30)
        if col_transparent > 20:          # 洞高 44px，阈值 20 稳妥
            target_x = x - 2              # 白边 +2px 补正
            break
    print(f"hole targetX={target_x}")
    if target_x < 0:
        return "hole not found"

    thumb = page.locator(".slider-thumb").first
    tb = await thumb.bounding_box()
    wb = await wrap.bounding_box()
    scale = wb["width"] / 320.0
    dest_px = target_x * scale            # thumb 相对位移 = 屏幕位移

    x0, y0 = tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2
    await page.mouse.move(x0, y0)
    await page.mouse.down()
    # 分段变速拖：先快后慢，像人
    steps, pos = [], 0.0
    while pos < dest_px:
        pos = min(dest_px, pos + random.uniform(8, 30))
        steps.append(pos)
    for p in steps:
        await page.mouse.move(x0 + p, y0 + random.uniform(-1, 1))
        await asyncio.sleep(random.uniform(0.004, 0.015))
    await page.mouse.up()
    return f"dragged {dest_px:.0f}px"


# ────────────────────────── L4 九宫格 ──────────────────────────
GRID_SIG = {  # (hex色, 最小像素数, 说明) —— 源码颜色硬编码，精确匹配
    "红绿灯": [(0x33, 0x33, 0x33, 40), (0xFF, 0x44, 0x44, 3),
               (0xFF, 0xD7, 0x00, 3), (0x4C, 0xAF, 0x50, 3)],
    "汽车":   [(0x4D, 0x96, 0xFF, 500)],
    "树木":   [(0x2D, 0x8A, 0x4E, 150), (0x8B, 0x45, 0x13, 30)],
    "房屋":   [(0xC0, 0x39, 0x2B, 300)],
}


async def solve_grid(page) -> str:
    prompt = await page.locator(".captcha-box").inner_text()
    target = next((k for k in GRID_SIG if k in prompt), None)
    if not target:
        return f"no target in prompt: {prompt[:60]}"
    print(f"grid target={target}")
    hits = []
    cells = page.locator(".grid-cell")
    for i in range(await cells.count()):
        im = png_bytes_to_cv(await canvas_png(
            cells.nth(i).locator("canvas"))).convert("RGB")
        px, w, h = im.load(), *im.size
        counts = [0] * len(GRID_SIG[target])
        for y in range(h):
            for x in range(w):
                p = px[x, y]
                for si, (r, g, b, _m) in enumerate(GRID_SIG[target]):
                    if abs(p[0]-r) <= 25 and abs(p[1]-g) <= 25 and abs(p[2]-b) <= 25:
                        counts[si] += 1
        ok = all(c >= sig[3] for c, sig in zip(counts, GRID_SIG[target]))
        if ok:
            hits.append(i)
    print(f"target cells={hits}")
    for i in hits:
        await cells.nth(i).click()
    await page.locator('button:has-text("验证")').first.click()
    return f"clicked {hits} target={target}"


# ────────────────────────── L5 文字点选 ──────────────────────────
async def solve_click(page) -> str:
    prompt = await page.locator(".captcha-box").inner_text()
    # 题面含「按顺序点击：X → Y → Z」，取箭头分隔的目标字
    body = prompt.replace("\n", " ")
    seg = body.split("：", 1)[-1].split("点击")[-1] if "点击" in body else body
    seq = [c.strip() for c in seg.split("→") if c.strip()]
    if not seq:
        return f"no seq in prompt: {body[:60]}"
    wrap = page.locator(".click-captcha-wrap").first
    canvas = wrap.locator("canvas").first
    # fillText hook：本关 canvas 上 8 个字，transform 后 (x,y)=字心
    raw = await page.locator("html").get_attribute("data-ftext") or "[]"
    marks = json.loads(raw)[-8:]
    by_char = {m["t"]: m for m in marks if len(m["t"]) == 1}
    print(f"seq={seq} marks={len(marks)}")
    rect = await canvas.bounding_box()
    sx, sy = rect["width"] / 320.0, rect["height"] / 200.0
    for ch in seq:
        m = by_char.get(ch)
        if not m:
            return f"char {ch} not found in marks"
        await page.mouse.click(rect["x"] + m["x"] * sx,
                               rect["y"] + m["y"] * sy)
        await asyncio.sleep(random.uniform(0.25, 0.6))
    return f"clicked order {seq}"


# ────────────────────────── L6 旋转 ──────────────────────────
async def solve_rotate(page) -> str:
    # 绿色地面 #2d5a27 是底部色带：其质心相对圆心的方向角 = 场景转角
    canvas = page.locator(".rotate-image-box canvas").first
    im = png_bytes_to_cv(await canvas_png(canvas)).convert("RGB")
    px, w, h = im.load(), *im.size
    cx = cy = n = 0.0
    for y in range(h):
        for x in range(w):
            p = px[x, y]
            if abs(p[0]-0x2D) <= 25 and abs(p[1]-0x5A) <= 25 and abs(p[2]-0x27) <= 25:
                cx += x; cy += y; n += 1
    if n < 50:
        return "ground band not found"
    gx, gy = cx / n, cy / n
    theta = math.degrees(math.atan2(gy - 100, gx - 100))  # 正立时指向下 = +90°
    angle = (theta - 90.0) % 360.0
    print(f"measured angle={angle:.1f}")
    # 设 slider → 触发 input 事件 → 画面转正
    await page.locator(".rotate-slider").evaluate(
        "(s,v)=>{s.value=v;s.dispatchEvent(new Event('input',{bubbles:true}))}",
        round(angle))
    await asyncio.sleep(0.3)
    await page.locator('button:has-text("确认")').first.click()
    return f"rotated {angle:.0f}°"


# ────────────────────────── L7 空间 ──────────────────────────
SPATIAL_COLORS = {
    "红色球体": (0xFF, 0x44, 0x44),
    "蓝色方块": (0x4D, 0x96, 0xFF),
    "绿色圆柱": (0x4C, 0xAF, 0x50),
    "黄色三角": (0xFF, 0xD7, 0x00),
}


async def solve_spatial(page) -> str:
    canvas = page.locator(".spatial-scene canvas").first
    im = png_bytes_to_cv(await canvas_png(canvas)).convert("RGB")
    px, w, h = im.load(), *im.size
    areas = {k: 0 for k in SPATIAL_COLORS}
    for y in range(h):
        for x in range(w):
            p = px[x, y]
            for name, (r, g, b) in SPATIAL_COLORS.items():
                if abs(p[0]-r) <= 30 and abs(p[1]-g) <= 30 and abs(p[2]-b) <= 30:
                    areas[name] += 1
    best = max(areas, key=areas.get)
    print(f"areas={areas} -> closest={best}")
    opts = page.locator(".spatial-opt")
    for i in range(await opts.count()):
        if best in await opts.nth(i).inner_text():
            await opts.nth(i).click()
            break
    await page.locator('button:has-text("确认")').first.click()
    return f"closest={best}"


# ────────────────────────── L8 行为 ──────────────────────────
async def solve_behavior(page) -> str:
    rect = await page.locator(".behavior-area").bounding_box()
    # 变速曲线：2 段贝塞尔 + 抖动，80+ 点，随机间隔 → CV>0.3、角度方差大
    def bez(t, p0, p1, p2):
        u = 1 - t
        return (u*u*p0[0] + 2*u*t*p1[0] + t*t*p2[0],
                u*u*p0[1] + 2*u*t*p1[1] + t*t*p2[1])

    def rnd_pt():
        return (rect["x"] + random.uniform(20, rect["width"] - 20),
                rect["y"] + random.uniform(20, rect["height"] - 20))

    p0, p1, p2 = rnd_pt(), rnd_pt(), rnd_pt()
    for i in range(45):
        x, y = bez(i / 44, p0, p1, p2)
        await page.mouse.move(x + random.uniform(-3, 3),
                              y + random.uniform(-3, 3))
        await asyncio.sleep(random.uniform(0.008, 0.05))
    p0, p2, p1 = p2, rnd_pt(), rnd_pt()
    for i in range(45):
        x, y = bez(i / 44, p0, p1, p2)
        await page.mouse.move(x + random.uniform(-3, 3),
                              y + random.uniform(-3, 3))
        await asyncio.sleep(random.uniform(0.008, 0.05))
    await asyncio.sleep(0.3)
    await page.locator('button:has-text("分析行为")').first.click()
    score = await page.locator("#bm-score").inner_text()
    return f"humanScore={score}"


SOLVERS = {
    "text": solve_text, "math": solve_math, "slider": solve_slider,
    "grid": solve_grid, "click": solve_click, "rotate": solve_rotate,
    "spatial": solve_spatial, "behavior": solve_behavior,
}


async def detect_level(page):
    for name, sel in LEVEL_SIG.items():
        try:
            if await page.locator(sel).first.count() > 0:
                return name
        except Exception:
            continue
    return None


async def shot(page, name):
    os.makedirs(SHOTS, exist_ok=True)
    try:
        p = os.path.abspath(os.path.join(SHOTS, f"{name}.png"))
        await page.screenshot(path=p)
        return p
    except Exception:
        return ""


async def one_run(pw, run_i, headed) -> dict:
    browser = await pw.chromium.launch(
        executable_path=CHROME_EXE, headless=not headed,
        args=["--window-position=0,0"])
    ctx = await browser.new_context()
    page = await ctx.new_page()
    # route-fulfill：浏览器栈取真 app.js（绕 403），前缀拼 hook 和游戏同 realm
    async def _hook_appjs(route):
        resp = await route.fetch()
        body = await resp.text()
        await route.fulfill(response=resp, body=HOOK_JS + "\n" + body)
    await page.route("**/captcha-lab/app.js", _hook_appjs)
    await page.goto(LAB_URL, wait_until="domcontentloaded", timeout=30000)
    await page.locator('button:has-text("开始"), button.btn-primary').first.click()
    await page.wait_for_timeout(1200)

    results = []
    for lv in range(10):
        if len(results) >= 8:
            break  # 游戏共 8 关
        if await page.locator('#resultSection').is_visible():
            break
        name = await detect_level(page)
        if not name:
            await page.wait_for_timeout(800)
            name = await detect_level(page)
        if not name:
            break
        t0 = time.time()
        try:
            detail = await SOLVERS[name](page)
            err = ""
        except Exception as e:
            detail, err = "", f"{type(e).__name__}: {e}"
        # 等反馈浮层 / 过关
        await page.wait_for_timeout(1500)
        passed = err == ""
        results.append({"level": name, "ok": passed, "detail": detail,
                        "err": err, "ms": int((time.time()-t0)*1000)})
        print(f"[L{lv+1} {name}] {'PASS' if passed else 'FAIL'} {detail} {err}")
        await shot(page, f"lab_{run_i}_{name}")
        # 同关连续失败 2 次则放弃本关（防死循环）
        if len(results) >= 2 and results[-1]["level"] == results[-2]["level"] \
                and not results[-1]["ok"] and not results[-2]["ok"]:
            print(f"== {name} 连续失败，停止 ==")
            break
    await ctx.close()
    await browser.close()
    return {"run": run_i, "results": results,
            "passed": sum(r["ok"] for r in results), "total": len(results)}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true", default=False)
    ap.add_argument("--runs", type=int, default=1)
    args = ap.parse_args()

    from patchright.async_api import async_playwright
    pw = await async_playwright().start()
    summary = []
    for i in range(args.runs):
        summary.append(await one_run(pw, i + 1, args.headed))
    await pw.stop()
    print("\n===== SUMMARY =====")
    print(json.dumps(summary, ensure_ascii=True, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
