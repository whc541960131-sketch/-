"""多机调度中心（F044，后端半）—— 调度注册表 + worker 握手/心跳 + 任务分发。

设计目标（对齐 F042/F034/F046 的"注入式/鸭子类型/分层/可单测"铁律）：
  - DispatchCenter 是**纯逻辑**（不依赖网络/DB），所有 worker 交互经可注入的
    `executor_fn(workflow_dict) -> dict` 完成；真实多机传输层（HTTP/WS）留待部署，
    协议消息全部为可序列化 dict，跨机只需套一层 transport。
  - 线程安全：所有注册表变更走 self._lock，worker.run 在后台 daemon 线程执行并回调
    center.report_result —— 模拟"中心派发后不阻塞、worker 执行完回报"的多机语义。
  - 零外部依赖，可单测（测试用 fake executor_fn 确定性返回）。

状态语义：
  WorkerAgent.status: "idle" | "busy" | "offline"
  DispatchJob.status:  "dispatched" -> "running" -> "done" | "no_worker" | "rejected"
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------

WORKER_IDLE = "idle"
WORKER_BUSY = "busy"
WORKER_OFFLINE = "offline"

JOB_DISPATCHED = "dispatched"
JOB_RUNNING = "running"
JOB_DONE = "done"
JOB_NO_WORKER = "no_worker"
JOB_REJECTED = "rejected"


@dataclass
class WorkerAgent:
    """被调度的工作机（物理机/容器/进程均可）。

    executor_fn: 接收 workflow dict，返回执行结果 dict（{"success": bool, ...}）。
                  真实部署中此函数会把任务发往远端并异步回报；本后端半直接本地执行。
    """

    id: str
    name: str = ""
    capabilities: List[str] = field(default_factory=list)
    address: str = ""  # 部署期填远端地址；本地半填 "local"
    status: str = WORKER_IDLE
    last_heartbeat: float = field(default_factory=time.time)
    current_job_id: Optional[str] = None
    executor_fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "capabilities": list(self.capabilities),
            "address": self.address,
            "status": self.status,
            "last_heartbeat": self.last_heartbeat,
            "current_job_id": self.current_job_id,
        }

    def run(self, job: "DispatchJob", center: "DispatchCenter") -> None:
        """在后台线程执行任务并回报结果（模拟多机异步语义）。"""

        fn = self.executor_fn

        def _task() -> None:
            try:
                if fn is None:
                    center.report_result(job.job_id, False, {"error": "worker 无 executor_fn"})
                    return
                res = fn(job.workflow)
                if not isinstance(res, dict):
                    res = {"success": False, "error": "executor_fn 返回值非 dict"}
                center.report_result(job.job_id, bool(res.get("success", False)), res)
            except Exception as e:  # 兜底：执行异常也回报失败，避免任务永久挂起
                center.report_result(job.job_id, False, {"error": f"{type(e).__name__}: {e}"})

        t = threading.Thread(target=_task, daemon=True, name=f"worker-{self.id}")
        t.start()


@dataclass
class DispatchJob:
    job_id: str
    workflow: Dict[str, Any]
    required_capabilities: List[str] = field(default_factory=list)
    submitted_at: float = field(default_factory=time.time)
    status: str = JOB_DISPATCHED
    worker_id: Optional[str] = None
    success: Optional[bool] = None
    result: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "worker_id": self.worker_id,
            "success": self.success,
            "result": self.result,
            "error": self.error,
            "required_capabilities": list(self.required_capabilities),
            "submitted_at": self.submitted_at,
        }


# ---------------------------------------------------------------------------
# 调度中心
# ---------------------------------------------------------------------------

class DispatchCenter:
    """线程安全的多机调度中心（纯逻辑，无网络依赖）。

    用法:
        center = DispatchCenter()
        center.register(WorkerAgent(id="w1", capabilities=["ocr"], executor_fn=fake_run))
        job = center.submit({"nodes": [...]})  # 自动挑 idle+online 的 worker
        center.wait_for_job(job.job_id)         # 轮询至终态
    """

    def __init__(self, heartbeat_timeout: float = 30.0):
        self._lock = threading.RLock()
        self._workers: Dict[str, WorkerAgent] = {}
        self._jobs: Dict[str, DispatchJob] = {}
        self.heartbeat_timeout = heartbeat_timeout
        # reaper 后台线程（默认不启动，由部署方 start_reaper）
        self._reaper: Optional[threading.Thread] = None
        self._reaper_running = False
        self._reaper_interval = 10.0

    # ------------------------------------------------------------------
    # worker 生命周期（握手 / 心跳 / 注销）
    # ------------------------------------------------------------------

    def register(self, worker: WorkerAgent) -> bool:
        """注册（握手）一台工作机。已存在则覆盖（视为重连）。"""
        with self._lock:
            worker.status = WORKER_IDLE
            worker.last_heartbeat = time.time()
            worker.current_job_id = None
            self._workers[worker.id] = worker
            return True

    def unregister(self, worker_id: str) -> bool:
        """注销一台工作机。"""
        with self._lock:
            return self._workers.pop(worker_id, None) is not None

    def heartbeat(self, worker_id: str) -> bool:
        """心跳：刷新最后活跃时间；若此前 offline 则恢复 idle。"""
        with self._lock:
            w = self._workers.get(worker_id)
            if w is None:
                return False
            w.last_heartbeat = time.time()
            if w.status == WORKER_OFFLINE and w.current_job_id is None:
                w.status = WORKER_IDLE
            return True

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def list_workers(self) -> List[Dict[str, Any]]:
        """列出所有工作机（含状态/心跳/能力）。"""
        with self._lock:
            return [w.to_dict() for w in self._workers.values()]

    def get_worker(self, worker_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            w = self._workers.get(worker_id)
            return w.to_dict() if w else None

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            j = self._jobs.get(job_id)
            return j.to_dict() if j else None

    # ------------------------------------------------------------------
    # 选择 + 派发
    # ------------------------------------------------------------------

    def pick_worker(self, required_capabilities: Optional[List[str]] = None) -> Optional[WorkerAgent]:
        """挑选一台可派的 worker：idle + 未失联 + 能力满足（优先完全匹配）。

        返回 None 表示当前无可用 worker。
        """
        required = list(required_capabilities or [])
        with self._lock:
            now = time.time()
            candidates = [
                w for w in self._workers.values()
                if w.status == WORKER_IDLE
                and (now - w.last_heartbeat) <= self.heartbeat_timeout
            ]
            if not candidates:
                return None
            # 优先：能力集合包含 required 的；否则退化为任意 idle（能力不强制）
            exact = [w for w in candidates if set(required).issubset(set(w.capabilities))]
            pool = exact if exact else candidates
            # 稳定选择：按 id 排序，避免抖动
            pool.sort(key=lambda w: w.id)
            return pool[0]

    def submit(
        self,
        workflow: Dict[str, Any],
        required_capabilities: Optional[List[str]] = None,
        job_id: Optional[str] = None,
    ) -> DispatchJob:
        """提交一个工作流，自动挑选 worker 并派发。

        返回 DispatchJob：status 为 "dispatched"（已派发）或 "no_worker"（无可用机）。
        """
        jid = job_id or f"job_{uuid.uuid4().hex[:12]}"
        job = DispatchJob(
            job_id=jid,
            workflow=workflow,
            required_capabilities=list(required_capabilities or []),
        )
        with self._lock:
            self._jobs[jid] = job
            worker = self.pick_worker(job.required_capabilities)
            if worker is None:
                job.status = JOB_NO_WORKER
                return job
            worker.status = WORKER_BUSY
            worker.current_job_id = jid
            job.worker_id = worker.id
            job.status = JOB_DISPATCHED

        # 在锁外启动 worker（避免持锁时执行用户函数）
        worker.run(job, self)
        return job

    # ------------------------------------------------------------------
    # 回报（worker 执行完回调）
    # ------------------------------------------------------------------

    def report_result(self, job_id: str, success: bool, result: Dict[str, Any]) -> None:
        """worker 执行完成后回报结果（多线程安全）。"""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = JOB_DONE
            job.success = success
            job.result = result or {}
            worker = self._workers.get(job.worker_id) if job.worker_id else None
            if worker is not None:
                if worker.current_job_id == job_id:
                    worker.current_job_id = None
                # 仅当该 worker 没有别的在跑任务时回到 idle
                still_busy = any(
                    j.worker_id == worker.id and j.status in (JOB_DISPATCHED, JOB_RUNNING)
                    for j in self._jobs.values()
                )
                if not still_busy:
                    worker.status = WORKER_IDLE

    # ------------------------------------------------------------------
    # 心跳失联清理 + 可选 reaper 线程
    # ------------------------------------------------------------------

    def prune_stale(self) -> List[str]:
        """把超过 heartbeat_timeout 未心跳且非 busy 的 worker 标记为 offline。

        正在跑任务的 worker 不因心跳超时掉线（任务进行中）。
        返回被标记 offline 的 worker id 列表。
        """
        now = time.time()
        marked: List[str] = []
        with self._lock:
            for w in self._workers.values():
                if w.status == WORKER_OFFLINE:
                    continue
                if w.current_job_id is not None:
                    continue  # 执行中，保护
                if (now - w.last_heartbeat) > self.heartbeat_timeout:
                    w.status = WORKER_OFFLINE
                    marked.append(w.id)
        return marked

    def start_reaper(self, interval: float = 10.0) -> None:
        """启动后台心跳清理线程（部署期调用）。"""
        with self._lock:
            if self._reaper_running:
                return
            self._reaper_running = True
            self._reaper_interval = interval
        self._reaper = threading.Thread(target=self._reap_loop, daemon=True, name="dispatch-reaper")
        self._reaper.start()

    def stop_reaper(self) -> None:
        with self._lock:
            self._reaper_running = False

    def _reap_loop(self) -> None:
        while True:
            with self._lock:
                if not self._reaper_running:
                    break
                interval = self._reaper_interval
            self.prune_stale()
            time.sleep(interval)

    # ------------------------------------------------------------------
    # 测试辅助
    # ------------------------------------------------------------------

    def wait_for_job(self, job_id: str, timeout: float = 5.0) -> Optional[Dict[str, Any]]:
        """轮询直到任务进入终态（done）或超时。返回最终 job dict 或 None。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                j = self._jobs.get(job_id)
                st = j.status if j else None
            if st == JOB_DONE:
                return j.to_dict() if j else None
            time.sleep(0.01)
        return self.get_job(job_id)
