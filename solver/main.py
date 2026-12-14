"""cinlan-solver FastAPI 入口。

端点：
  POST /v1/solve    {type,page_url?,sitekey?,action?,cdata?,images?:b64[],prompt?,grid?,meta?,callbackUrl?}
                    → {taskId}
  GET  /v1/result   ?id= → {status:processing} | {status:ready,solution,engine} | {errorId,...}
  POST /v1/detect   {url} 或 {html,url?} → {type,sitekey,page_url}
  GET  /v1/health   → {service,pending,max_pending,backends}
  GET  /v1/stats    → 学习库统计

  兼容路由：/turnstile + /result（经典 solver 提交/轮询形状）
  AntiCaptcha 兼容：POST /createTask + /getTaskResult（clientKey = 本服务 Bearer token，
                    task.type 自动映射内部 type，支持 callbackUrl / proxy 字段）
"""
from __future__ import annotations

import hmac
import json
import logging
import time

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from solver import classify, config
from solver.backends import external
from solver.backends.base import SolveRequest, init_backends, registered_names
from solver.tasks import QueueFullError, manager

logging.basicConfig(level=logging.INFO,
                    format="[%(asctime)s] [%(levelname)s] %(name)s: %(message)s",
                    datefmt="%H:%M:%S")

app = FastAPI(title="cinlan-solver", version="0.1.0")


@app.on_event("startup")
async def _startup() -> None:
    init_backends()


# ---------- 模型 ----------

class SolveIn(BaseModel):
    type: str = "auto"
    page_url: str = ""
    sitekey: str = ""
    action: str = ""
    cdata: str = ""
    images: list[str] = Field(default_factory=list)
    prompt: str = ""
    grid: dict = Field(default_factory=dict)
    meta: dict = Field(default_factory=dict)
    callbackUrl: str = ""               # 完成后 POST 结果（AntiCaptcha 同款）


class CreateTaskIn(BaseModel):
    clientKey: str = ""
    task: dict = Field(default_factory=dict)
    callbackUrl: str = ""
    languagePool: str = ""
    softId: str = ""


class TaskResultIn(BaseModel):
    clientKey: str = ""
    taskId: str = ""


class ReportIn(BaseModel):
    clientKey: str = ""
    taskId: str = ""


class DetectIn(BaseModel):
    url: str = ""
    html: str = ""


# ---------- 认证 ----------

def _auth(authorization: str | None) -> None:
    supplied = ""
    if authorization and authorization.startswith("Bearer "):
        supplied = authorization[7:].strip()
    if not supplied or not hmac.compare_digest(supplied, config.TOKEN):
        raise HTTPException(status_code=401, detail="Unauthorized",
                            headers={"WWW-Authenticate": "Bearer"})


# ---------- 端点 ----------

@app.post("/v1/solve")
async def v1_solve(body: SolveIn, authorization: str | None = Header(None)):
    _auth(authorization)
    meta = dict(body.meta or {})
    if body.callbackUrl:
        meta["callback_url"] = body.callbackUrl
    req = SolveRequest(type=body.type.strip().lower(), page_url=body.page_url,
                       sitekey=body.sitekey, action=body.action, cdata=body.cdata,
                       images=body.images, prompt=body.prompt, grid=body.grid,
                       meta=meta)
    if req.type in ("", "auto"):
        req.type = await _auto_type(req)
    try:
        task = await manager.submit(req)
    except QueueFullError:
        return JSONResponse(status_code=429,
                            content={"errorId": 1, "errorCode": "ERROR_CAPACITY",
                                     "errorDescription": "solver task queue is full"},
                            headers={"Retry-After": "2"})
    return {"errorId": 0, "taskId": task.task_id}


async def _auto_type(req: SolveRequest) -> str:
    if req.images:
        # 有图：按尺寸/数量猜；grid 需调用方给 prompt，否则按 image_text
        return "grid" if req.prompt and req.grid else "image_text"
    if req.page_url:
        try:
            det = await classify.detect_from_url(req.page_url)
            if det.get("type") and det["type"] != "unknown":
                if det.get("sitekey") and not req.sitekey:
                    req.sitekey = det["sitekey"]
                return det["type"]
        except Exception:
            pass
        return "turnstile"  # 页面类默认 turnstile 尝试
    return "manual"


