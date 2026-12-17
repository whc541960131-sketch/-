"""F028 窗口管理动作单测。

覆盖：激活/最小化/最大化/关闭/枚举/等待窗口；dry_run 用 F025 mock 树
（记事本 + 计算器）验证，绝不 import pywinauto；模糊匹配、越界/缺失
窗口拦截、数据流注册、类型进白名单。
"""
import pytest

from ai_shadowbot.guardrails import Guardrails
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.workflow import Workflow, Node, NodeType
from ai_shadowbot.actions import ALLOWED_ACTION_TYPES

WINDOW_TYPES = [
    "ui_activate_window", "ui_minimize_window", "ui_maximize_window",
    "ui_close_window", "ui_list_windows", "ui_wait_window",
]


def _make_engine() -> Engine:
    g = Guardrails(strategy="skip")
    e = Executor(guardrails=g, dry_run=True)
    return Engine(executor=e, guardrails=g, dry_run=True)


def _wf(action_type: str, params: dict, node_id: str = "win1") -> Workflow:
    return Workflow(
        id="wf", name="t",
        nodes=[
            Node(id="start", type=NodeType.start, next=node_id),
            Node(id=node_id, type=NodeType.atomic, next="end",
                  params={"atomic_action": action_type, **params}),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


def _node(res, nid: str = "win1"):
    return [n for n in res.node_logs if n.node_id == nid][0]


# ---------------------------------------------------------------------------
# 1. 类型注册进白名单（单一事实来源 → 自动进 allowlist + planner tool schema）
# ---------------------------------------------------------------------------
def test_types_registered_in_allowlist():
    for t in WINDOW_TYPES:
        assert t in ALLOWED_ACTION_TYPES, f"{t} 未注册进白名单"


# ---------------------------------------------------------------------------
# 2. 四个窗口操作动作 dry_run 成功（mock 计算器存在）
# ---------------------------------------------------------------------------
def test_activate_window_dry_run_success():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_activate_window", {"window": "计算器"}))
    node = _node(res)
    assert node.status == "SUCCESS", node.status
    assert node.action_result.blocked is False


def test_minimize_window_dry_run_success():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_minimize_window", {"window": "计算器"}))
    assert _node(res).status == "SUCCESS"


def test_maximize_window_dry_run_success():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_maximize_window", {"window": "计算器"}))
    assert _node(res).status == "SUCCESS"


def test_close_window_dry_run_success():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_close_window", {"window": "计算器"}))
    assert _node(res).status == "SUCCESS"


# ---------------------------------------------------------------------------
# 3. 枚举窗口（ui_list_windows）
# ---------------------------------------------------------------------------
def test_list_windows_dry_run_returns_names():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_list_windows", {}))
    node = _node(res)
    assert node.status == "SUCCESS"
    data = node.action_result.data
    assert isinstance(data, list) and len(data) >= 1
    assert "计算器" in data


# ---------------------------------------------------------------------------
# 4. 等待窗口（ui_wait_window）
# ---------------------------------------------------------------------------
def test_wait_window_present_dry_run_success():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_wait_window", {"window": "计算器", "state": "present"}))
    assert _node(res).status == "SUCCESS"


def test_wait_window_absent_existing_fails():
    # 计算器存在，但要求它 absent → 不符，应失败
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_wait_window", {"window": "计算器", "state": "absent"}))
    assert _node(res).status == "FAILED"


def test_wait_window_absent_missing_success():
    # 目标窗口本就不存在，absent 达成 → 成功
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_wait_window",
                          {"window": "不存在的窗口xyz", "state": "absent"}))
    assert _node(res).status == "SUCCESS"


# ---------------------------------------------------------------------------
# 5. 缺失/未找到窗口 → 拦截（blocked / 护栏）
# ---------------------------------------------------------------------------
def test_window_not_found_fails():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_activate_window", {"window": "QQ"}))
    node = _node(res)
    assert node.status == "FAILED"
    assert node.action_result.blocked is True


def test_missing_window_param_blocked():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_activate_window", {}))  # 无 window 必填参数
    assert _node(res).status == "FAILED"


# ---------------------------------------------------------------------------
# 6. 模糊匹配（"计算" 应匹配 "计算器"）
# ---------------------------------------------------------------------------
def test_fuzzy_match_window():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_activate_window", {"window": "计算"}))
    assert _node(res).status == "SUCCESS"


# ---------------------------------------------------------------------------
# 7. 数据流：ui_list_windows 的窗口名列表注册进 _node_outputs（供下游引用）
# ---------------------------------------------------------------------------
def test_list_windows_dataflow_registered():
    eng = _make_engine()
    eng.dry_run(_wf("ui_list_windows", {}))
    assert "win1" in eng._node_outputs
    assert isinstance(eng._node_outputs["win1"], list)
    assert "计算器" in eng._node_outputs["win1"]


# ---------------------------------------------------------------------------
# 8. 归档：ui_list_windows 返回的节点 output 与 action_result.data 一致
# ---------------------------------------------------------------------------
def test_list_windows_output_consistency():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_list_windows", {}))
    node = _node(res)
    assert node.action_result.data == eng._node_outputs["win1"]
