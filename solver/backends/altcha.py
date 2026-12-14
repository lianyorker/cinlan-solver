"""ALTCHA 本地 PoW 解：纯哈希题，无需浏览器/VLM。

流程：GET challengeUrl → {algorithm,challenge,salt,signature,maxnumber}
  → 穷举 n∈[0,maxnumber] 使 hash(salt+n)==challenge
  → base64(JSON{algorithm,challenge,number,salt,signature,took}) 即 altcha 字段值

调用约定：meta.challenge_url 必须（AntiCaptcha AltchaTask.challengeUrl）；
或 meta.challenge 直接给内嵌 challenge dict 跳过抓取。
meta.proxy 可选（{server,username,password}）。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time

import httpx

from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register

_MAX_NUMBER = 2_000_000  # 官方默认 1e5，上限保护防恶意参数烧 CPU


def _proxy_url(proxy: dict | None) -> str | None:
    if not proxy or not proxy.get("server"):
        return None
    srv = proxy["server"]
    u, p = proxy.get("username") or "", proxy.get("password") or ""
    if u and "://" in srv:
        scheme, rest = srv.split("://", 1)
        return f"{scheme}://{u}:{p}@{rest}"
    return srv


async def _fetch_challenge(url: str, proxy: dict | None) -> dict:
    kwargs: dict = {"timeout": 15, "headers": {"User-Agent": "cinlan-solver"}}
    pu = _proxy_url(proxy)
    if pu:
        kwargs["proxy"] = pu
    async with httpx.AsyncClient(**kwargs) as cli:
        resp = await cli.get(url)
        resp.raise_for_status()
    data = resp.json()
    if not data.get("challenge"):
        raise SolveError(f"altcha challengeUrl 返回无 challenge 字段: {str(data)[:120]}")
    return data


def _pow(ch: dict) -> tuple[int, int]:
    """穷举 nonce。返回 (number, took_ms)。"""
    algo = (ch.get("algorithm") or "SHA-256").upper().replace("-", "")
    try:
        hashlib.new(algo.lower())
    except ValueError:
        algo = "SHA256"
    target = ch["challenge"].lower()
    salt = str(ch["salt"])
    maxnum = min(int(ch.get("maxnumber") or 100000), _MAX_NUMBER)
    t0 = time.time()
    for n in range(maxnum + 1):
        h = hashlib.new(algo.lower())
        h.update(f"{salt}{n}".encode())
        if h.hexdigest() == target:
            return n, int((time.time() - t0) * 1000)
    raise SolveError(f"altcha PoW 穷举到 {maxnum} 未命中")


def _payload(ch: dict, number: int, took: int) -> str:
    body = {
        "algorithm": (ch.get("algorithm") or "SHA-256"),
        "challenge": ch["challenge"],
        "number": number,
        "salt": ch["salt"],
        "signature": ch.get("signature", ""),
        "took": took,
    }
    return base64.b64encode(json.dumps(body, separators=(",", ":")).encode()).decode()


@register
class AltchaLocalBackend(Backend):
    name = "altcha_local"
    handles = ("altcha",)

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        meta = req.meta or {}
        ch = meta.get("challenge")
        if isinstance(ch, str):
            ch = json.loads(ch)
        if not ch:
            url = meta.get("challenge_url") or req.sitekey
            if not url:
                raise SolveError("altcha 需要 meta.challenge_url 或内嵌 meta.challenge")
            ch = await _fetch_challenge(url, meta.get("proxy"))
        number, took = await asyncio.get_event_loop().run_in_executor(None, _pow, ch)
        return SolveOutcome({"payload": _payload(ch, number, took)},
                            engine=self.name,
                            meta={"number": number, "took_ms": took})