@app.get("/v1/result")
async def v1_result(id: str = Query(""), authorization: str | None = Header(None)):
    _auth(authorization)
    task = manager.get(id)
    if task is None:
        return {"errorId": 1, "errorCode": "ERROR_WRONG_CAPTCHA_ID",
                "errorDescription": "Task not found"}
    if task.status == "processing":
        return {"status": "processing"}
    if task.status == "failed":
        return {"errorId": 1, "errorCode": "ERROR_CAPTCHA_UNSOLVABLE",
                "errorDescription": task.error[:500]}
    return {"errorId": 0, "status": "ready", "solution": task.solution,
            "engine": task.engine}


@app.post("/v1/detect")
async def v1_detect(body: DetectIn, authorization: str | None = Header(None)):
    _auth(authorization)
    result: dict
    if body.url and not body.html:
        if not classify.is_public_http_url(body.url):
            raise HTTPException(status_code=400, detail="url 必须是公网 http(s)")
        try:
            result = await classify.detect_from_url(body.url)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"抓取失败: {e}")
    else:
        result = classify.detect_from_html(body.html, body.url)

    # SPA：静态判不出 → 浏览器渲染再判
    if result.get("type") == "unknown" and (body.url or result.get("page_url")):
        from solver.backends import browser_detect
        url = result.get("page_url") or body.url
        try:
            rendered = await browser_detect.render_detect(url)
            if rendered.get("type") != "unknown":
                return rendered
        except Exception as e:
            result["render_error"] = str(e)[:200]
    return result


@app.get("/v1/health")
async def v1_health():
    return {"service": "cinlan-solver", "pending": manager.pending,
            "max_pending": config.MAX_PENDING,
            "backends": registered_names()}


@app.get("/v1/stats")
async def v1_stats(authorization: str | None = Header(None)):
    _auth(authorization)
    from solver.vision import store
    from solver.tasks import stats_snapshot
    out = dict(store.stats())
    out["solves"] = stats_snapshot()  # per (type|sitekey): ok/fail/streak
    return out


# ---------- AntiCaptcha 协议兼容（/createTask + /getTaskResult） ----------

def _client_key(key: str) -> None:
    if not key or not hmac.compare_digest(key.strip(), config.TOKEN):
        raise HTTPException(status_code=401, detail={
            "errorId": 1, "errorCode": "ERROR_KEY_DOES_NOT_EXIST",
            "errorDescription": "clientKey 无效（clientKey 即本服务 Bearer token）"})


def _anti_proxy(task: dict) -> dict | None:
    """AntiCaptcha proxyType/Address/Port/Login/Password → meta.proxy 形状。"""
    addr = task.get("proxyAddress")
    if not addr:
        return None
    ptype = (task.get("proxyType") or "http").lower()
    port = task.get("proxyPort", "")
    return {"server": f"{ptype}://{addr}:{port}".rstrip(":"),
            "username": task.get("proxyLogin", ""),
            "password": task.get("proxyPassword", "")}


