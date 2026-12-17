"""F027 元素级动作节点 —— 后端引擎 ui_* 动作分流与 guardrails 全覆盖测试。

铁律：dry_run 下用 F025 mock 树 resolve 选择器，**绝不** import pywinauto / pyautogui。
覆盖：
  - 四类 ui 动作 dry_run 锚定成功（ui_click_element / ui_set_text / ui_get_text / ui_wait_element）
  - 选择器无法锚定 → 清晰失败（blocked + 可读 reason）
  - 缺 selector / 非法 selector（index<0）→ blocked
  - bounds 越界拒绝
  - 端口数据流注册（节点 output 可供下游 {{nodes.<id>.output}} 引用）
  - guardrails 白名单放行 ui_* 类型
  - 真实模式 pyautogui 不可用 → 清晰报错（不静默）
  - button 变体（double/right）参数透传

迁移知识：
  - 「动作生成 ≠ 动作执行」：dry_run 是"生成≠执行"的工程化保证（与 F002 同铁律）。
  - 「越界/歧义/未找到 → 拒绝」：UI 动作继承 F026 选择器的护栏语义。
"""
import sys

import pytest

from ai_shadowbot.actions import Action
from ai_shadowbot.guardrails import Guardrails, ALLOW
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.workflow import Workflow, Node, NodeType
from ai_shadowbot.uia_observer import UIAObserver, make_element


def _make_engine(dry_run: bool = True) -> Engine:
    g = Guardrails(strategy="skip")  # dry_run 演练：ALLOW 路径，不削弱安全
    e = Executor(guardrails=g, dry_run=dry_run)
    return Engine(executor=e, guardrails=g, dry_run=dry_run)


