"""学习库：LLM/本地解题样本落 sqlite，之后同类样本本地直接命中。

三层复用机制：
1. label_aliases  —— 题面文字 → 规范化标签，LLM 只需归一化一次
2. phash 精确缓存  —— 同图同题直接给答案
3. embedding kNN   —— 相似图（轻微裁剪/缩放/扰动）按余弦相似命中
"""
from __future__ import annotations

import io
import json
import sqlite3
import threading
import time

import numpy as np
from PIL import Image

from solver import config

_DB = config.DATA_DIR / "learning.db"
_lock = threading.Lock()


def _conn() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init() -> None:
    with _lock, _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            challenge_type TEXT NOT NULL,
            label TEXT NOT NULL,
            phash TEXT NOT NULL,
            embedding BLOB,
            answer TEXT NOT NULL,
            source TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_samples_tl ON samples(challenge_type, label);
        CREATE INDEX IF NOT EXISTS idx_samples_ph ON samples(challenge_type, label, phash);
        CREATE TABLE IF NOT EXISTS label_aliases (
            prompt TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stats (
            key TEXT PRIMARY KEY,
            value INTEGER NOT NULL
        );
        """)


def _phash(image: Image.Image, size: int = 16) -> str:
    """平均感知哈希，返回 hex 串。"""
    g = image.convert("L").resize((size, size), Image.LANCZOS)
    arr = np.asarray(g, dtype=np.float32)
    mean = arr.mean()
    bits = (arr > mean).astype(np.uint8).flatten()
    return "".join(f"{int(''.join(str(b) for b in bits[i:i+4]), 2):x}"
                   for i in range(0, len(bits), 4))


def phash_bytes(raw: bytes) -> str:
    return _phash(Image.open(io.BytesIO(raw)))


def _bump(key: str, n: int = 1) -> None:
    with _lock, _conn() as c:
        c.execute("INSERT INTO stats(key,value) VALUES(?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=value+excluded.value", (key, n))


def normalize_label(prompt: str) -> str | None:
    """题面 → 已归一化标签；没见过返回 None。"""
    key = " ".join((prompt or "").lower().split())
    if not key:
        return None
    with _lock, _conn() as c:
        row = c.execute("SELECT label FROM label_aliases WHERE prompt=?", (key,)).fetchone()
    return row[0] if row else None


def save_label_alias(prompt: str, label: str) -> None:
    key = " ".join((prompt or "").lower().split())
    if not key or not label:
        return
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO label_aliases(prompt,label,created_at) VALUES(?,?,?)",
                  (key, label, time.time()))


def learn(challenge_type: str, label: str, image: Image.Image, answer: bool | str, source: str,
          embedding: np.ndarray | None = None) -> None:
    """存一条样本。answer: grid 用 True/False（是否应点）；image_text 用文本。"""
    ph = _phash(image)
    emb = None
    if embedding is not None:
        emb = embedding.astype(np.float32).tobytes()
    ans = json.dumps(answer)
    with _lock, _conn() as c:
        # 同 (type,label,phash) 只留一条，后写的覆盖
        c.execute("DELETE FROM samples WHERE challenge_type=? AND label=? AND phash=?",
                  (challenge_type, label, ph))
        c.execute("INSERT INTO samples(challenge_type,label,phash,embedding,answer,source,created_at)"
                  " VALUES(?,?,?,?,?,?,?)",
                  (challenge_type, label, ph, emb, ans, source, time.time()))
    _bump(f"learned.{challenge_type}")


def exact_lookup(challenge_type: str, label: str, image: Image.Image):
    ph = _phash(image)
    with _lock, _conn() as c:
        row = c.execute(
            "SELECT answer FROM samples WHERE challenge_type=? AND label=? AND phash=? LIMIT 1",
            (challenge_type, label, ph)).fetchone()
    if row:
        _bump("hit.exact")
        return json.loads(row[0])
    return None


def knn_lookup(challenge_type: str, label: str, embedding: np.ndarray,
               threshold: float | None = None):
    """同 (type,label) 内向量库最近邻；相似度达标返 (answer, similarity)，否则 None。"""
    thr = config.KNN_THRESHOLD if threshold is None else threshold
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT embedding, answer FROM samples WHERE challenge_type=? AND label=? "
            "AND embedding IS NOT NULL", (challenge_type, label)).fetchall()
    if not rows:
        return None
    mat = np.frombuffer(b"".join(r[0] for r in rows), dtype=np.float32).reshape(len(rows), -1)
    q = embedding.astype(np.float32).reshape(1, -1)
    sims = (mat @ q.T).flatten()  # 向量均已 L2 归一
    i = int(sims.argmax())
    if float(sims[i]) >= thr:
        _bump("hit.knn")
        return json.loads(rows[i][1]), float(sims[i])
    return None


def stats() -> dict:
    with _lock, _conn() as c:
        total = c.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
        by_type = dict(c.execute(
            "SELECT challenge_type, COUNT(*) FROM samples GROUP BY challenge_type").fetchall())
        counters = dict(c.execute("SELECT key, value FROM stats").fetchall())
    return {"samples_total": total, "by_type": by_type, "counters": counters}


init()
