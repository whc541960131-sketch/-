"""F046 性能与稳定性测试。

覆盖：
  - Watchdog：poke 刷新 / stall 判定 / 后台线程回调
  - StabilityHook：内存控制（剥离超长 logs 重字段）/ stall 返回 abort / 检查点记录
  - resume_workflow：从最近良好检查点带 scope+node_outputs 续跑
  - 引擎集成：stability 钩子 stall→ABORTED；wait 节点可被 EmergencyStop 中断
  - StabilityGuard：一键打包 hook + watchdog
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from ai_shadowbot.stability import (
    Watchdog,
    StabilityHook,
    resume_workflow,
    StabilityGuard,
)
from ai_shadowbot.engine import Engine, NodeExecResult
from ai_shadowbot.executor import ExecResult
from ai_shadowbot.guardrails import EmergencyStop
from ai_shadowbot.workflow import Node, NodeType, Workflow
from ai_shadowbot.actions import Action
from ai_shadowbot.variables import VariableScope


# ---------------------------------------------------------------------------
# 测试夹具
# ---------------------------------------------------------------------------

def _permissive_guardrails():
    """鸭子类型放行护栏（默认 Guardrails 会拦截白名单外动作）。"""
    return SimpleNamespace(check=lambda a: SimpleNamespace(decision="allow", reason="ok"))


class FakeExecutor:
    """确定性假执行器：ok_action 成功；flaky_action 首次失败、之后成功；fail_action 总失败。"""
    def __init__(self):
        self.calls: dict = {}

    def execute(self, action: Action, dry_run: bool = False) -> ExecResult:
        t = action.type
        self.calls[t] = self.calls.get(t, 0) + 1
        if t == "fail_action":
            return ExecResult(action=action, performed=False, blocked=False, error="总是失败")
        if t == "flaky_action" and self.calls[t] == 1:
            return ExecResult(action=action, performed=False, blocked=False, error="首次失败")
        return ExecResult(action=action, performed=True, blocked=False, summary=f"ok {t}")


def _make_engine(stability=None, emergency_stop=None) -> Engine:
    return Engine(
        executor=FakeExecutor(),
        guardrails=_permissive_guardrails(),
        dry_run=True,
        emergency_stop=emergency_stop,
        stability=stability,
    )


def _wf_simple() -> Workflow:
    return Workflow(
        id="wf1", name="t",
        nodes=[
            Node(id="start", type=NodeType.start, next="a1"),
            Node(id="a1", type=NodeType.atomic, params={"atomic_action": "ok_action"}, next="end"),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


def _wf_flaky() -> Workflow:
    return Workflow(
        id="wfF", name="f",
        nodes=[
            Node(id="start", type=NodeType.start, next="a1"),
            Node(id="a1", type=NodeType.atomic, params={"atomic_action": "ok_action"}, next="a2"),
            Node(id="a2", type=NodeType.atomic, params={"atomic_action": "flaky_action"}, next="end"),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


def _wf_var() -> Workflow:
    return Workflow(
        id="wfV", name="v",
        nodes=[
            Node(id="start", type=NodeType.start, next="a1"),
            Node(id="a1", type=NodeType.atomic, params={"atomic_action": "ok_action"},
                 output_variable="v1", next="a2"),
            Node(id="a2", type=NodeType.atomic, params={"atomic_action": "ok_action"}, next="end"),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


# ---------------------------------------------------------------------------
# Watchdog
# ---------------------------------------------------------------------------

def test_watchdog_poke_refreshes():
    wd = Watchdog(stall_timeout=1.0)
    assert not wd.is_stalled()
    wd.force_stalled()
    assert wd.is_stalled()
    wd.poke()
    assert not wd.is_stalled()


def test_watchdog_background_thread_triggers_callback():
    flag = threading.Event()
    wd = Watchdog(stall_timeout=1.0, poll_interval=0.05)
    wd.force_stalled()
    wd.start(on_stall=lambda: flag.set())
    assert flag.wait(timeout=2.0)
    wd.stop()


# ---------------------------------------------------------------------------
# StabilityHook —— 内存控制
# ---------------------------------------------------------------------------

def test_stability_hook_trims_old_logs():
    hook = StabilityHook(max_logs=1000)
    logs = [
        NodeExecResult(
            node_id=f"n{i}", node_type="atomic", status="SUCCESS",
            variables_snapshot={"x": i},
            action_result=ExecResult(action=Action(type="a"), performed=True),
        )
        for i in range(2500)
    ]
    hook.before_node(Node(id="cur", type=NodeType.atomic), None, logs)
    # 不删除条目（保留最终状态判定）
    assert len(logs) == 2500
    # 旧条目重字段被剥离
    for e in logs[:1500]:
        assert e.variables_snapshot is None
        assert e.action_result is None
    # 最近 max_logs 条保留
    for e in logs[-1000:]:
        assert e.variables_snapshot is not None
        assert e.action_result is not None


def test_stability_hook_stall_returns_abort():
    wd = Watchdog(stall_timeout=1.0)
    wd.force_stalled()
    hook = StabilityHook(watchdog=wd)
    assert hook.before_node(Node(id="n", type=NodeType.atomic), None, []) == "abort"
    # 非 stall 时不过问
    wd2 = Watchdog()
    hook2 = StabilityHook(watchdog=wd2)
    assert hook2.before_node(Node(id="n", type=NodeType.atomic), None, []) is None


# ---------------------------------------------------------------------------
# StabilityHook —— 检查点 + 续跑
# ---------------------------------------------------------------------------

def test_stability_hook_records_checkpoints():
    hook = StabilityHook()
    engine = _make_engine(stability=hook)
    result = engine.dry_run(_wf_simple())
    assert result.success
    ids = [cp.node_id for cp in hook.checkpoints]
    assert "start" in ids
    assert "a1" in ids
    assert "end" not in ids  # end 不作为续跑锚点
    assert hook.last_checkpoint is not None
    assert hook.last_checkpoint.node_id == "a1"


def test_resume_from_flaky_checkpoint():
    hook = StabilityHook()
    engine = _make_engine(stability=hook)
    r1 = engine.dry_run(_wf_flaky())
    assert not r1.success  # a2 首次失败
    cp = hook.last_checkpoint
    assert cp is not None and cp.node_id == "a1"
    r2 = resume_workflow(engine, _wf_flaky(), cp, dry_run=True)
    assert r2.success
    assert r2.final_state == "SUCCESS"


def test_resume_restores_variables():
    hook = StabilityHook()
    engine = _make_engine(stability=hook)
    r1 = engine.dry_run(_wf_var())
    assert r1.success
    cp = hook.last_checkpoint
    assert cp is not None
    assert "v1" in cp.variables_snapshot
    r2 = resume_workflow(engine, _wf_var(), cp, dry_run=True)
    assert r2.success
    assert r2.final_variables.get("v1") is not None


# ---------------------------------------------------------------------------
# 引擎集成
# ---------------------------------------------------------------------------

def test_engine_stability_abort_via_hook():
    wd = Watchdog(stall_timeout=1.0)
    wd.force_stalled()
    hook = StabilityHook(watchdog=wd)
    engine = _make_engine(stability=hook)
    result = engine.dry_run(_wf_simple())
    assert not result.success
    assert result.final_state == "ABORTED"
    assert any(log.status == "ABORTED" for log in result.node_logs)


def test_wait_node_interruptible_by_emergency_stop():
    es = EmergencyStop()
    es.trigger()
    engine = _make_engine(emergency_stop=es)
    scope = VariableScope(declarations={})
    node = Node(id="w", type=NodeType.wait, params={"seconds": 5}, next="end")
    res = engine._execute_wait(node, False, scope, time.time())
    assert res.status == "ABORTED"


def test_stability_guard_wires_hook_and_watchdog():
    engine = _make_engine()
    es = EmergencyStop()
    guard = StabilityGuard(engine, stall_timeout=2.0, max_logs=500, emergency_stop=es)
    assert engine._stability is guard.hook
    guard.start()
    engine.dry_run(_wf_simple())
    guard.stop()
    assert guard.last_checkpoint is not None
