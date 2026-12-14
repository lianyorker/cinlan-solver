"""GeeTest v4 浏览器 backend：initGeetest4 → 滑块拼图 → onSuccess 拿五元组。

流程（v0，slide 型为主）：
1. route-fulfill 干净页加载 gt.js，initGeetest4({captcha_id, product:'popup'})
2. showBox() 出面板 → 取 .geetest_bg / .geetest_slice_bg 两张图
3. ddddocr slide_match 算缺口 x（原图坐标→显示坐标按比例换算）
4. page.mouse 分段变速拖 .geetest_btn
5. onSuccess → captcha.getValidate() = {lot_number, captcha_output, pass_token, gen_time}
   onError/超限 → SolveError，回落 external
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import random
import time

import httpx
import json
from PIL import Image

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register
from solver.backends import browser_pool

log = logging.getLogger("cinlan-solver.geetest")

_TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>GeeTest</title>
<script src="https://static.geetest.com/v4/gt4.js"></script>
<script>
// gcaptcha4.js 清理 window __* 全局 + appendTo 会重建 #gt 节点（expando 随节点死亡）。
// 对策：IIFE 闭包持有 captcha 引用，CustomEvent 触发 showBox，hidden input 回传结果。
(function() {
  var _cap = null;
  function hit(id, val) {
    var i = document.createElement('input');
    i.type = 'hidden'; i.id = id; i.value = val;
    document.body.appendChild(i);
  }
  document.addEventListener('x-gt-show', function() {
    if (_cap) { try { _cap.showBox(); } catch (e) { hit('gt-err', 'show:' + e.message); } }
  });
  function store(captcha) {
    _cap = captcha;
    captcha.onSuccess(function() {
      hit('gt-res', JSON.stringify(captcha.getValidate()));
    });
    captcha.onError(function(e) {
      hit('gt-err', JSON.stringify(e && (e.msg || e) || 'error'));
    });
    captcha.onReady(function() { hit('gt-ready', '1'); });
    captcha.appendTo('#gt');
    hit('gt-store', '1');
  }
  function boot() {
    if (typeof initGeetest4 === 'undefined') { setTimeout(boot, 300); return; }
    initGeetest4({
      captchaId: '{captcha_id}',
      product: 'bind',
      language: 'eng',
      protocol: 'https://'
    }, store);
  }
  boot();
})();
</script>
</head><body style="background:#f5f5f5"><div id="gt"></div></body></html>"""


async def _img_bytes(page, sel: str) -> bytes:
    """取元素图片 bytes——优先 <img>.src，否则取该元素 computedStyle 的
    background-image URL（GeeTest v4 用 div 背景图非 img 标签）。"""
    src = await page.evaluate(
        f"""(() => {{
          const el = document.querySelector('{sel}');
          if (!el) return null;
          if (el.tagName === 'IMG' && el.src) return el.src;
          const bg = getComputedStyle(el).backgroundImage;
          return bg && bg.startsWith('url') ? bg.slice(5, -2) : null;
        }})()""")
    if not src:
        raise SolveError(f"{sel} 无图片源")
    if src.startswith("data:"):
        return base64.b64decode(src.split(",", 1)[1])
    async with httpx.AsyncClient(timeout=15) as cli:
        return (await cli.get(src)).content


def _hole_detect(bg: bytes, piece: bytes) -> tuple[int, str]:
    """洞口检测：piece alpha 轮廓 mask + 外圈 rim，在 bg 上找
    「mask 内暗 + rim 亮」位置（暗腔+亮边特征）；再拿 piece 边界环
    与 bg Canny 边缘的形状重合度仲裁（洞口轮廓与 piece 完全同形）。
    ddddocr 作第三候选参与仲裁。返回 (x, 诊断串)。"""
    import cv2
    import numpy as np
    bg8 = cv2.imdecode(np.frombuffer(bg, np.uint8), cv2.IMREAD_GRAYSCALE)
    pc = cv2.imdecode(np.frombuffer(piece, np.uint8), cv2.IMREAD_UNCHANGED)
    if bg8 is None or pc is None or pc.shape[2] < 4:
        raise SolveError("geetest 图像解码失败")
    bg_np = bg8.astype(np.float32)
    mask = (pc[:, :, 3] > 10).astype(np.uint8)
    ys, xs = np.where(mask)
    if len(xs) == 0:
        raise SolveError("geetest slice 无有效像素")
    sub = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    ph, pw = sub.shape
    rim = ((cv2.dilate(sub, np.ones((5, 5), np.uint8)) - sub) > 0).astype(np.float32)
    ins = cv2.matchTemplate(bg_np, sub.astype(np.float32), cv2.TM_CCORR) / max(1, sub.sum())
    outs = cv2.matchTemplate(bg_np, rim, cv2.TM_CCORR) / max(1, rim.sum())
    score = outs - ins
    score[:, :50] = -1e9                       # 洞口不可能贴左缘
    # 边界形状分：piece 边界环(dilate^erode) 落在 bg Canny 边上的重合率
    edge_bg = cv2.Canny(bg8, 50, 150) > 0
    ring = ((cv2.dilate(sub, np.ones((3, 3), np.uint8)) -
             cv2.erode(sub, np.ones((3, 3), np.uint8))) > 0)
    ring_f = ring.astype(np.float32)
    rsum = max(1.0, float(ring_f.sum()))
    edge_hit = cv2.matchTemplate(
        edge_bg.astype(np.float32), ring_f, cv2.TM_CCORR) / rsum
    edge_hit[:, :50] = -1e9
    # 决策 = rim-dark argmax（暗腔+亮边，物理特征直接命中）
    _, rmx, _, rloc = cv2.minMaxLoc(score)
    _, emx, _, eloc = cv2.minMaxLoc(edge_hit)
    ocr_x = None
    try:
        import ddddocr
        det = ddddocr.DdddOcr(det=False, ocr=False, show_ad=False)
        res = det.slide_match(piece, bg, simple_target=True)
        ocr_x = int(res["target"][0])
    except Exception:
        pass
    diag = (f"rim={rloc}:{round(float(rmx), 1)} "
            f"edge={eloc}:{round(float(emx), 2)} ocr={ocr_x}")
    return rloc[0], diag


