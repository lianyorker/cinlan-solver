"""外部打码平台 fallback：YesCaptcha / CapMonster / ez-captcha / 2Captcha。

前三家同一协议形状（AntiCaptcha createTask/getTaskResult）——统一 _AntiShape 客户端；
2Captcha 是 GET in.php/res.php 老协议，单独保留。

内部 type → 各家 task.type 映射见 _TASK_TYPES；厂商专属参数走 req.meta 透传：
  recaptcha_v3 : meta={"pageAction": str, "min_score": float}
  funcaptcha   : meta={"subdomain": str, "data": str}
  geetest      : meta={"gt"/"captcha_id": str, "challenge": str, "version": "3"|"4"}
  datadome     : meta={"captcha_url": str, "user_agent": str, "htmlPageBase64": str}
  tendi        : meta={"app_id": str}
  aws_waf      : meta={"context": str, "iv": str, "challenge_script": str, "captcha_script": str}
  proxy        : meta={"proxy": {"server": "http://host:port", "username":..,"password":..}}
               → 任务名 Proxyless 后缀自动去掉，并注入 proxyType/Address/Port/Login/Password
"""
from __future__ import annotations

import asyncio

import httpx

from solver import config
from solver.backends.base import Backend, SolveError, SolveOutcome, SolveRequest, register


# 内部 type → AntiCaptcha-shape task.type（不带 proxy 时用 Proxyless 变体）
# 三个平台协议同构、任务名基本一致；有差异的在 _PROVIDER_TYPE_OVERRIDES 单独指。
_TASK_TYPES = {
    "turnstile":    "TurnstileTaskProxyless",
    "recaptcha_v2": "RecaptchaV2TaskProxyless",
    "recaptcha_enterprise": "RecaptchaV2EnterpriseTaskProxyless",
    "recaptcha_v3": "RecaptchaV3TaskProxyless",
    "recaptcha_enterprise_v3": "RecaptchaV3EnterpriseTaskProxyless",
    "hcaptcha":     "HCaptchaTaskProxyless",
    "funcaptcha":   "FunCaptchaTaskProxyless",
    "geetest":      "GeeTestTaskProxyless",
    "geetest_v3":   "GeeTestTaskProxyless",
    "geetest_v4":   "GeeTestTaskProxyless",
    "datadome":     "DataDomeTask",
    "aws_waf":      "AntiAwsWafTaskProxyless",
    "tendi":        "TenDiTaskProxyless",
    "yidun":        "YidunTaskProxyless",
    "binance":      "BinanceTaskProxyless",
    "imperva":      "ImpervaTaskProxyless",
    "prosopo":      "ProsopoTaskProxyless",
    "mtcaptcha":    "MTCaptchaTaskProxyless",
    "altcha":       "AltchaTaskProxyless",
    "basilisk":     "BasiliskTaskProxyless",
    "akamai":       "AntiAkamaiTaskProxyless",
    "kasada":       "AntiKasadaTaskProxyless",
    "lemin":        "LeminTaskProxyless",
    "image_text":   "ImageToTextTask",
    # ---- 长尾（各平台均有，任务名按 AntiCaptcha 惯例；对不上号的平台会自然失败跳下家）----
    "capy":         "CapyTaskProxyless",
    "cutcaptcha":   "CutCaptchaTaskProxyless",
    "cybersiara":   "CyberSiARATaskProxyless",
    "atbcaptcha":   "AtbCaptchaTaskProxyless",
    "procaptcha":   "ProcaptchaTaskProxyless",
    "captchafox":   "CaptchaFoxTaskProxyless",
    "vk":           "VKTaskProxyless",
    "temu":         "TemuTaskProxyless",
    "hunt":         "HuntTaskProxyless",
    "tspd":         "TSPDTaskProxyless",
    "alibaba":      "AlibabaTaskProxyless",
    "yandex":       "YandexSmartTaskProxyless",
    "friendly":     "FriendlyTaskProxyless",
    # ---- 简单类（图/文/动作）----
    "text":         "TextCaptchaTask",
    "coordinates":  "CoordinatesTask",
    "rotate":       "RotateTask",
    "boundingbox":  "BoundingBoxTask",
    "drawaround":   "DrawAroundTask",
    "dragdrop":     "DragAndDropTask",
    "audio":        "AudioTask",
}

