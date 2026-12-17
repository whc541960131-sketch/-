"""F034 调试器（后端半）—— 单元测试。

覆盖：
  1. DebugController 在 paused 模式下逐步放行、resume 跑完、abort 中断。
  2. DebugSession 后台线程跑引擎 + 控制器受控：单步穿过 start→atomic→end。
  3. 状态快照：当前节点 / 变量 / 步日志 / 最终状态 正确。
  4. DebugSessionManager 注册表。
"""
from __future__ import annotations

import threading
import time

from ai_shadowbot.workflow import Node, NodeType, Variable, VariableType, Workflow
from ai_shadowbot.engine import Engine, ExecutionResult
from ai_shadowbot.executor import ExecResult, Executor, Action
from ai_shadowbot.guardrails import ALLOW, Guardrails, GuardResult
from ai_shadowbot.debug_session import (
    DebugController,
    DebugSession,
    DebugSessionManager,
    DEBUG_STATUS_PAUSED,
    DEBUG_STATUS_COMPLETED,
    DEBUG_STATUS_ABORTED,
    DEBUG_STATUS_RUNNING,
)


# ---------------------------------------------------------------------------
# 夹具：放行护栏 + 假执行器 + 三节点工作流
# ---------------------------------------------------------------------------

class PermissiveGuardrails(Guardrails):
    def check(self, action: Action) -> GuardResult:  # type: ignore[override]
        return GuardResult(ALLOW, "ok", action=action)


class FakeExecutor(Executor):
    def execute(self, action: Action, dry_run=None) -> ExecResult:
        return ExecResult(action=action, performed=True, data={"ok": True}, summary="ok")


def _make_engine() -> Engine:
    gr = PermissiveGuardrails(strategy="single")
    ex = FakeExecutor(guardrails=gr, dry_run=True)
    return Engine(executor=ex, guardrails=gr)


