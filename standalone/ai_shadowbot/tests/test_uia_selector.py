"""F026 元素选择器与锚定 —— 单元测试。

覆盖：
  - 选择器解析（dict / JSON 字符串 / 非法 JSON / 负 index / 非 int index）
  - 按 name / role / automation_id 命中并解析中心坐标
  - 按 window 收窄 + name 组合
  - 模糊匹配（精确失败→包含）
  - index 越界拒绝 / 空选择器拒绝 / 未找到拒绝
  - 屏幕边界越界拒绝
  - 失败重试（transient 后成功，且每次重试重新获取树）

全部走 F025 的 dry_run mock 树，绝不 import pywinauto / pyautogui。
"""
import pytest

from ai_shadowbot.uia_observer import UIAObserver
from ai_shadowbot.uia_selector import (
    UIASelector,
    SelectorError,
    parse_selector,
    resolve_selector,
    ResolvedElement,
)


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------
def test_parse_selector_dict():
    s = parse_selector({"role": "button", "name": "确定", "index": 2})
    assert isinstance(s, UIASelector)
    assert s.role == "button" and s.name == "确定" and s.index == 2


def test_parse_selector_json_string():
    s = parse_selector('{"window": "计算器", "name": "1"}')
    assert s.window == "计算器" and s.name == "1"


def test_parse_selector_invalid_json_raises():
    with pytest.raises(SelectorError):
        parse_selector("{not json")


def test_parse_selector_negative_index_raises():
    with pytest.raises(SelectorError):
        parse_selector({"name": "x", "index": -1})


def test_parse_selector_nonint_index_raises():
    with pytest.raises(SelectorError):
        parse_selector({"name": "x", "index": "abc"})


# ---------------------------------------------------------------------------
# 命中与坐标
# ---------------------------------------------------------------------------
def test_resolve_by_name_center():
    r: ResolvedElement = resolve_selector({"name": "加"})
    # 计算器 "加" 按钮 rect {x:350,y:300,w:60,h:40}
    assert r.center == (380.0, 320.0)
    assert r.element.name == "加"


def test_resolve_by_role_index0():
    r = resolve_selector({"role": "button", "index": 0})
    assert r.element.name == "1"
    assert r.center == (240.0, 320.0)  # 210+30, 300+20


def test_resolve_by_automation_id():
    r = resolve_selector({"automation_id": "addButton"})
    assert r.element.name == "加"


def test_resolve_window_plus_name():
    r = resolve_selector({"window": "计算器", "name": "2"})
    assert r.element.name == "2"


def test_resolve_fuzzy_name_fallback():
    # 精确无匹配 "辑" → 模糊包含匹配到 "编辑"
    r = resolve_selector({"name": "辑"})
    assert r.element.name == "编辑"


# ---------------------------------------------------------------------------
# 拒绝路径
# ---------------------------------------------------------------------------
def test_resolve_index_out_of_bounds_rejected():
    with pytest.raises(SelectorError) as exc:
        resolve_selector({"role": "button", "index": 99})
    assert "越界" in str(exc.value)


def test_resolve_empty_selector_rejected():
    with pytest.raises(SelectorError) as exc:
        resolve_selector({})
    assert "为空" in str(exc.value)


def test_resolve_not_found_rejected():
    with pytest.raises(SelectorError) as exc:
        resolve_selector({"name": "不存在的元素_xyz"})
    assert "未找到" in str(exc.value)


def test_resolve_bounds_rejection():
    # 计算器 "加" 中心 (380,320) 超出小边界
    with pytest.raises(SelectorError) as exc:
        resolve_selector({"name": "加"}, bounds=(0, 0, 200, 200))
    assert "超出屏幕边界" in str(exc.value)


def test_resolve_returns_resolved_fields():
    r = resolve_selector({"automation_id": "num1Button"})
    assert isinstance(r, ResolvedElement)
    assert isinstance(r.center, tuple) and len(r.center) == 2
    assert r.rect["w"] == 60


# ---------------------------------------------------------------------------
# 重试（真实模式 transient 容错）
# ---------------------------------------------------------------------------
class _FlakyObserver:
    """前若干次返回空树，之后返回正常 mock 树，用于验证重试会重新获取树。"""

    def __init__(self, fail_times: int = 1):
        self.calls = 0
        self.fail_times = fail_times

    def get_tree(self, dry_run=None):
        self.calls += 1
        if self.calls <= self.fail_times:
            return []
        return UIAObserver(dry_run=True).get_tree()


def test_retry_transient_then_success():
    obs = _FlakyObserver(fail_times=2)
    r = resolve_selector({"name": "加"}, observer=obs, retries=3)
    assert r.element.name == "加"
    assert obs.calls == 3  # 重试时每次都重新获取树


def test_retry_exhausted_still_raises():
    obs = _FlakyObserver(fail_times=5)
    with pytest.raises(SelectorError):
        resolve_selector({"name": "加"}, observer=obs, retries=2)
    assert obs.calls == 2  # 仅重试指定次数
