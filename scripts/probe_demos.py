"""探 demo 页静态 sitekey 可提取性。"""
import re
import httpx

URLS = [
    "https://demo.turnstile.workers.dev/",
    "https://nopecha.com/demo/turnstile",
    "https://recaptcha-v3-demo.appspot.com/",
    "https://2captcha.com/demo/recaptcha-v3",
    "https://2captcha.com/demo/recaptcha-v2",
    "https://www.geetest.com/en/demo",
    "https://accounts.hcaptcha.com/demo",
    "https://nowsecure.nl/",
]

PATS = [
    r'data-sitekey=["\']([0-9A-Za-z_-]{10,})["\']',
    r"render=([0-9A-Za-z_-]{30,})",
    r'captcha_id["\'\s:=]+([0-9a-f]{32})',
    r'sitekey["\'\s:=]+([0-9A-Za-z_-]{10,})',
    r'gt4/geetest\.js[^"\']*captcha_id=([0-9a-f]{32})',
]

for u in URLS:
    try:
        t = httpx.get(u, timeout=20, follow_redirects=True).text
    except Exception as e:
        print(f"{u}\n  ERR {e}")
        continue
    hits = []
    for p in PATS:
        hits += re.findall(p, t)[:2]
    print(f"{u}\n  len={len(t)} hits={list(dict.fromkeys(hits))[:3]}")

# ---- 深挖：nopecha 页面是 SPA shell，sitekey 在 JS bundle 里 ----
print("\n== nopecha JS bundle ==")
try:
    shell = httpx.get("https://nopecha.com/demo/turnstile", timeout=20).text
    srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', shell)
    print("srcs:", srcs[:5])
    for s in srcs[:5]:
        u = s if s.startswith("http") else f"https://nopecha.com{s}"
        js = httpx.get(u, timeout=20).text
        m = re.findall(r'0x[0-9a-zA-Z]{20,}', js)
        if m:
            print(f"  {u} -> {m[:3]}")
except Exception as e:
    print("  ERR", e)

# ---- 2captcha v3 demo：找 6L 开头的 sitekey ----
print("\n== 2captcha v3 demo 6L keys ==")
try:
    t = httpx.get("https://2captcha.com/demo/recaptcha-v3", timeout=20).text
    ks = re.findall(r'6L[0-9A-Za-z_-]{30,}', t)
    print("  keys:", list(dict.fromkeys(ks))[:5])
except Exception as e:
    print("  ERR", e)

# ---- geetest demo 页的 captcha_id（可能在 JSON/JS 里）----
print("\n== geetest.com/en/demo captcha_id ==")
try:
    t = httpx.get("https://www.geetest.com/en/demo", timeout=20).text
    ks = re.findall(r'captcha[_-]?[iI]d["\'\s:=]+["\']?([0-9a-f]{32})', t)
    ks += re.findall(r'[0-9a-f]{32}', t)[:5]
    print("  hits:", list(dict.fromkeys(ks))[:6])
except Exception as e:
    print("  ERR", e)

# ---- 真 demo 页的 script src（找真实 gt.js 地址）----
print("\n== adaptive-captcha-demo script srcs ==")
try:
    t = httpx.get("https://www.geetest.com/en/adaptive-captcha-demo",
                  timeout=20, follow_redirects=True).text
    for s in re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', t):
        print(" ", s)
except Exception as e:
    print("  ERR", e)

# ---- gt.js 候选地址可达性 ----
print("\n== gt.js 候选 ==")
for h in ("https://static.geetest.com/v4/gt.js",
          "https://bstatic.geetest.com/v4/gt.js",
          "https://gstatic.geetest.com/v4/gt.js",
          "https://gt4.geetest.com/gt.js",
          "https://gcaptcha4.geetest.com/bootstrap.js",
          "https://gcaptcha4.geetest.com/v4/gt.js"):
    try:
        r = httpx.get(h, timeout=15)
        print(f"  {h} -> {r.status_code} len={len(r.text)}")
    except Exception as e:
        print(f"  {h} -> ERR {type(e).__name__}")
