"""类型自动分类：从 html/url/script 文本判定挑战类型并提取 sitekey。"""
from __future__ import annotations

import re
from urllib.parse import urlparse

import httpx


def detect_from_html(html: str, url: str = "") -> dict:
    """返回 {"type","sitekey","meta"}；type 未知返回 "unknown"。"""
    h = html or ""
    hl = h.lower()

    # Cloudflare Turnstile
    m = re.search(r'data-sitekey=["\'](0x[0-9a-zA-Z]+)["\']', h)
    if "cf-turnstile" in hl or "challenges.cloudflare.com" in hl:
        sitekey = m.group(1) if m else ""
        if not sitekey:
            km = re.search(r"challenges\.cloudflare\.com/turnstile/v0/[a-z0-9]+\?[^\"']*\bk=([0-9a-zA-Zx]+)", h)
            sitekey = km.group(1) if km else ""
        return {"type": "turnstile", "sitekey": sitekey, "meta": {}}

    # Google reCAPTCHA
    if "g-recaptcha" in hl or "google.com/recaptcha" in hl or "gstatic.com/recaptcha" in hl:
        sitekey = ""
        m = re.search(r'data-sitekey=["\']([0-9A-Za-z_-]{30,})["\']', h)
        if m:
            sitekey = m.group(1)
        else:
            m = re.search(r"recaptcha/(?:api2|enterprise)\.js[^\"']*\brender=([0-9A-Za-z_-]{30,})", h)
            if m:
                sitekey = m.group(1)
        v3 = bool(re.search(r"grecaptcha\.execute|recaptcha/enterprise", hl))
        return {"type": "recaptcha_v3" if v3 else "recaptcha_v2", "sitekey": sitekey, "meta": {}}

    # hCaptcha
    if "h-captcha" in hl or "hcaptcha.com" in hl:
        m = re.search(r'data-sitekey=["\']([0-9a-f-]{30,})["\']', h)
        return {"type": "hcaptcha", "sitekey": m.group(1) if m else "", "meta": {}}

    # DataDome
    if "datadome" in hl or "captcha-delivery.com" in hl:
        return {"type": "datadome", "sitekey": "", "meta": {}}

    # AWS WAF
    if "awswaf.com" in hl or "token.awswaf" in hl or "aws-waf-token" in hl:
        return {"type": "aws_waf", "sitekey": "", "meta": {}}

    # GeeTest（v4 尝试抓 captcha_id）
    if "geetest" in hl or "gt4/geetest" in hl:
        m = re.search(r'captcha_id["\'\s:=]+([0-9a-f]{32})', hl) or \
            re.search(r'gt4/geetest\.js\?[^"\']*captcha_id=([0-9a-f]{32})', hl)
        return {"type": "geetest", "sitekey": m.group(1) if m else "", "meta": {}}

    # 腾讯防水墙 / 阿里无痕 / 网易易盾 / 顶象
    if "turing.captcha" in hl or "captcha.gtimg.com" in hl or "tcdnpinyin" in hl:
        return {"type": "tendi", "sitekey": "", "meta": {}}
    if "aliyun.com" in hl and ("nc.js" in hl or "noCaptcha" in hl):
        return {"type": "imperva", "sitekey": "", "meta": {}}
    if "dun.163.com" in hl or "load.min.js" in hl and "yidun" in hl:
        return {"type": "yidun", "sitekey": "", "meta": {}}
    if "fengkongcloud" in hl or "constid" in hl and "smid" in hl:
        return {"type": "imperva", "sitekey": "", "meta": {}}

    # FunCaptcha / MTCaptcha / 其他
    if "funcaptcha" in hl or "arkoselabs" in hl:
        return {"type": "funcaptcha", "sitekey": "", "meta": {}}
    if "mtcaptcha" in hl:
        return {"type": "mtcaptcha", "sitekey": "", "meta": {}}
    if "altcha" in hl:
        return {"type": "altcha", "sitekey": "", "meta": {}}
    if "slide" in hl and "captcha" in hl:
        return {"type": "slide", "sitekey": "", "meta": {}}
    return {"type": "unknown", "sitekey": "", "meta": {}}


async def detect_from_url(url: str) -> dict:
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as cli:
        resp = await cli.get(url)
        resp.raise_for_status()
        html = resp.text
    out = detect_from_html(html, url)
    out["page_url"] = str(resp.url)
    return out


def is_public_http_url(url: str) -> bool:
    try:
        p = urlparse(url)
    except Exception:
        return False
    if p.scheme not in ("http", "https"):
        return False
    host = (p.hostname or "").lower()
    if host in ("localhost", "127.0.0.1", "::1") or host.startswith("10.") or \
       host.startswith("192.168.") or host.startswith("172.16.") or host.endswith(".local"):
        return False
    return True