# 平台名 → {api, key, 类型覆盖, 任务名修正}
# fix：把基础表里的 Proxyless 后缀改成该家的拼写（CapSolver 用 ProxyLess）
_PROVIDERS = {
    "capsolver": {
        "api": "https://api.capsolver.com",
        "key": lambda: config.CAPSOLVER_KEY,
        "fix": lambda t: t.replace("Proxyless", "ProxyLess"),
        "types": {
            # CapSolver 独家任务名（后缀修正覆盖不到）
            "cf_clearance": "AntiCloudflareTask",
            "akamai":       "AntiAkamaiWebTask",
            "kasada":       "AntiKasadaTask",
            "imperva":      "AntiImpervaTask",
            "datadome":     "DataDomeSliderTask",
            "aws_waf":      "AntiAwsWafTask",
        },
    },
    "capmonster": {
        "api": "https://api.capmonster.cloud",
        "key": lambda: config.CAPMONSTER_KEY,
        "types": {"geetest": "GeeTestTaskProxyless"},  # v4 默认走 captcha_id
    },
    "ezcaptcha": {
        "api": "https://api.ez-captcha.com",
        "key": lambda: config.EZCAPTCHA_KEY,
        "types": {
            "datadome": "DataDomeSliderTask",
            "geetest": "GeeTestTaskProxyless",
        },
    },
    "yescaptcha": {
        "api": "https://api.yescaptcha.com",
        "key": lambda: config.YESCAPTCHA_KEY,
        "types": {
            "geetest": "GeeTestV4TaskProxyless",
            "geetest_v4": "GeeTestV4TaskProxyless",
            "datadome": "DataDomeSliderTask",
        },
    },
}


def _task_params(req: SolveRequest) -> dict:
    """按内部 type 构造 AntiCaptcha task 对象（type 字段在外面填）。"""
    meta = req.meta or {}
    t = req.type
    p: dict = {"websiteURL": req.page_url}
    if t not in ("image_text", "text", "coordinates", "rotate", "boundingbox",
                 "drawaround", "dragdrop", "audio", "datadome", "geetest",
                 "geetest_v4", "aws_waf", "capy"):
        p["websiteKey"] = req.sitekey
    if t == "funcaptcha":
        p["websitePublicKey"] = req.sitekey
        if meta.get("subdomain"):
            p["funcaptchaApiJSSubdomain"] = meta["subdomain"]
        if meta.get("data"):
            p["data"] = meta["data"]  # {"blob": ...} 或直接 blob 串，各家略有差异
    elif t == "recaptcha_v3":
        p["pageAction"] = req.action or meta.get("pageAction") or "submit"
        if meta.get("min_score") is not None:
            p["minScore"] = float(meta["min_score"])
    elif t in ("geetest", "geetest_v4"):
        # v4：captcha_id 即 sitekey；v3：gt + challenge
        p["gt"] = meta.get("gt") or req.sitekey
        p["captcha_id"] = meta.get("captcha_id") or req.sitekey
        if meta.get("challenge"):
            p["challenge"] = meta["challenge"]
        p["version"] = meta.get("version") or ("4" if t == "geetest_v4" else "3")
    elif t == "image_text":
        p = {"body": (req.images or [""])[0], "Case": bool(meta.get("case", True))}
    elif t == "text":
        p = {"question": meta.get("question") or req.prompt}
    elif t in ("coordinates", "rotate", "boundingbox", "drawaround", "dragdrop"):
        p = {"body": (req.images or [""])[0]}
        if req.prompt or meta.get("instructions"):
            p["instructions"] = req.prompt or meta["instructions"]
    elif t == "audio":
        p = {"body": (req.images or [""])[0]}  # body 字段承载音频 b64
    elif t == "capy":
        p["captchakey"] = req.sitekey
        if meta.get("api_server"):
            p["api_server"] = meta["api_server"]
    elif t == "lemin":
        p["captchaId"] = req.sitekey
        if meta.get("div_id"):
            p["div_id"] = meta["div_id"]
    elif t == "vk":
        if meta.get("redirect_uri"):
            p["redirectUri"] = meta["redirect_uri"]
    elif t == "datadome":
        p["captchaUrl"] = meta.get("captcha_url", "")
        p["userAgent"] = meta.get("user_agent", "")
        if meta.get("htmlPageBase64"):
            p["htmlPageBase64"] = meta["htmlPageBase64"]
        if meta.get("datadome_cookie"):
            p["datadomeCookie"] = meta["datadome_cookie"]
    elif t == "tendi":
        p["appId"] = meta.get("app_id") or req.sitekey
    elif t == "aws_waf":
        p["context"] = meta.get("context", "")
        p["iv"] = meta.get("iv", "")
        if meta.get("challenge_script"):
            p["challengeScript"] = meta["challenge_script"]
        if meta.get("captcha_script"):
            p["captchaScript"] = meta["captcha_script"]
    return p


