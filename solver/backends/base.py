"""Backend 抽象：一个 backend 解一类挑战；router 按类型依序尝试。"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Optional

from solver import config


class SolveError(RuntimeError):
    """backend 求解失败——router 会继续尝试链上的下一个。"""


@dataclass
class SolveRequest:
    type: str                          # turnstile | recaptcha_v2 | recaptcha_v3 | hcaptcha | cf_clearance |
                                       # geetest(_v4) | funcaptcha | datadome | aws_waf | tendi | yidun |
                                       # binance | imperva | prosopo | mtcaptcha | altcha | basilisk |
                                       # akamai | kasada | lemin |
                                       # image_text | slide | grid | qr | manual | auto
    page_url: str = ""                 # token 类挑战所在页面
    sitekey: str = ""                  # turnstile/recaptcha sitekey
    action: str = ""                   # turnstile action（可选）
    cdata: str = ""                    # turnstile cdata（可选）
    images: list[str] = field(default_factory=list)   # base64 图片（image_text/slide/grid/qr）
    prompt: str = ""                   # 挑战题面（grid: "Select all squares with..."；manual 说明）
    grid: dict = field(default_factory=dict)          # {"rows": 3, "cols": 3} 九宫格结构
    meta: dict = field(default_factory=dict)          # 透传参数（proxy、headers 等）


@dataclass
class SolveOutcome:
    solution: dict                     # {token} | {text} | {cells:[i]} | {offset:x} | {qr:[..]}
    engine: str                        # 实际解题的 backend 名
    meta: dict = field(default_factory=dict)


class Backend:
    name = "base"
    handles: tuple[str, ...] = ()

    async def solve(self, req: SolveRequest) -> SolveOutcome:
        raise SolveError(f"{self.name} 未实现")

    def available(self) -> bool:
        return self.name not in config.DISABLED


_REGISTRY: dict[str, Backend] = {}


def register(backend):
    """装饰器：把 backend 类实例化后注册。"""
    _REGISTRY[backend.name] = backend()
    return backend


def get_backend(name: str) -> Optional[Backend]:
    b = _REGISTRY.get(name)
    return b if b is not None and b.available() else None


def get_chain(req_type: str) -> list[Backend]:
    """按类型返回依序尝试的 backend 实例列表（跳过 disabled/未配置）。"""
    names = _CHAINS.get(req_type, _CHAINS["manual"])
    out: list[Backend] = []
    for n in names:
        b = get_backend(n)
        if b is not None:
            out.append(b)
    return out


# 路由表：本地优先，LLM/外部 API 兜底，最后 manual
_CHAINS: dict[str, list[str]] = {
    "turnstile":    ["turnstile_browser", "external"],
    "recaptcha_v2": ["recaptcha_browser", "external"],
    "recaptcha_enterprise": ["recaptcha_browser", "external"],
    "recaptcha_v3": ["recaptcha_v3_browser", "external"],
    "recaptcha_enterprise_v3": ["recaptcha_v3_browser", "external"],
    "cf_clearance": ["cf_clearance_browser", "external"],
    "hcaptcha":     ["hcaptcha_browser", "external"],
    "geetest":      ["geetest_browser", "external"],
    "geetest_v3":   ["geetest_browser", "external"],
    "geetest_v4":   ["geetest_browser", "external"],
    # funcaptcha：Arkose 反爬在本机源头拒（api.js 加载但 loadArkose 不触发）——
    # 需干净住宅 IP/真实站点环境再启自研 widget，先留 external
    "funcaptcha":   ["external"],
    "datadome":     ["external"],
    "aws_waf":      ["external"],
    "tendi":        ["external"],
    "yidun":        ["external"],
    "binance":      ["external"],
    "imperva":      ["external"],
    "prosopo":      ["external"],
    "mtcaptcha":    ["widget_browser", "external"],
    "altcha":       ["altcha_local", "external"],
    "basilisk":     ["external"],
    "akamai":       ["external"],
    "kasada":       ["external"],
    "lemin":        ["external"],
    # ---- 长尾交互型（external）----
    "capy":         ["external"],
    "cutcaptcha":   ["external"],
    "cybersiara":   ["external"],
    "atbcaptcha":   ["external"],
    "procaptcha":   ["external"],
    "captchafox":   ["external"],
    "vk":           ["external"],
    "temu":         ["external"],
    "hunt":         ["external"],
    "tspd":         ["external"],
    "alibaba":      ["external"],
    "yandex":       ["external"],
    "friendly":     ["external"],
    # ---- 简单类（图/文/动作）：LLM 自研优先，external 兜底 ----
    "text":         ["llm", "external"],
    "coordinates":  ["llm", "external"],
    "rotate":       ["llm", "external"],
    "boundingbox":  ["llm", "external"],
    "drawaround":   ["llm", "external"],
    "dragdrop":     ["llm", "external"],
    "audio":        ["external"],   # 语音识别重依赖（whisper），留付费
    "grid":         ["grid_local", "llm"],
    "image_text":   ["image_ddddocr", "llm"],
    "slide":        ["slide_cv", "llm"],
    "qr":           ["qr_cv"],
    "manual":       ["manual"],
}


def decode_b64_images(images: list[str]) -> list[bytes]:
    out = []
    for s in images:
        s = s.strip()
        if s.startswith("data:"):
            s = s.split(",", 1)[-1]
        out.append(base64.b64decode(s))
    return out


def init_backends() -> None:
    """import 触发注册（lazy，避免重依赖拖慢启动）。"""
    from . import qr, image_text, slide, grid, llm, external  # noqa: F401
    for mod in ("turnstile", "recaptcha", "recaptcha_v3", "hcaptcha",
                "cf_clearance", "geetest", "widget", "altcha"):
        try:
            __import__(f"solver.backends.{mod}")
        except Exception:
            pass


def registered_names() -> list[str]:
    return sorted(_REGISTRY)