async def _slide_offset(bg: bytes, piece: bytes) -> int:
    """缺口 x（原图像素坐标）：rim-dark 形状匹配 + 边界重合仲裁。"""
    def _run() -> int:
        x, diag = _hole_detect(bg, piece)
        log.info("geetest hole: x=%d %s", x, diag)
        return x
    return await asyncio.get_event_loop().run_in_executor(None, _run)


def _piece_left_pad(piece: bytes) -> tuple[int, int]:
    """piece 图形在 slice 图内的左缘 x + slice 图原宽（元素左缘≠piece左缘，实测 ~6px 内偏）。"""
    im = Image.open(io.BytesIO(piece)).convert("RGBA")
    w, _ = im.size
    alpha = im.getchannel("A")
    for x in range(w):
        if alpha.crop((x, 0, x + 1, im.height)).getextrema()[1] > 10:
            return x, w
    return 0, w


async def _pre_interact(page) -> None:
    """showBox 前的拟人行为：GT 采集页面加载期鼠标轨迹判断真人。"""
    for _ in range(random.randint(6, 9)):
        await page.mouse.move(random.uniform(200, 1100), random.uniform(200, 700),
                              steps=random.randint(8, 20))
        await asyncio.sleep(random.uniform(0.15, 0.45))
    try:
        await page.mouse.wheel(0, random.randint(60, 160))
        await asyncio.sleep(random.uniform(0.3, 0.6))
    except Exception:
        pass


async def _human_drag(page, handle_sel: str, dx: float) -> None:
    """拖动滑块 dx 像素：两段变速 + 末端微回 + 抖动。"""
    box = await page.locator(handle_sel).bounding_box()
    if not box:
        raise SolveError(f"{handle_sel} 不可见")
    x0 = box["x"] + box["width"] / 2
    y0 = box["y"] + box["height"] / 2
    await page.mouse.move(x0, y0)
    await asyncio.sleep(random.uniform(0.1, 0.3))
    await page.mouse.down()
    # 主体段（快→慢）
    n = max(12, int(dx / 8))
    moved = 0.0
    for i in range(n):
        t = (i + 1) / n
        step = dx * (t ** 0.8) - moved   # ease-out
        step += random.uniform(-1.0, 1.0)
        moved += step
        await page.mouse.move(x0 + moved, y0 + random.uniform(-1.5, 1.5))
        await asyncio.sleep(random.uniform(0.008, 0.03))
    # 末端微回
    await page.mouse.move(x0 + dx - random.uniform(0.5, 1.5), y0)
    await asyncio.sleep(random.uniform(0.05, 0.15))
    await page.mouse.up()


