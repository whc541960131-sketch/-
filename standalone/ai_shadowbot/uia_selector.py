"""F026 元素选择器与锚定 —— 把"语义选择器"解析为屏幕中心坐标。

选择器 schema（与 F025 无障碍树对齐）：
    {
      "app": str,            # 可选：应用名（按窗口名包含匹配）
      "window": str,         # 可选：顶层窗口名（精确/模糊匹配）
      "role": str,           # 可选：语义角色（window/button/textbox...）
      "name": str,           # 可选：可访问名称
      "automation_id": str,  # 可选：UIA AutomationId（最稳定锚）
      "index": int,          # 可选：同名多元素时的序号（0-based）
    }
任何字段缺省视为"不约束该维度"。

resolve 流程：
  树(窗口列表) → 按 app/window 收窄顶层窗口 → 在窗口子树内按 role/name/automation_id
  过滤 → 多匹配用 index 取第 N 个 → 取 rect 中心 (x+w/2, y+h/2) → 越界/空结果/歧义拒绝。
支持模糊匹配（精确失败→大小写无关包含）与失败重试（真实模式 transient 容错）。

铁律：dry_run 下使用 F025 的确定性 mock 树，绝不 import pywinauto / pyautogui。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .uia_observer import UIAElement, UIAObserver


class SelectorError(Exception):
    """选择器无法解析为唯一元素/坐标（越界、歧义、未找到、字段非法）。"""


@dataclass
class UIASelector:
    app: str = ""
    window: str = ""
    role: str = ""
    name: str = ""
    automation_id: str = ""
    index: int = 0

    def is_empty(self) -> bool:
        return not (self.app or self.window or self.role
                    or self.name or self.automation_id)

    def to_dict(self) -> dict:
        return {
            "app": self.app,
            "window": self.window,
            "role": self.role,
            "name": self.name,
            "automation_id": self.automation_id,
            "index": self.index,
        }


def parse_selector(obj) -> UIASelector:
    """从 dict / JSON 字符串解析选择器，做基本校验。"""
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception as e:
            raise SelectorError(f"选择器不是合法 JSON：{e}")
    if not isinstance(obj, dict):
        raise SelectorError("选择器必须是 dict 或 JSON 字符串")
    index = obj.get("index", 0)
    try:
        index = int(index)
    except (TypeError, ValueError):
        raise SelectorError(f"index 必须是整数，收到：{index!r}")
    if index < 0:
        raise SelectorError(f"index 必须 >= 0，收到：{index}")
    return UIASelector(
        app=str(obj.get("app", "") or ""),
        window=str(obj.get("window", "") or ""),
        role=str(obj.get("role", "") or ""),
        name=str(obj.get("name", "") or ""),
        automation_id=str(obj.get("automation_id", "") or ""),
        index=index,
    )


@dataclass
class ResolvedElement:
    center: Tuple[float, float]
    rect: dict
    element: UIAElement


def _norm(s: str) -> str:
    return (s or "").strip().lower()


def _filter_windows(tree: List[UIAElement], sel: UIASelector) -> List[UIAElement]:
    """按 app / window 收窄顶层窗口。均失败时退化保留原窗口集合（交由元素过滤裁定空结果）。"""
    windows = [w for w in tree if w.role == "window"]
    if not windows:
        windows = list(tree)

    if sel.window:
        exact = [w for w in windows if _norm(w.name) == _norm(sel.window)]
        if exact:
            windows = exact
        else:
            fuzzy = [w for w in windows if _norm(sel.window) in _norm(w.name)]
            if fuzzy:
                windows = fuzzy

    if sel.app:
        appn = _norm(sel.app)
        filtered = [w for w in windows if appn in _norm(w.name)]
        if filtered:
            windows = filtered
    return windows


def _match_elements(scope: List[UIAElement], sel: UIASelector) -> List[UIAElement]:
    """在窗口子树内按 role / name / automation_id 过滤（精确优先，失败回退模糊）。"""
    candidates: List[UIAElement] = []
    for w in scope:
        candidates.extend(w.flatten())

    if sel.role:
        candidates = [e for e in candidates if _norm(e.role) == _norm(sel.role)]

    if sel.automation_id:
        exact = [e for e in candidates if _norm(e.automation_id) == _norm(sel.automation_id)]
        if exact:
            candidates = exact
        else:
            fuzzy = [e for e in candidates if _norm(sel.automation_id) in _norm(e.automation_id)]
            if fuzzy:
                candidates = fuzzy

    if sel.name:
        exact = [e for e in candidates if _norm(e.name) == _norm(sel.name)]
        if exact:
            candidates = exact
        else:
            fuzzy = [e for e in candidates if _norm(sel.name) in _norm(e.name)]
            candidates = fuzzy

    return candidates


def resolve_selector(sel, observer: Optional[UIAObserver] = None,
                     tree: Optional[List[UIAElement]] = None,
                     bounds: Optional[Tuple[int, int, int, int]] = None,
                     retries: int = 1, delay: float = 0.0) -> ResolvedElement:
    """把选择器解析为屏幕中心坐标。

    sel: UIASelector / dict / JSON 字符串。
    observer: 提供树来源（默认 dry_run mock）。
    tree: 直接传入已构建的树（优先于 observer；传入后重试不再重新获取）。
    bounds: (x0, y0, x1, y1) 屏幕边界，越界拒绝；None 表示不检查（dry_run 默认）。
    retries: 真实模式下 transient 失败的重试次数（≥1）；每次重试重新获取树。
    """
    selector = sel if isinstance(sel, UIASelector) else parse_selector(sel)
    if selector.is_empty():
        raise SelectorError(
            "选择器为空：至少提供一个约束字段"
            "（app / window / role / name / automation_id）")

    last_err: Optional[Exception] = None
    for _ in range(max(1, retries)):
        try:
            cur_tree = tree if tree is not None else \
                (observer or UIAObserver(dry_run=True)).get_tree()
            windows = _filter_windows(cur_tree, selector)
            matched = _match_elements(windows, selector)
            if not matched:
                raise SelectorError(
                    f"未找到匹配选择器的元素：{selector.to_dict()}"
                    f"（已收窄窗口 {len(windows)} 个）")
            if selector.index >= len(matched):
                raise SelectorError(
                    f"index 越界：选择器命中 {len(matched)} 个元素，"
                    f"但 index={selector.index}（有效范围 0..{len(matched) - 1}）")
            el = matched[selector.index]
            rect = el.rect
            try:
                x, y, w, h = rect["x"], rect["y"], rect["w"], rect["h"]
            except (KeyError, TypeError):
                raise SelectorError(f"元素缺少合法 rect：{el.to_dict()}")
            cx, cy = x + w / 2.0, y + h / 2.0
            if bounds is not None:
                x0, y0, x1, y1 = bounds
                if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                    raise SelectorError(
                        f"解析出的中心坐标 ({cx:.0f},{cy:.0f}) 超出屏幕边界 {bounds}")
            return ResolvedElement(center=(cx, cy), rect=rect, element=el)
        except SelectorError as e:
            last_err = e
            if delay:
                import time
                time.sleep(delay)
            continue
    assert last_err is not None
    raise last_err
