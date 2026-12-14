"""任务表：taskId + 轮询结果，兼容现有 /turnstile /result 客户端习惯。"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field

from solver import config
from solver.backends.base import SolveError, SolveRequest, get_chain

log = logging.getLogger("cinlan-solver")


@dataclass
class Task:
    task_id: str
    type: str
    status: str = "processing"          # processing | ready | failed
    solution: dict | None = None
    error: str = ""
    engine: str = ""
    callback_url: str = ""              # AntiCaptcha callbackUrl：完成后 POST 结果
    created_at: float = field(default_factory=time.time)


class QueueFullError(RuntimeError):
    pass


# 成功率统计 + sitekey 熔断：连续 _CIRCUIT_LIMIT 败拒收，成功后重置
STATS: dict[tuple[str, str], dict] = {}
_CIRCUIT_LIMIT = 3


def stats_snapshot() -> dict:
    return {f"{t}|{k[:24]}": dict(v) for (t, k), v in STATS.items()}


class TaskManager:
    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}
        self._pending = 0
        self._lock = asyncio.Lock()

    @property
    def pending(self) -> int:
        return self._pending

    async def submit(self, req: SolveRequest) -> Task:
        async with self._lock:
            self._gc()
            if self._pending >= config.MAX_PENDING:
                raise QueueFullError("solver task queue is full")
            self._pending += 1
            task = Task(task_id=uuid.uuid4().hex, type=req.type,
                        callback_url=str((req.meta or {}).get("callback_url", "")))
            self._tasks[task.task_id] = task
        asyncio.create_task(self._run(task, req))
        return task

    async def _run(self, task: Task, req: SolveRequest) -> None:
        try:
            key = (req.type, req.sitekey or "-")
            st = STATS.setdefault(key, {"ok": 0, "fail": 0, "streak": 0,
                                        "last_err": ""})
            if st["streak"] >= _CIRCUIT_LIMIT:
                task.status = "failed"
                task.error = (f"sitekey 熔断：{req.type}/{key[1][:20]} 连续 "
                              f"{st['streak']} 败（{st['last_err'][:120]}），"
                              "解后重置")
                log.warning("[task %s] circuit-open %s", task.task_id[:8], key)
                return
            chain = get_chain(req.type)
            if not chain:
                raise SolveError(f"类型 {req.type} 无可用 backend")
            errors: list[str] = []
            for backend in chain:
                try:
                    log.info("[task %s] try backend=%s", task.task_id[:8], backend.name)
                    outcome = await asyncio.wait_for(
                        backend.solve(req), timeout=config.SOLVE_TIMEOUT
                    )
                    task.status = "ready"
                    task.solution = outcome.solution
                    task.engine = outcome.engine
                    st["ok"] += 1
                    st["streak"] = 0
                    log.info("[task %s] solved by %s", task.task_id[:8], outcome.engine)
                    return
                except SolveError as e:
                    errors.append(f"{backend.name}: {e}")
                    log.warning("[task %s] %s failed: %s", task.task_id[:8], backend.name, e)
                except asyncio.TimeoutError:
                    errors.append(f"{backend.name}: timeout {config.SOLVE_TIMEOUT}s")
                    log.warning("[task %s] %s timeout", task.task_id[:8], backend.name)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"{backend.name}: {type(e).__name__}: {e}")
                    log.exception("[task %s] %s crashed", task.task_id[:8], backend.name)
            task.status = "failed"
            task.error = " | ".join(errors)[:2000] or "no backend succeeded"
            st["fail"] += 1
            st["streak"] += 1
            st["last_err"] = task.error[:200]
        finally:
            self._pending = max(0, self._pending - 1)
            if task.callback_url:
                asyncio.create_task(self._push_callback(task))

    async def _push_callback(self, task: Task) -> None:
        """完成后向 callbackUrl POST 结果（getTaskResult 同形体），3 次重试。"""
        import httpx
        body = {
            "taskId": task.task_id,
            "status": task.status,
            "errorId": 0 if task.status == "ready" else 1,
            "solution": task.solution or {},
            "errorCode": None if task.status == "ready" else "ERROR_CAPTCHA_UNSOLVABLE",
            "errorDescription": None if task.status == "ready" else task.error[:300],
        }
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=config.CALLBACK_TIMEOUT) as cli:
                    r = await cli.post(task.callback_url, json=body)
                    if r.status_code < 500:
                        return
            except Exception as e:
                log.warning("[task %s] callback %s attempt %d: %s",
                            task.task_id[:8], task.callback_url, attempt, e)
            await asyncio.sleep(2)

    def get(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    def _gc(self) -> None:
        now = time.time()
        stale = [tid for tid, t in self._tasks.items() if now - t.created_at > config.TASK_TTL_SECONDS]
        for tid in stale:
            self._tasks.pop(tid, None)


manager = TaskManager()