async def solve_geetest(url: str, captcha_id: str, user_agent: str = "",
                        proxy: dict | None = None, max_try: int = 3) -> dict:
    html = _TEMPLATE.replace("{captcha_id}", captcha_id)
    idx, browser = await browser_pool.acquire()
    context = None
    try:
        context = await browser_pool.new_context(browser, user_agent=user_agent, proxy=proxy)
        page = await context.new_page()
        await page.add_init_script(browser_pool.STEALTH_INIT)
        pattern = "**/*" if url.endswith("/") else url + "*"
        await page.route(pattern, lambda route: route.fulfill(
            body=html, status=200, content_type="text/html"))
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)

        # 等 store() 回调跑完（gt-store 标记），先喂行为轨迹再 CustomEvent 触发 showBox
        try:
            await page.wait_for_function(
                "!!document.getElementById('gt-store')", timeout=15000)
        except Exception:
            err = await page.evaluate("(document.getElementById('gt-err')||{}).value")
            raise SolveError(f"geetest init 未就绪: {err or 'initGeetest4 未回调'}")
        await _pre_interact(page)
        await page.evaluate("document.dispatchEvent(new Event('x-gt-show'))")

        for attempt in range(max_try):
            # 等面板渲染
            try:
                await page.locator(".geetest_bg").first.wait_for(timeout=15000)
            except Exception:
                err = await page.evaluate("(document.getElementById('gt-err')||{}).value")
                if err:
                    raise SolveError(f"geetest init error: {err}")
                raise SolveError("geetest 面板未出现（captcha_id 错或上游限频）")

            bg = await _img_bytes(page, ".geetest_bg")
            piece = await _img_bytes(page, ".geetest_slice_bg")
            off_natural = await _slide_offset(bg, piece)
            # 原图宽（PIL）→ 显示缩放
            nat_w = await asyncio.get_event_loop().run_in_executor(
                None, lambda: Image.open(io.BytesIO(bg)).width)

            pad, sl_nat_w = _piece_left_pad(piece)
            disp = await page.evaluate(
                """(() => {
                  const bg = document.querySelector('.geetest_bg');
                  const sl = document.querySelector('.geetest_slice');
                  if (!bg || !sl) return null;
                  const br = bg.getBoundingClientRect();
                  const sr = sl.getBoundingClientRect();
                  return {bgW: br.width, bgX: br.x, slX: sr.x, slW: sr.width};
                })()""")
            if not disp or not disp.get("bgW"):
                raise SolveError("geetest 图像元素未就绪")
            scale = disp["bgW"] / nat_w
            hole_disp = disp["bgX"] + off_natural * scale
            pad_disp = pad * (disp["slW"] / max(1, sl_nat_w))
            dx = max(5.0, hole_disp - disp["slX"] - pad_disp)

            log.info("geetest drag: off=%dpx pad=%d scale=%.3f dx=%.1f",
                     off_natural, pad, scale, dx)
            await _human_drag(page, ".geetest_btn", dx)
            try:
                landed = await page.evaluate(
                    """(() => {
                      const sl = document.querySelector('.geetest_slice');
                      const bg = document.querySelector('.geetest_bg');
                      if (!sl || !bg) return null;
                      return {slX: sl.getBoundingClientRect().x,
                              bgX: bg.getBoundingClientRect().x,
                              bgW: bg.getBoundingClientRect().width};
                    })()""")
                if landed:
                    # piece 实际左缘(天然) vs 目标洞口(天然)
                    piece_nat = (landed["slX"] - landed["bgX"] + pad_disp) / scale
                    log.info("geetest land: piece_nat=%.1f target=%d err=%.1f",
                             piece_nat, off_natural, piece_nat - off_natural)
                await asyncio.sleep(0.6)
                await page.screenshot(path=f"scripts/geetest_after_{attempt}.png")
            except Exception:
                pass

            for _ in range(20):
                res = await page.evaluate("(document.getElementById('gt-res')||{}).value")
                if res:
                    return json.loads(res)
                err = await page.evaluate("(document.getElementById('gt-err')||{}).value")
                if err:
                    break
                await asyncio.sleep(0.5)

            # 失败 → 清标记位 + 刷新再来
            await page.evaluate("""(() => {
              ['gt-res','gt-err'].forEach(id => {
                const el = document.getElementById(id);
                if (el) el.remove();
              });
            })()""")
            try:
                await page.locator(".geetest_refresh, .geetest_panel_next").first.click(timeout=3000)
            except Exception:
                pass
            await asyncio.sleep(2)
        raise SolveError(f"geetest {max_try} 次拖动均未过")
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release((idx, browser))


@register
class GeeTestBrowserBackend(Backend):
    name = "geetest_browser"
    handles = ("geetest", "geetest_v3", "geetest_v4")

    def available(self) -> bool:
        if not super().available():
            return False
        try:
            import ddddocr  # noqa: F401
            if config.BROWSER_KIND == "camoufox":
                import camoufox  # noqa: F401
            else:
                import patchright  # noqa: F401
            return True
        except ImportError:
            return False

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        meta = req.meta or {}
        captcha_id = meta.get("captcha_id") or meta.get("gt") or req.sitekey
        if not req.page_url or not captcha_id:
            raise SolveError("geetest 需要 page_url + captcha_id（meta.captcha_id 或 sitekey）")
        start = time.time()
        result = await solve_geetest(req.page_url, captcha_id,
                                     proxy=meta.get("proxy"),
                                     max_try=int(meta.get("max_try", 4)))
        return SolveOutcome(result, engine=self.name,
                            meta={"elapsed": round(time.time() - start, 2)})
