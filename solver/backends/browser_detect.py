"""浏览器渲染 detect：SPA 页面裸 HTML 无挑战标记时，开浏览器渲染后提取。

extract_js 返回 {type, sitekey, pageUrl}——覆盖 turnstile / recaptcha v2+v3 /
hcaptcha 常见 DOM 特征。
"""
from __future__ import annotations

import logging

from solver.backends import browser_pool

log = logging.getLogger("cinlan-solver.detect")

_EXTRACT_JS = """
() => {
  const q = (s) => document.querySelector(s);
  // --- Cloudflare Turnstile ---
  let el = q('.cf-turnstile[data-sitekey]') || q('[data-sitekey]')
        || q('iframe[src*="challenges.cloudflare.com"]')
        || q('input[name="cf-turnstile-response"]');
  if (el) {
    let root = el.closest?.('[data-sitekey]') || el;
    let sk = root.getAttribute?.('data-sitekey') || '';
    if (!sk && el.tagName === 'IFRAME') {
      try { const u = new URL(el.src, location.href);
        sk = u.searchParams.get('k') || u.searchParams.get('sitekey') || ''; } catch(_) {}
    }
    if (sk) return {type:'turnstile', sitekey:sk, pageUrl:location.href,
                    action: root.getAttribute?.('data-action')||'',
                    cdata: root.getAttribute?.('data-cdata')||''};
  }
  // --- Google reCAPTCHA ---
  const g = q('.g-recaptcha[data-sitekey]') || q('[data-sitekey].g-recaptcha')
         || q('iframe[src*="recaptcha/api2/anchor"]')
         || q('iframe[src*="recaptcha/enterprise/anchor"]');
  if (g) {
    let sk = g.getAttribute?.('data-sitekey') || '';
    if (!sk && g.tagName === 'IFRAME') {
      try { const u = new URL(g.src, location.href);
        sk = u.searchParams.get('k') || ''; } catch(_) {}
    }
    const v3 = !!document.querySelector('script[src*="enterprise"]')
             || !!window.grecaptcha?.execute;
    return {type: v3?'recaptcha_v3':'recaptcha_v2', sitekey:sk, pageUrl:location.href};
  }
  if (document.querySelector('script[src*="recaptcha/api.js"]')) {
    const m = document.documentElement.innerHTML.match(/render=([0-9A-Za-z_-]{20,})/);
    return {type:'recaptcha_v2', sitekey: m?m[1]:'', pageUrl:location.href};
  }
  // --- hCaptcha ---
  const hc = q('.h-captcha[data-sitekey]') || q('iframe[src*="hcaptcha.com"]');
  if (hc) {
    let sk = hc.getAttribute?.('data-sitekey') || '';
    if (!sk && hc.tagName === 'IFRAME') {
      try { const u = new URL(hc.src, location.href);
        sk = u.searchParams.get('sitekey') || ''; } catch(_) {}
    }
    return {type:'hcaptcha', sitekey:sk, pageUrl:location.href};
  }
  return null;
}
"""


async def render_detect(url: str, wait_ms: int = 6000) -> dict:
    """开浏览器渲染 url，提取挑战类型 + sitekey。"""
    item = await browser_pool.acquire()
    context = None
    try:
        _, browser = item
        context = await browser_pool.new_context(browser)
        page = await context.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(wait_ms)
        result = await page.evaluate(_EXTRACT_JS)
        if result:
            return result
        return {"type": "unknown", "sitekey": "", "pageUrl": url}
    finally:
        if context:
            try:
                await context.close()
            except Exception:
                pass
        await browser_pool.release(item)
