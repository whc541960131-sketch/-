"""F030 元素拾取器（Picker）—— 把"屏幕坐标"反查为"语义选择器 + 可选模板"。

与 F025/F026/F029 同属感知链，但方向相反：
  - F025/F026：选择器 → 坐标（正向：给定选择器锚定元素）
  - F030：    坐标 → 选择器（反向：拾取鼠标下元素，生成可复用的选择器）

这是影刀"拾取"体验的核心：用户把鼠标移到目标上点一下，系统自动捕获
该元素的语义选择器（window/role/name/automation_id/index），后续即可把
该选择器填入 click/set_text 等节点属性面板，无需手写。

设计要点：
  - pick_at(x, y, observer/tree)：枚举树 → 找包含坐标的最深（面积最小）元素 →
    回溯其所属窗口 + 计算同名同 role 序号 → 生成 UIASelector dict + 元素快照。
  - capture_template（可选）：真实模式 lazy import pyautogui 截取该元素区域，
    返回 base64 图像；dry_run 仅给出元素 rect，不截屏（铁律：不触活屏）。
  - 坐标不在任何元素内 → 抛 PickError（清晰失败）。

铁律：dry_run 用 F025 的确定性 mock 树 + 给定坐标，绝不 import pywinauto/pyautogui。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

from .uia_observer import UIAElement, UIAObserver


class PickError(Exception):
    """拾取失败（坐标越界/无元素/窗口未找到）。"""


@dataclass
class PickResult:
    """一次拾取的结果。

    selector: 可复用的 UIASelector dict（直接喂给 F026/F027 的 ui_* 节点参数）。
    element:  被拾取元素的快照（role/name/rect/value/automation_id）。
    window:   所属顶层窗口名（selector.window）。
    x, y:     拾取坐标。
    template: 可选，元素区域图像 base64（仅真实模式 capture_template=True 时）。
    """

    selector: dict
    element: dict
    window: str
    x: int
    y: int
    template: Optional[str] = None

    def to_dict(self) -> dict:
        d = {
            "selector": self.selector,
            "element": self.element,
            "window": self.window,
            "x": self.x,
            "y": self.y,
        }
        if self.template is not None:
            d["template"] = self.template
        return d


def _flatten_tree(tree: List[UIAElement]) -> List[UIAElement]:
    out: List[UIAElement] = []
    for top in tree:
        out.extend(top.flatten())
    return out


def _rect_contains(r: dict, x: int, y: int) -> bool:
    if not r or "x" not in r or "w" not in r:
        return False
    return (r["x"] <= x <= r["x"] + r["w"]) and (r["y"] <= y <= r["y"] + r["h"])


def _owner_window(tree: List[UIAElement], el: UIAElement) -> Optional[UIAElement]:
    """找包含 el 的顶层窗口（role=='window' 且 el 在其子树内）。"""
    for top in tree:
        if top.role == "window" and el in top.flatten():
            return top
    # 退化：找不到明确窗口归属（理论上不应发生），返回首个包含 el 的元素
    for top in tree:
        if el in top.flatten():
            return top
    return None


def _index_in_scope(scope: List[UIAElement], el: UIAElement) -> int:
    """同 scope 内、与 el 同 role 同 name 的元素列表里，el 的序号（0-based）。"""
    same = [e for e in scope if e.role == el.role and e.name == el.name]
    try:
        return same.index(el)
    except ValueError:
        return 0


def pick_at(x: int, y: int,
            observer: Optional[UIAObserver] = None,
            tree: Optional[List[UIAElement]] = None) -> PickResult:
    """给定屏幕坐标 (x, y)，反查其下最内层元素并生成选择器。

    Args:
        x, y: 屏幕坐标（int）。
        observer: 提供树来源（默认 dry_run mock）。
        tree: 直接传入已构建的树（优先于 observer）。

    Returns:
        PickResult（含可复用的 selector dict + 元素快照）。

    Raises:
        PickError: 坐标不在任何已观测元素内。
    """
    cur_tree = tree if tree is not None else \
        (observer or UIAObserver(dry_run=True)).get_tree()

    hits = [el for el in _flatten_tree(cur_tree) if _rect_contains(el.rect, x, y)]
    if not hits:
        raise PickError(f"坐标 ({x},{y}) 不在任何已观测元素内")

    # 取面积最小者（最内层 / 最深元素）
    el = min(hits, key=lambda e: e.rect.get("w", 0) * e.rect.get("h", 0))

    window = _owner_window(cur_tree, el)
    window_name = window.name if window else ""
    scope = window.flatten() if window else _flatten_tree(cur_tree)
    index = _index_in_scope(scope, el)

    selector = {
        "window": window_name,
        "role": el.role,
        "name": el.name,
        "automation_id": el.automation_id,
        "index": index,
    }
    return PickResult(
        selector=selector,
        element=el.to_dict(),
        window=window_name,
        x=int(x),
        y=int(y),
    )


def capture_template(rect: dict, observer: Optional[UIAObserver] = None,
                     dry_run: bool = True) -> Optional[str]:
    """截取元素区域图像（真实模式），返回 base64；dry_run 不截屏返回 None。

    铁律：dry_run 下绝不 import pyautogui / 截活屏。
    """
    if dry_run:
        return None
    try:
        import base64
        import io

        import numpy as np
        import pyautogui
        from PIL import Image
    except Exception as e:
        raise PickError(f"截屏依赖不可用（需 pyautogui + numpy + Pillow）：{e}")

    try:
        x, y, w, h = int(rect["x"]), int(rect["y"]), int(rect["w"]), int(rect["h"])
    except (KeyError, TypeError):
        raise PickError(f"元素 rect 非法：{rect}")

    buf = pyautogui.screenshot(region=(x, y, w, h))
    arr = np.asarray(buf)
    img = Image.fromarray(arr)
    bio = io.BytesIO()
    img.save(bio, format="PNG")
    return base64.b64encode(bio.getvalue()).decode("ascii")