def _inject_proxy(task_type: str, task: dict, proxy: dict | None) -> tuple:
    """有 meta.proxy 时：任务名去 Proxyless/ProxyLess 后缀 + 注入 proxy* 字段。"""
    if not proxy or not proxy.get("server"):
        return task_type, task
    for suf in ("Proxyless", "ProxyLess"):
        if task_type.endswith(suf):
            task_type = task_type[:-len(suf)]
            break
    server = str(proxy["server"])
    scheme = "http"
    for s in ("socks5h", "socks5", "socks4", "http", "https"):
        if server.startswith(s + "://"):
            scheme = "socks5" if "socks5" in s else s
            break
    host_port = server.split("://", 1)[-1]
    host, _, port = host_port.partition(":")
    task["proxyType"] = "socks5" if scheme.startswith("socks") else "http"
    task["proxyAddress"] = host
    if port:
        task["proxyPort"] = int(port)
    if proxy.get("username"):
        task["proxyLogin"] = proxy["username"]
        task["proxyPassword"] = proxy.get("password", "")
    return task_type, task


def _extract_solution(sol: dict) -> dict:
    """solution 归一：token 类抽 token，结构化类型（geetest/datadome 等）原样返回。"""
    if not isinstance(sol, dict):
        return {"raw": sol}
    token = sol.get("token") or sol.get("gRecaptchaResponse")
    if token:
        return {"token": token}
    if sol.get("text"):
        return {"text": sol["text"]}
    return dict(sol)


class _AntiShape:
    """AntiCaptcha 协议客户端（createTask/getTaskResult POST JSON）。"""

    def __init__(self, name: str, api: str, key: str, type_overrides: dict,
                 name_fix=None):
        self.name = name
        self.api = api.rstrip("/")
        self.key = key
        self.types = {**_TASK_TYPES, **type_overrides}
        self.fix = name_fix or (lambda t: t)

    async def solve(self, req: SolveRequest) -> dict:
        task_type = self.types.get(req.type)
        if not task_type:
            raise SolveError(f"{self.name} 不支持 {req.type}")
        task_type = self.fix(task_type)
        task = _task_params(req)
        task_type, task = _inject_proxy(task_type, task, req.meta.get("proxy"))
        task["type"] = task_type
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.post(f"{self.api}/createTask",
                               json={"clientKey": self.key, "task": task})
            data = r.json()
            task_id = data.get("taskId")
            if not task_id:
                raise SolveError(f"{self.name} createTask: {data.get('errorCode') or data}")
            for _ in range(config.EXTERNAL_POLL_MAX):
                await asyncio.sleep(3)
                d = (await cli.post(f"{self.api}/getTaskResult",
                                    json={"clientKey": self.key,
                                          "taskId": task_id})).json()
                if d.get("status") == "ready":
                    sol = _extract_solution(d.get("solution") or {})
                    if sol:
                        return sol
                    raise SolveError(f"{self.name} solution 空: {d}")
                if d.get("errorId"):
                    raise SolveError(f"{self.name}: {d.get('errorCode') or d}")
        raise SolveError(f"{self.name} 超时")