# AntiCaptcha task.type → 内部 type（值 = 转换函数名或内部 type 字符串）
_ANTI_TYPES = {
    "TurnstileTask": "turnstile", "TurnstileTaskProxyless": "turnstile",
    "RecaptchaV2Task": "recaptcha_v2", "RecaptchaV2TaskProxyless": "recaptcha_v2",
    "RecaptchaV2EnterpriseTask": "recaptcha_v2",
    "RecaptchaV2EnterpriseTaskProxyless": "recaptcha_v2",
    "RecaptchaV3Task": "recaptcha_v3", "RecaptchaV3TaskProxyless": "recaptcha_v3",
    "HCaptchaTask": "hcaptcha", "HCaptchaTaskProxyless": "hcaptcha",
    "FunCaptchaTask": "funcaptcha", "FunCaptchaTaskProxyless": "funcaptcha",
    "GeeTestTask": "geetest", "GeeTestTaskProxyless": "geetest",
    "GeeTestV3Task": "geetest", "GeeTestV4TaskProxyless": "geetest_v4",
    "DataDomeTask": "datadome", "DataDomeSliderTask": "datadome",
    "AntiAwsWafTask": "aws_waf", "AntiAwsWafTaskProxyless": "aws_waf",
    "TenDiTask": "tendi", "TenDiTaskProxyless": "tendi",
    "YidunTask": "yidun", "YidunTaskProxyless": "yidun",
    "BinanceTask": "binance", "BinanceTaskProxyless": "binance",
    "ImpervaTask": "imperva", "ImpervaTaskProxyless": "imperva",
    "ProsopoTask": "prosopo", "ProsopoTaskProxyless": "prosopo",
    "MTCaptchaTask": "mtcaptcha", "MTCaptchaTaskProxyless": "mtcaptcha",
    "AltchaTask": "altcha", "AltchaTaskProxyless": "altcha",
    "BasiliskTask": "basilisk", "BasiliskTaskProxyless": "basilisk",
    "ImageToTextTask": "image_text",
    # CapSolver 拼写（ProxyLess）+ 独家任务名
    "TurnstileTaskProxyLess": "turnstile",
    "RecaptchaV2TaskProxyLess": "recaptcha_v2",
    "ReCaptchaV2Task": "recaptcha_v2", "ReCaptchaV2TaskProxyLess": "recaptcha_v2",
    "ReCaptchaV3Task": "recaptcha_v3", "ReCaptchaV3TaskProxyLess": "recaptcha_v3",
    "RecaptchaV3TaskProxyLess": "recaptcha_v3",
    "RecaptchaV2EnterpriseTaskProxyLess": "recaptcha_v2",
    "ReCaptchaV2EnterpriseTaskProxyLess": "recaptcha_v2",
    "HCaptchaTaskProxyLess": "hcaptcha",
    "FunCaptchaTaskProxyLess": "funcaptcha",
    "GeeTestTaskProxyLess": "geetest",
    "GeeTestV3TaskProxyLess": "geetest",
    "GeeTestV4TaskProxyLess": "geetest_v4",
    "TenDiTaskProxyLess": "tendi",
    "YidunTaskProxyLess": "yidun",
    "BinanceTaskProxyLess": "binance",
    "ImpervaTaskProxyLess": "imperva",
    "ProsopoTaskProxyLess": "prosopo",
    "MTCaptchaTaskProxyLess": "mtcaptcha",
    "AltchaTaskProxyLess": "altcha",
    "BasiliskTaskProxyLess": "basilisk",
    "AntiAwsWafTaskProxyLess": "aws_waf", "AwsWafTaskProxyLess": "aws_waf",
    "LeminTaskProxyless": "lemin", "LeminTaskProxyLess": "lemin",
    "LeminTask": "lemin",
    "AntiCloudflareTask": "cf_clearance",
    "CloudflareTaskProxyless": "cf_clearance", "CloudflareTaskProxyLess": "cf_clearance",
    "AntiAkamaiTask": "akamai", "AntiAkamaiTaskProxyless": "akamai",
    "AntiAkamaiWebTask": "akamai", "AntiAkamaiBMPTask": "akamai",
    "AntiKasadaTask": "kasada", "AntiKasadaTaskProxyless": "kasada",
    "AntiKasadaTaskProxyLess": "kasada",
    "AntiImpervaTask": "imperva", "AntiImpervaTaskProxyless": "imperva",
    "AntiImpervaTaskProxyLess": "imperva",
    # ---- 长尾交互型 ----
    "CapyTaskProxyless": "capy", "CapyTaskProxyLess": "capy", "CapyTask": "capy",
    "CutCaptchaTaskProxyless": "cutcaptcha", "CutCaptchaTaskProxyLess": "cutcaptcha",
    "CyberSiARATaskProxyless": "cybersiara", "CyberSiARATaskProxyLess": "cybersiara",
    "AtbCaptchaTaskProxyless": "atbcaptcha", "AtbCaptchaTaskProxyLess": "atbcaptcha",
    "AtbCAPTCHATaskProxyless": "atbcaptcha", "AtbCAPTCHATaskProxyLess": "atbcaptcha",
    "ProcaptchaTaskProxyless": "procaptcha", "ProcaptchaTaskProxyLess": "procaptcha",
    "CaptchaFoxTaskProxyless": "captchafox", "CaptchaFoxTaskProxyLess": "captchafox",
    "VKTaskProxyless": "vk", "VKTaskProxyLess": "vk", "VKCaptchaTaskProxyless": "vk",
    "TemuTaskProxyless": "temu", "TemuTaskProxyLess": "temu", "TemuTask": "temu",
    "HuntTaskProxyless": "hunt", "HuntTaskProxyLess": "hunt", "HuntTask": "hunt",
    "TSPDTaskProxyless": "tspd", "TSPDTaskProxyLess": "tspd", "TSPDTask": "tspd",
    "AlibabaTaskProxyless": "alibaba", "AlibabaTaskProxyLess": "alibaba",
    "AlibabaTask": "alibaba",
    "YandexSmartTaskProxyless": "yandex", "YandexSmartTaskProxyLess": "yandex",
    "YandexSmartCaptchaTaskProxyless": "yandex",
    "FriendlyTaskProxyless": "friendly", "FriendlyTaskProxyLess": "friendly",
    "FriendlyCaptchaTaskProxyless": "friendly",
    # ---- 简单类 ----
    "TextCaptchaTask": "text",
    "CoordinatesTask": "coordinates", "CoordinatesTaskProxyless": "coordinates",
    "RotateTask": "rotate",
    "BoundingBoxTask": "boundingbox",
    "DrawAroundTask": "drawaround",
    "DragAndDropTask": "dragdrop", "DragDropTask": "dragdrop",
    "AudioTask": "audio", "AudioCaptchaTask": "audio",
    "ComplexImageTask": "image_text",
}


