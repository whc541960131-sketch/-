"""F046: 性能与稳定性 —— 看门狗 / 异常恢复 / 长流程内存控制。

设计（遵循既有"注入式钩子"铁律，零侵入引擎默认行为）：
  - Watchdog：后台线程监控节点间活跃度；stall 时通过回调（默认触发 EmergencyStop）介入
  - StabilityHook：注入 Engine._traverse 的可选钩子（仿 F034 debugger 的 before_node/after_node
      鸭子类型），负责
      1) 每节点 before_node：看门狗 poke；stall 时返回 "abort" 中断遍历（节点间卡死保护）
      2) 内存控制：logs 超 max_logs 时剥离旧条目的重字段（variables_snapshot / action_result）
      3) 每节点 after_node：SUCCESS 节点落检查点（供异常恢复续跑）
  - resume_workflow(engine, workflow, checkpoint, dry_run)：从最近良好检查点带 scope + node_outputs 续跑
  - StabilityGuard：把 Watchdog + StabilityHook + 后台监控线程打包成可一键启停的守卫

线程安全：Watchdog 用 threading.Lock；StabilityHook.checkpoints 用 deque(maxlen) 自然有界。
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, List, Optional

from ai_shadowbot.engine import Engine, ExecutionResult, NodeExecResult
from ai_shadowbot.guardrails import EmergencyStop
from ai_shadowbot.workflow import NodeType


# ---------------------------------------------------------------------------
# 看门狗
# ---------------------------------------------------------------------------

class Watchdog:
    """监控执行线程的节点间活跃度。

    引擎每个节点执行前调用 poke() 刷新"最后活跃时间"；后台线程周期性检查，
    若超过 stall_timeout 无活跃（说明卡在节点内或节点间），触发 on_stall 回调。
    """

    def __init__(self, stall_timeout: float = 30.0, poll_interval: float = 1.0):
        self.stall_timeout = float(stall_timeout)
        self.poll_interval = float(poll_interval)
        self._lock = threading.Lock()
        self._last_progress = time.time()
        self._stopped = False
        self._thread: Optional[threading.Thread] = None
        self._on_stall: Optional[Callable[[], None]] = None

    def poke(self) -> None:
        """刷新最后活跃时间（由引擎每节点调用）。"""
        with self._lock:
            self._last_progress = time.time()

    def is_stalled(self) -> bool:
        """当前是否已超时无活跃。"""
        with self._lock:
            if self._stopped:
                return False
            return (time.time() - self._last_progress) > self.stall_timeout

    def force_stalled(self) -> None:
        """测试用：把最后活跃时间拨到很久以前，使 is_stalled() 立刻为真。"""
        with self._lock:
            self._last_progress = time.time() - self.stall_timeout - 1.0

    def _monitor_loop(self) -> None:
        while True:
            with self._lock:
                if self._stopped:
                    return
            if self.is_stalled():
                cb = self._on_stall
                if cb is not None:
                    try:
                        cb()
                    except Exception:
                        pass
                # 触发后保持 stopped，避免反复回调
                with self._lock:
                    self._stopped = True
                return
            time.sleep(self.poll_interval)

    def start(self, on_stall: Callable[[], None]) -> None:
        """启动后台监控线程。on_stall 在检测到 stall 时调用一次。"""
        self._on_stall = on_stall
        with self._lock:
            self._stopped = False
            self._last_progress = time.time()
        self._thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """停止监控线程。"""
        with self._lock:
            self._stopped = True


# ---------------------------------------------------------------------------
# 检查点（异常恢复）
# ---------------------------------------------------------------------------

@dataclass
class Checkpoint:
    """某个 SUCCESS 节点执行完成后的良好状态快照（供续跑锚点）。"""
    node_id: str
    variables_snapshot: Dict[str, Any]
    node_outputs_snapshot: Dict[str, Any]


# ---------------------------------------------------------------------------
# 稳定性钩子（注入 Engine）
# ---------------------------------------------------------------------------

class StabilityHook:
    """注入 Engine._traverse 的可选钩子（鸭子类型，仿 F034 debugger）。

    职责：
      - before_node(node, scope, logs)：看门狗 poke；若 stall 返回 "abort" 中断遍历；
        内存控制——logs 超 max_logs 时剥离旧条目的重字段（不删除条目，保留最终状态判定）
      - after_node(node, result, scope, logs, node_outputs)：SUCCESS 节点落检查点
    """

    def __init__(
        self,
        watchdog: Optional[Watchdog] = None,
        max_logs: int = 1000,
        checkpoint_store: Optional[Deque[Checkpoint]] = None,
    ):
        self.watchdog = watchdog
        self.max_logs = int(max_logs)
        self.checkpoints: Deque[Checkpoint] = (
            checkpoint_store if checkpoint_store is not None else deque(maxlen=32)
        )
        self.last_checkpoint: Optional[Checkpoint] = None

    # -- 引擎调用（鸭子类型） --
    def before_node(
        self, node: Any, scope: Any, logs: List[NodeExecResult],
    ) -> Optional[str]:
        # 注意：进度刷新（poke）放在 after_node（节点完成才记进度），此处只判定 stall
        if self.watchdog is not None and self.watchdog.is_stalled():
            return "abort"
        self._trim_logs(logs)
        return None

    def after_node(
        self,
        node: Any,
        result: NodeExecResult,
        scope: Any,
        logs: List[NodeExecResult],
        node_outputs: Dict[str, Any],
    ) -> None:
        # 节点完成 → 刷新看门狗进度（卡在节点内时不会触发，后台线程据此判定 stall）
        if self.watchdog is not None:
            self.watchdog.poke()
        # end 节点无需作为续跑锚点；仅 SUCCESS 且非 end 落检查点
        if result.status == "SUCCESS" and node.type != NodeType.end:
            cp = Checkpoint(
                node_id=node.id,
                variables_snapshot=scope.snapshot(),
                node_outputs_snapshot=dict(node_outputs),
            )
            self.checkpoints.append(cp)
            self.last_checkpoint = cp

    # -- 内存控制 --
    def _trim_logs(self, logs: List[NodeExecResult]) -> None:
        if self.max_logs and len(logs) > self.max_logs:
            for entry in logs[: len(logs) - self.max_logs]:
                if entry.variables_snapshot is not None:
                    entry.variables_snapshot = None
                if entry.action_result is not None:
                    entry.action_result = None


# ---------------------------------------------------------------------------
# 异常恢复：从检查点续跑
# ---------------------------------------------------------------------------

def resume_workflow(
    engine: Engine,
    workflow: Any,
    checkpoint: Checkpoint,
    dry_run: bool = True,
) -> ExecutionResult:
    """从最近良好检查点续跑工作流。

    还原 scope（变量）与 node_outputs，然后从 checkpoint 节点重新进入 _traverse。
    适用于首跑因某节点失败/中断后，修复后从"最后一个成功节点"接力而非全盘重来。
    """
    from ai_shadowbot.variables import VariableScope

    scope = VariableScope(
        declarations=getattr(workflow, "variables", None) or {},
        workflow_id=workflow.id,
    )
    # 还原变量（跳过内建前缀，type_check=False 以兼容快照值）
    for name, val in (checkpoint.variables_snapshot or {}).items():
        if name.startswith("workflow.") or name.startswith("last_"):
            continue
        try:
            scope.set(name, val, type_check=False)
        except Exception:
            pass

    engine._node_outputs = dict(checkpoint.node_outputs_snapshot or {})
    engine._workflow = workflow
    engine._node_map = {n.id: n for n in workflow.nodes}
    engine._error_handler.reset_all()

    started_at = time.time()
    logs = engine._traverse(checkpoint.node_id, dry_run, scope)
    finished_at = time.time()
    final_state = engine._determine_final_state(logs)
    return ExecutionResult(
        success=final_state == "SUCCESS",
        node_logs=logs,
        final_state=final_state,
        final_variables=scope.snapshot(),
        started_at=started_at,
        finished_at=finished_at,
        total_duration=finished_at - started_at,
    )


# ---------------------------------------------------------------------------
# 一键守卫（打包 watchdog + hook + 后台线程）
# ---------------------------------------------------------------------------

class StabilityGuard:
    """把看门狗、钩子、后台监控线程打包成可一键启停的守卫。

    用法：
        guard = StabilityGuard(engine, stall_timeout=30.0, max_logs=1000)
        guard.start()                # 启动看门狗后台线程（stall 时触发 engine.emergency_stop）
        result = engine.dry_run(wf)  # 正常运行，钩子自动生效
        guard.stop()
        # 异常恢复：
        if not result.success and guard.last_checkpoint:
            result2 = resume_workflow(engine, wf, guard.last_checkpoint)
    """

    def __init__(
        self,
        engine: Engine,
        stall_timeout: float = 30.0,
        max_logs: int = 1000,
        emergency_stop: Optional[EmergencyStop] = None,
    ):
        self.engine = engine
        self.watchdog = Watchdog(stall_timeout=stall_timeout)
        self.hook = StabilityHook(watchdog=self.watchdog, max_logs=max_logs)
        self._emergency_stop = emergency_stop
        # 挂到引擎（与 debugger 独立，不互相干扰）
        engine._stability = self.hook  # type: ignore[attr-defined]

    def start(self) -> None:
        """启动看门狗后台线程；stall 时触发 engine 的 EmergencyStop（若有）。"""
        def _on_stall() -> None:
            es = self._emergency_stop or getattr(self.engine, "emergency_stop", None)
            if es is not None:
                es.trigger()
        self.watchdog.start(_on_stall)

    def stop(self) -> None:
        self.watchdog.stop()

    @property
    def last_checkpoint(self) -> Optional[Checkpoint]:
        return self.hook.last_checkpoint