class _TwoCaptcha:
    """2Captcha 老协议：GET in.php 提交 / res.php 轮询。"""
    api_in = "https://2captcha.com/in.php"
    api_res = "https://2captcha.com/res.php"

    _METHOD = {
        "turnstile": "turnstile", "recaptcha_v2": "userrecaptcha",
        "recaptcha_v3": "userrecaptcha", "hcaptcha": "hcaptcha",
        "geetest": "geetest", "funcaptcha": "funcaptcha",
        "datadome": "datadome", "tendi": "tencent",
        "mtcaptcha": "mtcaptcha", "yidun": "yidun",
        "capy": "capy", "lemin": "lemin", "cutcaptcha": "cutcaptcha",
        "cybersiara": "cybersiara", "atbcaptcha": "atbCAPTCHA",
        "captchafox": "captchafox", "vk": "vk", "temu": "temu",
        "hunt": "hunt", "tspd": "tspd", "alibaba": "alibaba",
        "yandex": "yandex", "friendly": "friendly",
        "text": "text", "coordinates": "coordinates", "rotate": "rotate",
        "boundingbox": "boundingbox", "drawaround": "drawaround",
        "dragdrop": "dragdrop", "audio": "audio",
    }

    def __init__(self, key: str):
        self.key = key
        self.name = "2captcha"

    def _params(self, req: SolveRequest, method: str) -> dict:
        meta = req.meta or {}
        p = {"key": self.key, "method": method, "pageurl": req.page_url, "json": 1}
        if method == "userrecaptcha":
            p["googlekey"] = req.sitekey
            if req.type == "recaptcha_v3":
                p["version"] = "v3"
                p["action"] = req.action or meta.get("pageAction") or "submit"
                p["min_score"] = meta.get("min_score", 0.4)
        elif method == "funcaptcha":
            p["publickey"] = req.sitekey
            if meta.get("subdomain"):
                p["surl"] = meta["subdomain"]
            if meta.get("data"):
                p["data"] = meta["data"]
        elif method == "geetest":
            p["gt"] = meta.get("gt") or req.sitekey
            p["challenge"] = meta.get("challenge", "")
            if meta.get("api_server"):
                p["api_server"] = meta["api_server"]
        elif method == "datadome":
            p["captcha_url"] = meta.get("captcha_url", "")
            p["useragent"] = meta.get("user_agent", "")
            prox = meta.get("proxy") or {}
            if prox.get("server"):
                p["proxy"] = f"{prox.get('username','')}:{prox.get('password','')}@{prox['server']}"
                p["proxytype"] = "HTTP"
        elif method == "tencent":
            p["appid"] = meta.get("app_id") or req.sitekey
        elif method == "capy":
            p["captchakey"] = req.sitekey
            if meta.get("api_server"):
                p["api_server"] = meta["api_server"]
        elif method == "lemin":
            p["div_id"] = meta.get("div_id", "")
            p["sitekey"] = req.sitekey
        elif method == "text":
            p["textcaptcha"] = meta.get("question") or req.prompt
        elif method in ("coordinates", "rotate", "boundingbox",
                        "drawaround", "dragdrop", "audio"):
            p["body"] = (req.images or [""])[0]
            if req.prompt or meta.get("instructions"):
                p["instructions"] = req.prompt or meta["instructions"]
        else:
            p["sitekey"] = req.sitekey
        return p

    async def solve(self, req: SolveRequest) -> dict:
        method = self._METHOD.get(req.type)
        if not method:
            raise SolveError(f"2Captcha 不支持 {req.type}")
        async with httpx.AsyncClient(timeout=30) as cli:
            r = await cli.get(self.api_in, params=self._params(req, method))
            data = r.json()
            if data.get("status") != 1:
                raise SolveError(f"2Captcha createTask: {data}")
            task_id = data["request"]
            for _ in range(config.EXTERNAL_POLL_MAX):
                await asyncio.sleep(3)
                d = (await cli.get(self.api_res, params={
                    "key": self.key, "action": "get", "id": task_id, "json": 1})).json()
                if d.get("status") == 1:
                    return {"token": d["request"]}
                if d.get("request") != "CAPCHA_NOT_READY":
                    raise SolveError(f"2Captcha: {d}")
        raise SolveError("2Captcha 超时")


def _clients() -> list:
    """按配置顺序实例化有 key 的外部客户端。"""
    out = []
    for name, spec in _PROVIDERS.items():
        key = spec["key"]()
        if key:
            out.append(_AntiShape(name, spec["api"], key, spec.get("types", {}),
                                  spec.get("fix")))
    if config.TWOCAPTCHA_KEY:
        out.append(_TwoCaptcha(config.TWOCAPTCHA_KEY))
    return out


@register
class ExternalBackend(Backend):
    name = "external"
    handles = tuple(_TASK_TYPES) + ("cf_clearance",)

    def available(self) -> bool:
        return super().available() and bool(
            config.YESCAPTCHA_KEY or config.TWOCAPTCHA_KEY
            or config.CAPMONSTER_KEY or config.EZCAPTCHA_KEY
            or config.CAPSOLVER_KEY)

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        errors: list[str] = []
        for cli in _clients():
            try:
                sol = await cli.solve(req)
                return SolveOutcome(sol, engine=f"{self.name}:{cli.name}")
            except SolveError as e:
                errors.append(f"{cli.name}: {e}")
        raise SolveError("; ".join(errors) or "外部 API 未配置")
