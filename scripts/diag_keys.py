"""抠 demo 页实时 sitekey + recaptcha api.js 源。"""
import re
import urllib.request

for url in ("https://2captcha.com/demo/recaptcha-v2",
            "https://2captcha.com/demo/recaptcha-v3"):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
    keys = sorted(set(re.findall(r"6L[\w-]{20,}", html)))
    srcs = re.findall(r'src=["\'](https://[^"\']*recaptcha[^"\']*)', html)
    print(f"== {url}")
    for k in keys:
        print("  key:", k)
    for s in srcs[:5]:
        print("  src:", s)