def _wf(action_type: str, params: dict, node_id: str = "ui1") -> Workflow:
    return Workflow(
        id="wf", name="test",
        nodes=[
            Node(id="start", type=NodeType.start, next=node_id),
            Node(id=node_id, type=NodeType.atomic, next="end",
                  params={"atomic_action": action_type, **params}),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


def _value_tree():
    """带 value 的自定义树（绕过 F025 mock 树，验证 ui_get_text 捕获真实值）。"""
    return [make_element(
        "Window", name="记事本",
        children=[make_element("Edit", name="文本", value="Hello World",
                               rect={"x": 10, "y": 10, "w": 200, "h": 20})])]


# ---------------------------------------------------------------------------
# 1. ui_click_element dry_run 锚定成功
# ---------------------------------------------------------------------------
def test_ui_click_dry_run_anchors():
    eng = _make_engine()
    wf = _wf("ui_click_element", {"selector": {"window": "计算器", "name": "1"}})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert res.success
    assert node.action_result.performed is False
    assert node.action_result.blocked is False
    assert "dry_run" in node.action_result.summary
    assert isinstance(node.output, dict)
    assert node.output["center"] == [240, 320]  # 按钮 1: x210+60/2, y300+40/2


# ---------------------------------------------------------------------------
# 2. ui_click_element dry_run 选择器无法锚定 → 清晰失败
# ---------------------------------------------------------------------------
def test_ui_click_dry_run_unanchored():
    eng = _make_engine()
    wf = _wf("ui_click_element", {"selector": {"name": "__no_such_element__"}})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert node.status == "FAILED"
    assert node.action_result.blocked is True
    assert "选择器无法锚定" in node.action_result.reason


# ---------------------------------------------------------------------------
# 3. ui_set_text dry_run 锚定成功且透传文本
# ---------------------------------------------------------------------------
def test_ui_set_text_dry_run():
    eng = _make_engine()
    wf = _wf("ui_set_text",
             {"selector": {"window": "计算器", "name": "1"}, "text": "hello"})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert res.success
    assert node.output["text"] == "hello"
    assert node.output["center"] == [240, 320]


# ---------------------------------------------------------------------------
# 4. ui_get_text 返回捕获值（供下游节点引用）—— 经端口数据流注册
# ---------------------------------------------------------------------------
def test_ui_get_text_returns_value(monkeypatch):
    monkeypatch.setattr(UIAObserver, "get_tree", lambda self, *a, **k: _value_tree())
    eng = _make_engine()
    wf = _wf("ui_get_text", {"selector": {"role": "textbox"}})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert res.success
    # node.output = ui_get_text 的 data = 元素 value 字符串
    assert node.output == "Hello World"


# ---------------------------------------------------------------------------
# 5. 端口数据流注册：节点 output 含 center，可供 {{nodes.<id>.output}} 引用
# ---------------------------------------------------------------------------
def test_ui_click_output_registered_for_databus():
    eng = _make_engine()
    wf = _wf("ui_click_element", {"selector": {"window": "计算器", "name": "加"}})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert isinstance(node.output, dict)
    assert "center" in node.output
    assert "selector" in node.output


# ---------------------------------------------------------------------------
# 6. ui_wait_element dry_run present 命中 → success
# ---------------------------------------------------------------------------
def test_ui_wait_present_hit():
    eng = _make_engine()
    wf = _wf("ui_wait_element",
             {"selector": {"window": "计算器", "name": "1"}, "state": "present"})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert res.success
    assert node.action_result.blocked is False
    assert node.output["found"] is True


# ---------------------------------------------------------------------------
# 7. ui_wait_element dry_run absent 命中（目标不存在）→ success
# ---------------------------------------------------------------------------
def test_ui_wait_absent_hit():
    eng = _make_engine()
    wf = _wf("ui_wait_element",
             {"selector": {"name": "__no_such__"}, "state": "absent"})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert res.success
    assert node.output["found"] is False


# ---------------------------------------------------------------------------
# 8. ui_wait_element dry_run 超时（state=present 但不存在）→ blocked
# ---------------------------------------------------------------------------
def test_ui_wait_timeout():
    eng = _make_engine()
    wf = _wf("ui_wait_element",
             {"selector": {"name": "__no_such__"}, "state": "present"})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert node.status == "FAILED"
    assert node.action_result.blocked is True
    assert "等待超时" in node.action_result.reason


# ---------------------------------------------------------------------------
# 9. ui 动作缺 selector → blocked，清晰报错
# ---------------------------------------------------------------------------
def test_ui_missing_selector():
    # 缺 selector 在 guardrails.check 阶段（validate_action 必填参数校验）即被 BLOCK，
    # 比进入 _execute_ui_action 更早 —— 这是参数级强校验的正确护栏行为。
    eng = _make_engine()
    wf = _wf("ui_click_element", {})  # 无 selector
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert node.status == "FAILED"
    assert node.error and "selector" in node.error


# ---------------------------------------------------------------------------
# 10. 非法 selector（index<0）→ blocked，解析失败清晰报错
# ---------------------------------------------------------------------------
def test_ui_invalid_selector_index():
    eng = _make_engine()
    wf = _wf("ui_click_element",
             {"selector": {"window": "计算器", "name": "1", "index": -1}})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert node.status == "FAILED"
    assert "选择器解析失败" in node.action_result.reason


# ---------------------------------------------------------------------------
# 11. guardrails 白名单放行 ui_* 类型（不误拦）
# ---------------------------------------------------------------------------
def test_ui_action_in_allowlist():
    g = Guardrails(strategy="skip")
    r = g.check(Action("ui_click_element",
                       {"selector": {"window": "计算器", "name": "1"}}))
    assert r.decision == ALLOW


# ---------------------------------------------------------------------------
# 12. bounds 越界拒绝（元素中心超出屏幕边界）
# ---------------------------------------------------------------------------
def test_ui_bounds_rejection():
    eng = _make_engine()
    wf = _wf("ui_click_element",
             {"selector": {"window": "计算器", "name": "1"},
              "bounds": [0, 0, 100, 100]})  # 按钮 1 中心 (240,320) 超出
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert node.status == "FAILED"
    assert node.action_result.blocked is True
    assert "选择器无法锚定" in node.action_result.reason


# ---------------------------------------------------------------------------
# 13. 真实模式 pyautogui 不可用 → 清晰报错（不静默 success）
# ---------------------------------------------------------------------------
def test_ui_real_mode_pyautogui_unavailable(monkeypatch):
    # 用 mock 树绕过 pywinauto（真实模式 observer 不触桌面）
    tree = [make_element(
        "Window", name="计算器",
        children=[make_element("Button", name="1",
                               rect={"x": 210, "y": 300, "w": 60, "h": 40})])]
    monkeypatch.setattr(UIAObserver, "get_tree", lambda self, *a, **k: tree)
    # 强制 import pyautogui 失败
    monkeypatch.setitem(sys.modules, "pyautogui", None)

    eng = _make_engine(dry_run=False)
    wf = _wf("ui_click_element", {"selector": {"window": "计算器", "name": "1"}})
    res = eng.execute(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert node.action_result.blocked is True
    assert "pyautogui" in node.action_result.reason


# ---------------------------------------------------------------------------
# 14. button 变体（double）参数透传
# ---------------------------------------------------------------------------
def test_ui_click_double_button_passthrough():
    eng = _make_engine()
    wf = _wf("ui_click_element",
             {"selector": {"window": "计算器", "name": "1"}, "button": "double"})
    res = eng.dry_run(wf)
    node = [n for n in res.node_logs if n.node_id == "ui1"][0]
    assert res.success
    assert node.output["button"] == "double"
