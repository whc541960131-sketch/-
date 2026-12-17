"""F030 元素拾取器测试 —— 坐标反查选择器 + 闭环复用 + dry_run 铁律。"""
import sys

import pytest

from ai_shadowbot.actions import Action
from ai_shadowbot.engine import Engine
from ai_shadowbot.executor import Executor
from ai_shadowbot.guardrails import Guardrails
from ai_shadowbot.uia_observer import UIAObserver, make_element
from ai_shadowbot.uia_picker import PickError, capture_template, pick_at
from ai_shadowbot.uia_selector import resolve_selector
from ai_shadowbot.workflow import Node, NodeType, Workflow


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _make_engine() -> Engine:
    g = Guardrails(strategy="skip")
    e = Executor(guardrails=g, dry_run=True)
    return Engine(executor=e, guardrails=g, dry_run=True)


def _wf(action_type: str, params: dict, node_id: str = "pick1") -> Workflow:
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


# ---------------------------------------------------------------------------
# 核心：坐标反查
# ---------------------------------------------------------------------------
def test_pick_button_in_calc():
    """坐标落在计算器"1"按钮内 → 反查出完整选择器。"""
    r = pick_at(240, 320)  # 计算器"1"按钮 rect {210,300,60,40} 中心 (240,320)
    assert r.selector["name"] == "1"
    assert r.selector["role"] == "button"
    assert r.selector["window"] == "计算器"
    assert r.selector["automation_id"] == "num1Button"
    assert r.selector["index"] == 0


def test_pick_menuitem():
    """坐标落在记事本"文件"菜单项 → 反查 menu-item。"""
    r = pick_at(20, 12)  # "文件" rect {0,0,40,24} 中心 (20,12)
    assert r.selector["name"] == "文件"
    assert r.selector["role"] == "menu-item"
    assert r.selector["window"] == "无标题 - 记事本"


def test_pick_window_self():
    """坐标只落在窗口内、不在任何子元素 → 拾取窗口本身。"""
    r = pick_at(500, 400)  # 计算器窗口 {200,200,320,480} 内，子按钮均不含
    assert r.selector["role"] == "window"
    assert r.selector["name"] == "计算器"


def test_pick_out_of_bounds():
    """坐标不在任何元素 → PickError。"""
    with pytest.raises(PickError):
        pick_at(2000, 2000)


def test_pick_index_siblings():
    """同窗口两个同名按钮 → index 正确反映序号。"""
    win = make_element("Window", name="W", rect={"x": 0, "y": 0, "w": 100, "h": 100},
                        children=[
                            make_element("Button", name="确定", rect={"x": 0, "y": 0, "w": 10, "h": 10}),
                            make_element("Button", name="确定", rect={"x": 20, "y": 0, "w": 10, "h": 10}),
                        ])
    r = pick_at(25, 5, tree=[win])  # 第二个"确定" {20,0,10,10}
    assert r.selector["name"] == "确定"
    assert r.selector["index"] == 1


def test_pick_to_dict_shape():
    r = pick_at(240, 320)
    d = r.to_dict()
    assert {"selector", "element", "window", "x", "y"}.issubset(d.keys())
    assert d["x"] == 240 and d["y"] == 320


# ---------------------------------------------------------------------------
# 闭环：拾取生成的选择器可再次定位原元素（影刀式"拾取即生成节点属性"）
# ---------------------------------------------------------------------------
def test_pick_selector_reusable():
    r = pick_at(240, 320)
    res = resolve_selector(r.selector, observer=UIAObserver(dry_run=True))
    assert res.element.name == "1"
    assert res.element.control_type == "Button"


# ---------------------------------------------------------------------------
# 引擎集成：ui_pick 动作节点
# ---------------------------------------------------------------------------
def test_ui_pick_via_engine():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_pick", {"x": 240, "y": 320}))
    node = [n for n in res.node_logs if n.node_id == "pick1"][0]
    assert node.status == "SUCCESS"
    assert node.action_result.data["selector"]["name"] == "1"
    assert node.action_result.data["window"] == "计算器"


def test_ui_pick_missing_coords():
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_pick", {}))  # 无 x/y
    node = [n for n in res.node_logs if n.node_id == "pick1"][0]
    # 缺 x/y 在 guardrails 参数校验阶段即被 BLOCK（更早、更安全），无 action_result
    assert node.status == "FAILED"
    assert node.action_result is None


def test_ui_pick_capture_template_dry_run():
    """capture_template=True 时 dry_run 仅给 rect，不截屏（铁律）。"""
    eng = _make_engine()
    res = eng.dry_run(_wf("ui_pick", {"x": 240, "y": 320, "capture_template": True}))
    node = [n for n in res.node_logs if n.node_id == "pick1"][0]
    assert node.status == "SUCCESS"
    data = node.action_result.data
    assert "template_rect" in data
    assert "template" not in data  # dry_run 不截屏


# ---------------------------------------------------------------------------
# 铁律：dry_run 不 import pywinauto
# ---------------------------------------------------------------------------
def test_pick_dry_run_no_pywinauto_import(monkeypatch):
    monkeypatch.delitem(sys.modules, "pywinauto", raising=False)
    r = pick_at(240, 320)
    assert sys.modules.get("pywinauto") is None  # 全程未触真实依赖
    assert r.selector["name"] == "1"


def test_capture_template_dry_run_returns_none():
    assert capture_template({"x": 0, "y": 0, "w": 10, "h": 10}, dry_run=True) is None