def _from_anti(task: dict, callback_url: str) -> SolveRequest:
    """AntiCaptcha task 对象 → SolveRequest。不识别/不支持 → ValueError。"""
    ttype = task.get("type", "")
    inner = _ANTI_TYPES.get(ttype)
    if not inner:
        raise ValueError(f"unsupported task type: {ttype}")

    meta: dict = {}
    proxy = _anti_proxy(task)
    if proxy:
        meta["proxy"] = proxy

    page_url = task.get("websiteURL", "")
    sitekey = task.get("websiteKey", "") or task.get("websitePublicKey", "")
    images: list[str] = []
    action = ""

    if ttype.startswith(("RecaptchaV3",)):
        action = task.get("pageAction", "submit")
        if task.get("minScore") is not None:
            meta["min_score"] = task["minScore"]
        if task.get("isEnterprise"):
            meta["enterprise"] = 1
    elif "Enterprise" in ttype:
        meta["enterprise"] = 1
        if task.get("recaptchaDataSValue"):
            meta["data_s"] = task["recaptchaDataSValue"]
    elif ttype.startswith("FunCaptcha"):
        sitekey = task.get("websitePublicKey", "") or sitekey
        if task.get("funcaptchaApiJSSubdomain"):
            meta["subdomain"] = task["funcaptchaApiJSSubdomain"]
        if task.get("data"):
            meta["data"] = task["data"]
    elif ttype.startswith("GeeTest"):
        for k_in, k_out in (("gt", "gt"), ("challenge", "challenge"),
                            ("captcha_id", "captcha_id"), ("version", "version")):
            if task.get(k_in):
                meta[k_out] = task[k_in]
    elif ttype.startswith("DataDome"):
        for k_in, k_out in (("captchaUrl", "captcha_url"), ("userAgent", "user_agent"),
                            ("htmlPageBase64", "htmlPageBase64"),
                            ("datadomeCookie", "datadome_cookie")):
            if task.get(k_in):
                meta[k_out] = task[k_in]
    elif ttype.startswith("TenDi"):
        if task.get("appId"):
            meta["app_id"] = task["appId"]
    elif ttype.startswith("AntiAwsWaf"):
        for k_in, k_out in (("context", "context"), ("iv", "iv"),
                            ("challengeScript", "challenge_script"),
                            ("captchaScript", "captcha_script")):
            if task.get(k_in):
                meta[k_out] = task[k_in]
    elif ttype.startswith("Capy"):
        sitekey = task.get("captchakey", "") or sitekey
        if task.get("api_server"):
            meta["api_server"] = task["api_server"]
    elif ttype.startswith("Lemin"):
        sitekey = task.get("captchaId", "") or sitekey
        if task.get("div_id"):
            meta["div_id"] = task["div_id"]
    elif ttype.startswith("VK"):
        if task.get("redirectUri"):
            meta["redirect_uri"] = task["redirectUri"]
    elif ttype.startswith("Altcha"):
        if task.get("challengeUrl"):
            meta["challenge_url"] = task["challengeUrl"]
        if task.get("challenge"):
            meta["challenge"] = task["challenge"]
    elif ttype == "TextCaptchaTask":
        if task.get("question"):
            meta["question"] = task["question"]
    elif ttype in ("ImageToTextTask", "ComplexImageTask", "CoordinatesTask",
                   "RotateTask", "BoundingBoxTask", "DrawAroundTask",
                   "DragAndDropTask", "DragDropTask",
                   "AudioTask", "AudioCaptchaTask"):
        if task.get("body"):
            images = [task["body"]]
        if task.get("instructions"):
            meta["instructions"] = task["instructions"]

    if callback_url:
        meta["callback_url"] = callback_url
    return SolveRequest(type=inner, page_url=page_url, sitekey=sitekey,
                        action=action, images=images, meta=meta)


@app.post("/createTask")
async def compat_create_task(body: CreateTaskIn):
    _client_key(body.clientKey)
    try:
        req = _from_anti(body.task, body.callbackUrl)
    except ValueError as e:
        return {"errorId": 1, "errorCode": "ERROR_NO_SUCH_CAPCHA_ID",
                "errorDescription": str(e)}
    try:
        task = await manager.submit(req)
    except QueueFullError:
        return {"errorId": 1, "errorCode": "ERROR_TOO_MUCH_REQUESTS",
                "errorDescription": "solver task queue is full"}
    return {"errorId": 0, "taskId": task.task_id}


