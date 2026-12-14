"""环境配置。全部 CS_* 前缀，均可被环境变量覆盖。"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = Path(os.environ.get("CS_MODELS_DIR", ROOT / "models"))
DATA_DIR = Path(os.environ.get("CS_DATA_DIR", ROOT / "data"))

HOST = os.environ.get("CS_HOST", "127.0.0.1")
PORT = int(os.environ.get("CS_PORT", "8890"))
MAX_PENDING = max(1, int(os.environ.get("CS_MAX_PENDING", "16")))
TASK_TTL_SECONDS = int(os.environ.get("CS_TASK_TTL", "3600"))

# 浏览器池（token 类挑战：turnstile / recaptcha_v2）
BROWSER_POOL_SIZE = max(1, int(os.environ.get("CS_BROWSER_POOL", "1")))
BROWSER_HEADLESS = os.environ.get("CS_HEADLESS", "1") != "0"
BROWSER_KIND = os.environ.get("CS_BROWSER", "camoufox")  # camoufox | chromium | chrome | msedge
BROWSER_EXE = os.environ.get("CS_BROWSER_EXE", "")  # 自定义可执行路径，优先于 BROWSER_KIND
SOLVE_TIMEOUT = int(os.environ.get("CS_SOLVE_TIMEOUT", "120"))
DEBUG_SHOTS = os.environ.get("CS_DEBUG_SHOTS", "0") == "1"  # 挑战截图落 hcap_debug/

# LLM（OpenAI 兼容 vision endpoint）
LLM_BASE_URL = os.environ.get("CS_LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.environ.get("CS_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("CS_LLM_MODEL", "glm-4v-flash")
LLM_TIMEOUT = float(os.environ.get("CS_LLM_TIMEOUT", "60"))

# 外部打码平台（前三个同 AntiCaptcha createTask/getTaskResult 协议形状）
YESCAPTCHA_KEY = os.environ.get("CS_YESCAPTCHA_KEY", "")
TWOCAPTCHA_KEY = os.environ.get("CS_2CAPTCHA_KEY", "")
CAPMONSTER_KEY = os.environ.get("CS_CAPMONSTER_KEY", "")
EZCAPTCHA_KEY = os.environ.get("CS_EZCAPTCHA_KEY", "")
CAPSOLVER_KEY = os.environ.get("CS_CAPSOLVER_KEY", "")
EXTERNAL_POLL_MAX = int(os.environ.get("CS_EXTERNAL_POLL_MAX", "60"))

# callbackUrl 结果推送
CALLBACK_TIMEOUT = float(os.environ.get("CS_CALLBACK_TIMEOUT", "10"))

# 学习库阈值
KNN_THRESHOLD = float(os.environ.get("CS_KNN_THRESHOLD", "0.88"))
YOLO_CONF = float(os.environ.get("CS_YOLO_CONF", "0.10"))

# CLIP embedding/kNN 默认关：clip vision+text 双模型 577MB，首个 grid 任务
# 触发加载后常驻（RSS +350~450MB）；learning.db 有 YOLO 时代垃圾样本，
# kNN 命中率低、LLM grid 精度已达标。phash 精确缓存不受影响（纯 numpy）。
# 开 = CS_VISION_KNN=1
VISION_KNN = os.environ.get("CS_VISION_KNN", "0") == "1"

DISABLED = {x.strip().lower() for x in os.environ.get("CS_DISABLE_BACKENDS", "").split(",") if x.strip()}


def _load_token() -> str:
    """CS_TOKEN 优先；否则读 data/.solver_token；再没有就生成并落盘。"""
    tok = os.environ.get("CS_TOKEN", "").strip()
    if tok:
        return tok
    tok_file = DATA_DIR / ".solver_token"
    if tok_file.exists():
        existing = tok_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    tok_file.parent.mkdir(parents=True, exist_ok=True)
    tok = secrets.token_urlsafe(32)
    tok_file.write_text(tok, encoding="utf-8")
    return tok


TOKEN = _load_token()


def llm_configured() -> bool:
    return bool(LLM_BASE_URL and LLM_API_KEY)
