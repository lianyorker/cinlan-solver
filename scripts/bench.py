"""cinlan-solver 本地 backend 实测 benchmark。

用法：
  # 先起服务（环境变量见 README），再：
  python scripts/bench.py [--base http://127.0.0.1:8890] [--token xxx]
      [--only turnstile,geetest] [--poll-max 60]

对每个目标：detect 提 type+sitekey（或直接写死）→ /v1/solve 提交 →
/v1/result 轮询 → 输出 PASS/FAIL + engine + 耗时表格，结果落 tmp/bench_results.json。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

# (名称, type, page_url, sitekey, meta) — sitekey 已按 demo 页静态源硬编码
TARGETS = [
    ("turnstile", "turnstile", "https://nopecha.com/demo/turnstile",
     "0x4AAAAAAAA-1LUipBaoBpsG", {}),
    ("recaptcha_v2", "recaptcha_v2", "https://2captcha.com/demo/recaptcha-v2",
     "6LfD3PIbAAAAAJs_eEHvoOl75_83eXSqpPSRFJ_u", {}),
    ("recaptcha_v3", "recaptcha_v3", "https://2captcha.com/demo/recaptcha-v3",
     "6Lcyqq8oAAAAAJE7eVJ3aZp_hnJcI6LgGdYD8lge", {}),
    ("hcaptcha", "hcaptcha", "https://accounts.hcaptcha.com/demo",
     "a5f74b19-9e45-40e0-b45d-47ff91b7a6c2", {}),
    ("geetest", "geetest", "https://www.geetest.com/en/demo", "",
     {"captcha_id": "fcd636b4514bf7ac4143922550b3008b"}),
    ("cf_clearance", "cf_clearance", "https://nowsecure.nl/", "", {}),
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36")


async def detect(cli: httpx.AsyncClient, url: str, headers: dict) -> dict:
    r = await cli.post("/v1/detect", json={"url": url}, headers=headers)
    return r.json() if r.status_code == 200 else {}


async def solve_one(cli: httpx.AsyncClient, name: str, req: dict,
                    headers: dict, poll_max: int) -> dict:
    t0 = time.time()
    try:
        r = await cli.post("/v1/solve", json=req, headers=headers)
        d = r.json()
    except Exception as e:
        return {"name": name, "ok": False, "error": f"submit: {e}",
                "elapsed": round(time.time() - t0, 1)}
    tid = d.get("taskId")
    if not tid:
        return {"name": name, "ok": False, "error": f"submit: {d}",
                "elapsed": round(time.time() - t0, 1)}
    for _ in range(poll_max):
        await asyncio.sleep(3)
        try:
            d = (await cli.get("/v1/result", params={"id": tid},
                               headers=headers)).json()
        except Exception as e:
            continue
        if d.get("status") == "ready":
            sol = d.get("solution") or {}
            preview = str(list(sol.keys()) or sol)[:80]
            return {"name": name, "ok": True, "engine": d.get("engine", ""),
                    "solution_keys": preview,
                    "elapsed": round(time.time() - t0, 1)}
        if d.get("status") in ("failed", "error") or d.get("errorId"):
            return {"name": name, "ok": False, "engine": d.get("engine", ""),
                    "error": (d.get("errorDescription") or d.get("error") or str(d))[:200],
                    "elapsed": round(time.time() - t0, 1)}
    return {"name": name, "ok": False, "error": f"poll timeout {poll_max * 3}s",
            "elapsed": round(time.time() - t0, 1)}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8890")
    ap.add_argument("--token", default="bench123")
    ap.add_argument("--only", default="")
    ap.add_argument("--poll-max", type=int, default=60)
    ap.add_argument("--proxy", default="",
                    help="http://user:pass@host:port → meta.proxy")
    args = ap.parse_args()

    proxy = None
    if args.proxy:
        from urllib.parse import urlparse
        u = urlparse(args.proxy if "://" in args.proxy
                     else "http://" + args.proxy)
        proxy = {"server": f"{u.scheme}://{u.hostname}:{u.port or 80}"}
        if u.username:
            proxy["username"] = u.username
            proxy["password"] = u.password or ""

    only = {x.strip() for x in args.only.split(",") if x.strip()}
    targets = [t for t in TARGETS if not only or t[0] in only]
    headers = {"Authorization": f"Bearer {args.token}"}

    results = []
    async with httpx.AsyncClient(base_url=args.base, timeout=30) as cli:
        # 先 detect 把缺的 sitekey 补上
        for name, typ, url, sitekey, meta in targets:
            req = {"type": typ, "page_url": url, "sitekey": sitekey, "meta": dict(meta)}
            if proxy:
                req["meta"]["proxy"] = proxy
            if not sitekey and typ not in ("cf_clearance",):
                print(f"[{name}] detecting sitekey on {url} ...", flush=True)
                det = await detect(cli, url, headers)
                if det.get("sitekey"):
                    req["sitekey"] = det["sitekey"]
                if det.get("meta"):
                    req["meta"].update(det["meta"])
                print(f"[{name}] detect → sitekey={req['sitekey'][:20]}", flush=True)
            print(f"[{name}] solving via {req['type']} ...", flush=True)
            res = await solve_one(cli, name, req, headers, args.poll_max)
            res["type"] = req["type"]
            res["url"] = url
            results.append(res)
            mark = "PASS" if res["ok"] else "FAIL"
            print(f"[{name}] {mark} {res['elapsed']}s engine={res.get('engine','')} "
                  f"{res.get('error') or res.get('solution_keys','')}", flush=True)

    out = Path(__file__).parent / "bench_results.json"
    out.write_text(json.dumps({"ts": int(time.time()), "results": results},
                              ensure_ascii=False, indent=2))
    passed = sum(1 for r in results if r["ok"])
    print(f"\n== {passed}/{len(results)} PASS == 结果: {out}")
    for r in results:
        print(f"  {'PASS' if r['ok'] else 'FAIL'} {r['name']:<14} "
              f"{r['elapsed']:>6}s {r.get('engine','-'):<22} "
              f"{r.get('error') or r.get('solution_keys','')}")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    asyncio.run(main())