@app.post("/getTaskResult")
async def compat_get_task_result(body: TaskResultIn):
    _client_key(body.clientKey)
    task = manager.get(body.taskId)
    if task is None:
        return {"errorId": 1, "errorCode": "ERROR_WRONG_CAPTCHA_ID",
                "errorDescription": "Task not found"}
    if task.status == "processing":
        return {"errorId": 0, "status": "processing"}
    if task.status == "failed":
        return {"errorId": 1, "status": "error",
                "errorCode": "ERROR_CAPTCHA_UNSOLVABLE",
                "errorDescription": task.error[:500]}
    return {"errorId": 0, "status": "ready", "solution": task.solution,
            "cost": "0"}


@app.post("/getBalance")
async def compat_get_balance(body: TaskResultIn):
    """本地无计费——返回各外部供应商余额 + 本地哨兵值 9999。"""
    _client_key(body.clientKey)
    providers: dict = {}
    for name, spec in external._PROVIDERS.items():
        key = spec["key"]()
        if not key:
            continue
        try:
            async with httpx.AsyncClient(timeout=8) as cli:
                d = (await cli.post(f"{spec['api']}/getBalance",
                                    json={"clientKey": key})).json()
                providers[name] = d.get("balance")
        except Exception as e:
            providers[name] = f"err: {e}"
    if config.TWOCAPTCHA_KEY:
        try:
            async with httpx.AsyncClient(timeout=8) as cli:
                d = (await cli.get("https://2captcha.com/res.php", params={
                    "key": config.TWOCAPTCHA_KEY, "action": "getbalance",
                    "json": 1})).json()
                providers["2captcha"] = d.get("request")
        except Exception as e:
            providers["2captcha"] = f"err: {e}"
    return {"errorId": 0, "balance": 9999.0, "note": "local service, no billing",
            "providers": providers}


def _feedback(task_id: str, mark: str) -> dict:
    task = manager.get(task_id)
    if task is None:
        return {"errorId": 1, "errorCode": "ERROR_WRONG_CAPTCHA_ID",
                "errorDescription": "Task not found"}
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.DATA_DIR / "feedback.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"taskId": task_id, "type": task.type,
                                "engine": task.engine, "mark": mark,
                                "ts": int(time.time())},
                               ensure_ascii=False) + "\n")
    except Exception as e:
        log.warning("feedback write failed: %s", e)
    return {"errorId": 0, "status": "success"}


@app.post("/reportCorrect")
async def compat_report_correct(body: ReportIn):
    _client_key(body.clientKey)
    return _feedback(body.taskId, "correct")


@app.post("/reportIncorrect")
async def compat_report_incorrect(body: ReportIn):
    _client_key(body.clientKey)
    return _feedback(body.taskId, "incorrect")


# ---------- 兼容路由（提交/轮询形状） ----------

@app.get("/turnstile")
async def compat_turnstile(url: str = Query(""), sitekey: str = Query(""),
                           action: str = Query(""), cdata: str = Query(""),
                           authorization: str | None = Header(None)):
    _auth(authorization)
    if not url or not sitekey:
        return JSONResponse(status_code=400,
                            content={"errorId": 1, "errorCode": "ERROR_WRONG_PAGEURL"})
    req = SolveRequest(type="turnstile", page_url=url, sitekey=sitekey,
                       action=action, cdata=cdata)
    try:
        task = await manager.submit(req)
    except QueueFullError:
        return JSONResponse(status_code=429,
                            content={"errorId": 1, "errorCode": "ERROR_CAPACITY"},
                            headers={"Retry-After": "2"})
    return {"errorId": 0, "taskId": task.task_id}


@app.get("/result")
async def compat_result(id: str = Query(""), authorization: str | None = Header(None)):
    return await v1_result(id, authorization)


@app.get("/")
async def index():
    return {"service": "cinlan-solver", "version": "0.2.1",
            "endpoints": ["/v1/solve", "/v1/result", "/v1/detect", "/v1/health",
                          "/v1/stats", "/turnstile", "/result",
                          "/createTask", "/getTaskResult", "/getBalance",
                          "/reportCorrect", "/reportIncorrect"]}


def main() -> None:
    import uvicorn
    uvicorn.run("solver.main:app", host=config.HOST, port=config.PORT,
                workers=1, log_level="info")


if __name__ == "__main__":
    main()