def _wf() -> Workflow:
    return Workflow(
        id="wf1",
        name="debug-demo",
        nodes=[
            Node(id="start", type=NodeType.start, next="a1"),
            Node(id="a1", type=NodeType.atomic,
                 params={"atomic_action": "my_action", "x": 1}, next="end"),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


# ---------------------------------------------------------------------------
# 1. DebugController 直接驱动（用脚本化 before/after 调用模拟引擎）
# ---------------------------------------------------------------------------

def test_controller_paused_blocks_until_step():
    c = DebugController(start_paused=True)
    assert c.state()["status"] == DEBUG_STATUS_PAUSED
    # 模拟引擎线程在节点 a 处 parked
    evt = threading.Event()

    def engine_thread():
        # 第一次 before_node 应阻塞直到 step
        cmd = c.before_node(_FakeNode("a"), _FakeScope(), [])
        assert cmd == "step"
        c.after_node(_FakeNode("a"), _FakeResult("a"), _FakeScope(), [object()])
        # 第二次 before_node 仍应阻塞（单步只放行一个）
        cmd2 = c.before_node(_FakeNode("b"), _FakeScope(), [object()])
        assert cmd2 == "step"
        c.finish(_fake_result(final="SUCCESS", success=True))

    t = threading.Thread(target=engine_thread)
    t.start()
    # 等待引擎 parked 在第一个节点
    assert c.wait_for_parked(timeout=3)
    assert c.state()["current_node_id"] == "a"
    # 单步：放行 a
    c.step()
    time.sleep(0.05)
    assert c.state()["current_node_id"] == "b"
    # 再单步：放行 b（之后 finish）
    c.step()
    t.join(timeout=3)
    assert c.state()["status"] == DEBUG_STATUS_COMPLETED


def test_controller_resume_runs_to_end():
    c = DebugController(start_paused=True)
    states = []

    def engine_thread():
        for nid in ("a", "b", "c"):
            cmd = c.before_node(_FakeNode(nid), _FakeScope(), [])
            assert cmd in ("step", "continue", "resume")
            c.after_node(_FakeNode(nid), _FakeResult(nid), _FakeScope(), [object()])
        c.finish(_fake_result(final="SUCCESS", success=True))

    t = threading.Thread(target=engine_thread)
    t.start()
    assert c.wait_for_parked(timeout=3)
    c.resume()  # 不再阻塞，一路跑到 finish
    t.join(timeout=3)
    assert c.state()["status"] == DEBUG_STATUS_COMPLETED
    assert len(c.state()["step_logs"]) == 3


def test_controller_abort_midway():
    c = DebugController(start_paused=True)

    def engine_thread():
        c.before_node(_FakeNode("a"), _FakeScope(), [])
        c.after_node(_FakeNode("a"), _FakeResult("a"), _FakeScope(), [object()])
        # 第二个节点前被 abort
        cmd = c.before_node(_FakeNode("b"), _FakeScope(), [object()])
        assert cmd == "abort"
        c.finish(_fake_result(final="ABORTED", success=False))

    t = threading.Thread(target=engine_thread)
    t.start()
    assert c.wait_for_parked(timeout=3)
    c.step()
    time.sleep(0.05)
    c.abort()
    t.join(timeout=3)
    assert c.state()["status"] == DEBUG_STATUS_ABORTED


# ---------------------------------------------------------------------------
# 2. DebugSession 端到端（后台线程跑真实引擎）
# ---------------------------------------------------------------------------

def test_session_step_through():
    sess = DebugSession(
        debug_id="d1", workflow=_wf(),
        engine_factory=_make_engine, start_paused=True,
    )
    sess.start()
    assert sess.wait_for_parked(timeout=3)
    st = sess.state()
    assert st["status"] == DEBUG_STATUS_PAUSED
    assert st["current_node_id"] == "start"

    sess.step()
    assert sess.wait_for_parked(timeout=3, min_step_count=1)
    st = sess.state()
    assert st["current_node_id"] == "a1"
    assert st["step_count"] == 1

    sess.step()
    assert sess.wait_for_parked(timeout=3, min_step_count=2)
    st = sess.state()
    assert st["current_node_id"] == "end"
    assert st["step_count"] == 2

    sess.step()
    assert sess.wait_for_parked(timeout=3, min_step_count=3)
    st = sess.state()
    assert st["status"] == DEBUG_STATUS_COMPLETED
    assert st["success"] is True
    assert len(st["step_logs"]) == 3


def test_session_resume_after_one_step():
    sess = DebugSession(
        debug_id="d2", workflow=_wf(),
        engine_factory=_make_engine, start_paused=True,
    )
    sess.start()
    assert sess.wait_for_parked(timeout=3)
    sess.step()  # 跑 start
    assert sess.wait_for_parked(timeout=3, min_step_count=1)
    assert sess.state()["current_node_id"] == "a1"
    sess.resume()  # 跑完 a1 + end
    sess.join(timeout=3)
    st = sess.state()
    assert st["status"] == DEBUG_STATUS_COMPLETED
    assert len(st["step_logs"]) == 3


def test_session_abort():
    sess = DebugSession(
        debug_id="d3", workflow=_wf(),
        engine_factory=_make_engine, start_paused=True,
    )
    sess.start()
    assert sess.wait_for_parked(timeout=3)
    sess.step()  # 跑 start
    assert sess.wait_for_parked(timeout=3, min_step_count=1)
    assert sess.state()["current_node_id"] == "a1"
    sess.abort()
    sess.join(timeout=3)
    st = sess.state()
    assert st["status"] == DEBUG_STATUS_ABORTED


def test_session_run_mode_no_pause():
    sess = DebugSession(
        debug_id="d4", workflow=_wf(),
        engine_factory=_make_engine, start_paused=False,
    )
    sess.start()
    sess.join(timeout=3)
    st = sess.state()
    assert st["status"] == DEBUG_STATUS_COMPLETED
    assert len(st["step_logs"]) == 3


def test_session_variables_and_current_node_exposed():
    wf = Workflow(
        id="wfv", name="v",
        nodes=[
            Node(id="start", type=NodeType.start, next="a1"),
            Node(id="a1", type=NodeType.atomic,
                 params={"atomic_action": "my_action"}, next="end"),
            Node(id="end", type=NodeType.end),
        ],
        variables={"counter": Variable(type=VariableType.int_type, default=7)},
    )
    sess = DebugSession(
        debug_id="d5", workflow=wf,
        engine_factory=_make_engine, start_paused=True,
    )
    sess.start()
    assert sess.wait_for_parked(timeout=3)
    # 首节点（start）已 parked，变量快照应包含声明变量
    st = sess.state()
    assert st["variables"].get("counter") == 7 or "counter" in st["variables"]


# ---------------------------------------------------------------------------
# 3. DebugSessionManager
# ---------------------------------------------------------------------------

def test_manager_registry():
    mgr = DebugSessionManager()
    sess = mgr.create("x1", _wf(), _make_engine, start_paused=False)
    sess.start()
    assert mgr.get("x1") is sess
    assert "x1" in mgr.list_ids()
    mgr.remove("x1")
    assert mgr.get("x1") is None


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------

class _FakeNode:
    def __init__(self, nid):
        self.id = nid
        self.type = "atomic"

    def snapshot(self):
        return {}


class _FakeScope:
    def snapshot(self):
        return {"counter": 7}


class _FakeResult:
    def __init__(self, nid):
        self.node_id = nid
        self.node_type = "atomic"
        self.status = "SUCCESS"
        self.error = None
        self.output = None
        self.variables_snapshot = {}


def _fake_result(final: str, success: bool) -> ExecutionResult:
    return ExecutionResult(
        success=success, node_logs=[], final_state=final,
        final_variables={}, started_at=0.0, finished_at=0.0, total_duration=0.0,
    )
