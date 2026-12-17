"""F025 UIA 无障碍树观测 —— 单元测试。

铁律：dry_run 模式**绝不** import pywinauto；真实模式**必须** lazy import；
依赖缺失时抛**清晰** RuntimeError，不静默降级。

覆盖：
  - dry_run 返回确定性 mock 树（非空、字段齐全、两次调用一致）
  - dry_run 全程不触碰 pywinauto
  - 真实模式 lazy import pywinauto（用假模块验证 import 行为）
  - 真实模式依赖缺失时抛清晰错误（强制 ImportError 路径）
  - 元素序列化 / JSON 往返 / find 多维度过滤 / rect 归一
"""
import json
import sys

import pytest

_SENTINEL = object()

from ai_shadowbot.uia_observer import (
    UIAObserver,
    UIAElement,
    make_element,
    _install_fake_pywinauto,
    _uninstall_fake_pywinauto,
)


# ---------------------------------------------------------------------------
# dry_run 路径
# ---------------------------------------------------------------------------
def test_dry_run_returns_nonempty_tree():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    assert isinstance(tree, list)
    assert len(tree) >= 1
    assert all(isinstance(e, UIAElement) for e in tree)


def test_dry_run_mock_has_required_fields():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    flat = [e for w in tree for e in w.flatten()]
    assert len(flat) >= 5
    required = {"role", "name", "rect", "value", "automation_id",
                "control_type", "children"}
    for el in flat:
        d = el.to_dict()
        assert required <= set(d.keys())
        assert isinstance(d["rect"], dict)
        assert set(d["rect"].keys()) == {"x", "y", "w", "h"}


def test_dry_run_deterministic():
    obs = UIAObserver(dry_run=True)
    a = obs.get_tree()
    b = obs.get_tree()
    assert [e.to_dict() for e in a] == [e.to_dict() for e in b]


def test_role_normalized_from_control_type():
    el = make_element("Button", name="确定")
    assert el.role == "button"
    assert el.control_type == "Button"
    el2 = make_element("DataGrid")
    assert el2.role == "grid"


def test_dry_run_never_imports_pywinauto():
    before = "pywinauto" in sys.modules
    obs = UIAObserver(dry_run=True)
    obs.get_tree()
    after = "pywinauto" in sys.modules
    assert before is False
    assert after is False  # 全程未触碰 pywinauto —— 绝不真枚举桌面


# ---------------------------------------------------------------------------
# 真实模式路径（用假模块验证 lazy import 行为，无需真装 pywinauto）
# ---------------------------------------------------------------------------
def test_real_mode_lazy_imports_pywinauto():
    _install_fake_pywinauto()
    try:
        obs = UIAObserver(dry_run=False)
        tree = obs.get_tree()
        assert isinstance(tree, list)
        assert "pywinauto" in sys.modules  # 真实模式触发 lazy import
    finally:
        _uninstall_fake_pywinauto()


def test_real_mode_import_error_raises_clear():
    # 强制 import 失败（None 使 `from pywinauto import X` 抛 ImportError）
    present = "pywinauto" in sys.modules
    saved = sys.modules.get("pywinauto")
    sys.modules["pywinauto"] = None
    try:
        obs = UIAObserver(dry_run=False)
        with pytest.raises(RuntimeError) as exc:
            obs.get_tree()
        assert "pywinauto" in str(exc.value).lower() or "UIA" in str(exc.value)
    finally:
        if present:
            sys.modules["pywinauto"] = saved
        else:
            sys.modules.pop("pywinauto", None)


# ---------------------------------------------------------------------------
# 序列化与查找
# ---------------------------------------------------------------------------
def test_element_to_dict_json_roundtrip():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    js = obs.to_json(tree)
    parsed = json.loads(js)
    assert isinstance(parsed, list)
    assert parsed[0]["name"] == "无标题 - 记事本"
    # 字段不丢
    assert "children" in parsed[0]


def test_find_by_role():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    buttons = tree[1].find(role="button")
    assert len(buttons) == 3
    assert all(b.role == "button" for b in buttons)


def test_find_by_name():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    found = tree[0].find(name="文件")
    assert len(found) == 1
    assert found[0].name == "文件"


def test_find_by_automation_id():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    found = tree[1].find(automation_id="addButton")
    assert len(found) == 1
    assert found[0].name == "加"


def test_rect_normalized_positive():
    obs = UIAObserver(dry_run=True)
    tree = obs.get_tree()
    for el in tree[1].flatten():
        r = el.rect
        assert r["w"] >= 0 and r["h"] >= 0
        assert r["x"] >= 0 and r["y"] >= 0
