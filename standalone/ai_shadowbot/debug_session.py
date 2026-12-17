"""F034 调试器（后端半）—— 受控执行会话。

提供在 Engine 逐步执行过程中「暂停 / 单步 / 恢复 / 中止」的能力，并把
当前节点、变量快照、步日志实时暴露给观察者（HTTP 轮询 或 F042 风格的
WebSocket 直播）。

设计铁律（与 F038–F042 一致）：
- 对 Engine 零侵入：Engine 已在 _traverse 每节点执行前/后调用
  debugger.before_node / debugger.after_node（鸭子类型，默认 None）。
- 纯后端、可单测：DebugController 用 threading.Condition 做线程安全阻塞，
  不依赖任何前端/网络；DebugSession 在后台线程跑引擎，控制器挂在同一引擎上。
- 画布高亮（前端半）不在本任务范围，留待产品化阶段。

控制语义：
- 正常（run）模式：before_node 立即返回，不阻塞，跑到结束。
- 暂停（paused）模式：每个 before_node 阻塞，直到收到 step/resume/abort。
- 单步（step）：在 paused 下放行恰好一个节点，随后自动回到 paused。
- 恢复（resume）：切到 run，跑到结束。
- 中止（abort）：立即中断遍历（当前/下一节点 before_node 返回 "abort"）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional

# 调试指令（外部 -> 控制器）
DEBUG_STEP = "step"
DEBUG_RESUME = "resume"
DEBUG_PAUSE = "pause"
DEBUG_ABORT = "abort"

# 会话状态
DEBUG_STATUS_CREATED = "created"
DEBUG_STATUS_RUNNING = "running"
DEBUG_STATUS_PAUSED = "paused"
DEBUG_STATUS_COMPLETED = "completed"
DEBUG_STATUS_ABORTED = "aborted"
DEBUG_STATUS_FAILED = "failed"


def _serialize_node_log(result: Any) -> Dict[str, Any]:
    """把 NodeExecResult 转成可 JSON 化的字典。"""
    return {
        "node_id": getattr(result, "node_id", None),
        "node_type": getattr(result, "node_type", None),
        "status": getattr(result, "status", None),
        "error": getattr(result, "error", None),
        "output": getattr(result, "output", None),
        "variables_snapshot": getattr(result, "variables_snapshot", None),
    }


class DebugController:
    """线程安全的受控执行控制器，挂在 Engine._traverse 的钩子上。

    引擎线程调用 before_node/after_node；外部线程（HTTP/WS 处理器）调用
    step/resume/pause/abort。所有状态变更都在 self._lock 保护下，阻塞用
    self._cond（绑定在 self._lock 上的 Condition）。
    """

    def __init__(self, start_paused: bool = True,
                 breakpoints: Optional[Iterable[str]] = None,
                 step_mode: bool = False):
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._mode = DEBUG_STATUS_PAUSED if start_paused else DEBUG_STATUS_RUNNING
        self._step_pending = False
        self._finished = False
        self._parked = False  # 引擎线程是否已阻塞在 before_node 等待指令
        self._current_node_id: Optional[str] = None
        self._current_node_type: Optional[str] = None
        self._current_variables: Dict[str, Any] = {}
        self._step_count: int = 0
        self._step_logs: List[Any] = []
        self._final_result: Optional[Any] = None
        # GW2.1: 断点集合 + 单步模式（命中即自动暂停，无需 start_paused）
        self._breakpoints: set = set(breakpoints or [])
        self._step_mode: bool = step_mode
        # 状态变更订阅（用于 WS 推送），回调签名 (state_dict) -> None
        self._subscribers: List[Callable[[Dict[str, Any]], None]] = []

    def set_breakpoints(self, breakpoints: Iterable[str]) -> None:
        with self._lock:
            self._breakpoints = set(breakpoints or [])

    def set_step_mode(self, step_mode: bool) -> None:
        with self._lock:
            self._step_mode = bool(step_mode)

    # -- 引擎侧钩子（在引擎线程调用） --------------------------------------
    def before_node(self, node: Any, scope: Any, logs: List[Any]) -> str:
        with self._lock:
            self._current_node_id = getattr(node, "id", None)
            ntype = getattr(node, "type", None)
            self._current_node_type = (
                getattr(ntype, "value", str(ntype)) if ntype is not None else None
            )
            try:
                self._current_variables = scope.snapshot() if hasattr(scope, "snapshot") else {}
            except Exception:
                self._current_variables = {}
            self._step_count = len(logs)
            self._notify()

            if self._finished or self._mode == DEBUG_STATUS_ABORTED:
                return DEBUG_ABORT
            # GW2.1: 运行中命中「断点」或开启「单步模式」→ 自动暂停等外部指令
            if self._mode == DEBUG_STATUS_RUNNING:
                node_id = getattr(node, "id", None)
                if self._step_mode or (node_id in self._breakpoints):
                    self._mode = DEBUG_STATUS_PAUSED
                else:
                    self._busy_enter()
                    return DEBUG_RESUME  # 非中止，继续
            # paused 模式
            if self._step_pending:
                self._step_pending = False
                self._busy_enter()
                return DEBUG_STEP
            # 阻塞等待外部指令
            self._parked = True
            self._notify()
            while (
                self._mode == DEBUG_STATUS_PAUSED
                and not self._step_pending
                and not self._finished
            ):
                self._cond.wait(timeout=0.5)
            self._parked = False
            if self._finished or self._mode == DEBUG_STATUS_ABORTED:
                return DEBUG_ABORT
            if self._step_pending:
                self._step_pending = False
                self._busy_enter()
                return DEBUG_STEP
            # mode 已被切到 running（resume）
            self._busy_enter()
            return DEBUG_RESUME

    def after_node(self, node: Any, result: Any, scope: Any, logs: List[Any]) -> None:
        with self._lock:
            self._step_logs.append(result)
            self._step_count = len(logs)
            self._notify()

    def finish(self, result: Any) -> None:
        with self._lock:
            self._finished = True
            self._final_result = result
            if getattr(result, "final_state", None) == "ABORTED":
                self._mode = DEBUG_STATUS_ABORTED
            self._parked = False
            self._cond.notify_all()
            self._notify()

    def _busy_enter(self) -> None:
        # 标记引擎线程未阻塞（正在执行节点）
        self._parked = False

    # -- 外部指令（在 HTTP/WS 线程调用） ----------------------------------
    def step(self) -> None:
        with self._lock:
            if self._finished:
                return
            self._step_pending = True
            self._cond.notify_all()

    def resume(self) -> None:
        with self._lock:
            if self._finished:
                return
            self._mode = DEBUG_STATUS_RUNNING
            self._step_pending = False
            self._cond.notify_all()

    def pause(self) -> None:
        with self._lock:
            if self._finished:
                return
            self._mode = DEBUG_STATUS_PAUSED

    def abort(self) -> None:
        with self._lock:
            self._mode = DEBUG_STATUS_ABORTED
            self._cond.notify_all()

    # -- 查询 / 订阅 -------------------------------------------------------
    def wait_for_parked(self, timeout: float = 5.0, min_step_count: int = 0) -> bool:
        """阻塞直到引擎线程停在 before_node 等待指令（且已执行 >= min_step_count 步），或执行结束。

        用于测试/Driver 在 step/resume 之后等待引擎真正停到下一个断点。
        min_step_count 用来消除竞态：step() 后调用 wait_for_parked(min_step_count=N)
        可确保等到"已前进过第 N 个节点"的暂停点，而非尚未被消费的旧暂停点。
        """
        with self._lock:
            deadline = time.time() + timeout
            while True:
                if self._finished:
                    return True
                if self._parked and self._step_count >= min_step_count:
                    return True
                remaining = deadline - time.time()
                if remaining <= 0:
                    return self._finished
                self._cond.wait(timeout=min(remaining, 0.2))

    def is_finished(self) -> bool:
        with self._lock:
            return self._finished

    def subscribe(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            self._subscribers.append(cb)

    def _notify(self) -> None:
        # 必须在持锁状态下调用
        state = self.state()
        for cb in self._subscribers:
            try:
                cb(state)
            except Exception:
                pass

    def state(self) -> Dict[str, Any]:
        with self._lock:
            if self._finished and self._final_result is not None:
                fs = getattr(self._final_result, "final_state", None)
                success = getattr(self._final_result, "success", None)
                if fs == "ABORTED":
                    status = DEBUG_STATUS_ABORTED
                elif fs == "FAILED" or success is False:
                    status = DEBUG_STATUS_FAILED
                else:
                    status = DEBUG_STATUS_COMPLETED
            elif self._mode == DEBUG_STATUS_RUNNING:
                status = DEBUG_STATUS_RUNNING
            elif self._mode == DEBUG_STATUS_ABORTED:
                status = DEBUG_STATUS_ABORTED
            elif self._mode == DEBUG_STATUS_PAUSED:
                status = DEBUG_STATUS_PAUSED
            else:
                status = DEBUG_STATUS_CREATED
            return {
                "status": status,
                "current_node_id": self._current_node_id,
                "current_node_type": self._current_node_type,
                "step_count": self._step_count,
                "variables": dict(self._current_variables),
                "step_logs": [_serialize_node_log(l) for l in self._step_logs],
                "final_state": getattr(self._final_result, "final_state", None)
                if self._final_result
                else None,
                "success": getattr(self._final_result, "success", None)
                if self._final_result
                else None,
            }


@dataclass
class DebugSession:
    """一次受控调试会话：后台线程跑引擎，控制器挂在同一引擎。"""

    debug_id: str
    workflow: Any
    engine_factory: Callable[[], Any]
    mode: str = "dry_run"
    start_paused: bool = True
    breakpoints: Optional[Iterable[str]] = None
    step_mode: bool = False
    controller: DebugController = field(init=False)
    _thread: Optional[threading.Thread] = field(init=False, default=None)

    def __post_init__(self) -> None:
        self.controller = DebugController(
            start_paused=self.start_paused,
            breakpoints=self.breakpoints,
            step_mode=self.step_mode,
        )

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        engine = self.engine_factory()
        engine._debugger = self.controller
        if self.mode == "real":
            result = engine.execute(self.workflow)
        else:
            result = engine.dry_run(self.workflow)
        self.controller.finish(result)

    # 指令透传
    def step(self) -> None:
        self.controller.step()

    def resume(self) -> None:
        self.controller.resume()

    def pause(self) -> None:
        self.controller.pause()

    def abort(self) -> None:
        self.controller.abort()

    def state(self) -> Dict[str, Any]:
        return self.controller.state()

    def wait_for_parked(self, timeout: float = 5.0, min_step_count: int = 0) -> bool:
        return self.controller.wait_for_parked(timeout, min_step_count=min_step_count)

    def join(self, timeout: Optional[float] = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


class DebugSessionManager:
    """线程安全的调试会话注册表。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: Dict[str, DebugSession] = {}

    def create(
        self,
        debug_id: str,
        workflow: Any,
        engine_factory: Callable[[], Any],
        mode: str = "dry_run",
        start_paused: bool = True,
        breakpoints: Optional[Iterable[str]] = None,
        step_mode: bool = False,
    ) -> DebugSession:
        with self._lock:
            sess = DebugSession(
                debug_id=debug_id,
                workflow=workflow,
                engine_factory=engine_factory,
                mode=mode,
                start_paused=start_paused,
                breakpoints=breakpoints,
                step_mode=step_mode,
            )
            self._sessions[debug_id] = sess
            return sess

    def get(self, debug_id: str) -> Optional[DebugSession]:
        with self._lock:
            return self._sessions.get(debug_id)

    def remove(self, debug_id: str) -> None:
        with self._lock:
            self._sessions.pop(debug_id, None)

    def list_ids(self) -> List[str]:
        with self._lock:
            return list(self._sessions.keys())
