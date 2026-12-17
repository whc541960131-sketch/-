"""UIA 无障碍树观测层（F025）—— 对标影刀 G1/G2 的感知根基。

通过 pywinauto(UIA backend) 枚举顶层窗口及其控件树，输出结构化元素列表：
    {
      role: str,            # 语义角色（由 control_type 归一，如 window/button/textbox）
      name: str,            # 可访问名称（AutomationId 之外的可读名）
      rect: {x,y,w,h},      # 屏幕矩形（左上角 + 宽高，统一归一）
      value: str,           # 控件当前值（编辑框文本、按钮状态等）
      automation_id: str,   # UIA AutomationId（最稳定的锚定键）
      control_type: str,    # 原始 UIA control type
      children: [UIAElement],
      window_handle: int|None,
    }

设计铁律（与 observer.py 一致）：
  - dry_run=True（默认）返回一份**确定性 mock 树**，用于单测与无桌面环境演示，
    全程绝不 import pywinauto。
  - 真实模式 lazy import pywinauto；不可用时抛清晰 RuntimeError，不静默降级。
  - 本模块**只负责观测**，不做任何动作；动作交由 F027 的元素级节点执行。

后续衔接：
  - F026 选择器 / F027 元素动作 消费本模块输出的树做锚定与点击；
  - F030 拾取器在真实模式下抓取鼠标下元素（届时扩展 capture_at_cursor()）。
"""
from __future__ import annotations

import json
import sys
import types
from dataclasses import dataclass, field
from typing import List, Optional

# ---------------------------------------------------------------------------
# 角色归一表：UIA control_type -> 语义 role（贴近 ARIA/影刀元素分类）
# ---------------------------------------------------------------------------
_CONTROL_TYPE_TO_ROLE = {
    "Window": "window",
    "Pane": "pane",
    "Button": "button",
    "MenuItem": "menu-item",
    "MenuBar": "menu-bar",
    "ToolBar": "tool-bar",
    "Edit": "textbox",
    "Document": "document",
    "Text": "text",
    "ComboBox": "combobox",
    "List": "list",
    "ListItem": "list-item",
    "CheckBox": "checkbox",
    "RadioButton": "radio",
    "Hyperlink": "link",
    "Image": "image",
    "DataGrid": "grid",
    "DataItem": "grid-item",
    "Tab": "tab",
    "TabItem": "tab-item",
    "Group": "group",
    "Slider": "slider",
    "ProgressBar": "progress-bar",
    "ScrollBar": "scroll-bar",
    "Tree": "tree",
    "TreeItem": "tree-item",
    "Header": "header",
    "HeaderItem": "header-item",
    "Spinner": "spinner",
    "Calendar": "calendar",
    "Custom": "custom",
    "Thumb": "thumb",
    "Separator": "separator",
    "SplitButton": "split-button",
}


def _role_of(control_type: str) -> str:
    ct = control_type or "unknown"
    return _CONTROL_TYPE_TO_ROLE.get(ct, ct.lower())


@dataclass
class UIAElement:
    """无障碍树中的单个元素节点。"""
    role: str
    name: str = ""
    rect: dict = field(default_factory=dict)        # {x,y,w,h}
    value: str = ""
    automation_id: str = ""
    control_type: str = ""
    children: List["UIAElement"] = field(default_factory=list)
    window_handle: Optional[int] = None

    def to_dict(self) -> dict:
        d = {
            "role": self.role,
            "name": self.name,
            "rect": self.rect,
            "value": self.value,
            "automation_id": self.automation_id,
            "control_type": self.control_type,
            "window_handle": self.window_handle,
            "children": [c.to_dict() for c in self.children],
        }
        return d

    def flatten(self) -> List["UIAElement"]:
        """深度优先展开为扁平列表（含自身），便于选择器匹配。"""
        out: List["UIAElement"] = [self]
        for c in self.children:
            out.extend(c.flatten())
        return out

    def find(self, *, role=None, name=None, control_type=None,
             automation_id=None) -> List["UIAElement"]:
        """按字段过滤整棵子树（F026 选择器的最小实现雏形）。

        任一字段为 None 表示不约束该维度；多个字段之间为 AND 关系。
        """
        results: List["UIAElement"] = []
        for el in self.flatten():
            if role is not None and el.role != role:
                continue
            if name is not None and el.name != name:
                continue
            if control_type is not None and el.control_type != control_type:
                continue
            if automation_id is not None and el.automation_id != automation_id:
                continue
            results.append(el)
        return results


def make_element(control_type: str, name: str = "", rect: Optional[dict] = None,
                 value: str = "", automation_id: str = "",
                 children: Optional[List[UIAElement]] = None,
                 window_handle: Optional[int] = None) -> UIAElement:
    """构造 UIAElement 的工厂：自动从 control_type 推导 role，rect 缺省归一。"""
    return UIAElement(
        role=_role_of(control_type),
        name=name,
        rect=rect or {"x": 0, "y": 0, "w": 0, "h": 0},
        value=value,
        automation_id=automation_id,
        control_type=control_type,
        children=children or [],
        window_handle=window_handle,
    )


class UIAObserver:
    """无障碍树观测器。

    get_tree(dry_run=True) 返回 UIAElement 列表（每个顶层窗口一棵子树）。
    """

    def __init__(self, dry_run: bool = True) -> None:
        self.dry_run = dry_run

    # ------------------------------------------------------------------
    # 公共入口
    # ------------------------------------------------------------------
    def get_tree(self, dry_run: Optional[bool] = None) -> List[UIAElement]:
        dry = dry_run if dry_run is not None else self.dry_run
        if dry:
            return self._mock_tree()
        return self._real_tree()

    def to_json(self, tree: Optional[List[UIAElement]] = None,
                dry_run: Optional[bool] = None) -> str:
        if tree is None:
            tree = self.get_tree(dry_run)
        return json.dumps([e.to_dict() for e in tree],
                          ensure_ascii=False, indent=2)

    # ------------------------------------------------------------------
    # dry_run：确定性 mock 树（模拟"记事本" + "计算器"两个窗口）
    # ------------------------------------------------------------------
    def _mock_tree(self) -> List[UIAElement]:
        notepad = make_element(
            "Window", name="无标题 - 记事本",
            rect={"x": 0, "y": 0, "w": 1024, "h": 768},
            window_handle=0x1001,
            children=[
                make_element(
                    "MenuBar", name="应用程序",
                    rect={"x": 0, "y": 0, "w": 1024, "h": 24},
                    children=[
                        make_element("MenuItem", name="文件",
                                     rect={"x": 0, "y": 0, "w": 40, "h": 24}),
                        make_element("MenuItem", name="编辑",
                                     rect={"x": 40, "y": 0, "w": 40, "h": 24}),
                        make_element("MenuItem", name="帮助",
                                     rect={"x": 80, "y": 0, "w": 40, "h": 24}),
                    ],
                ),
                make_element(
                    "Document", name="文本编辑器", value="",
                    rect={"x": 0, "y": 24, "w": 1024, "h": 744},
                ),
            ],
        )
        calc = make_element(
            "Window", name="计算器",
            rect={"x": 200, "y": 200, "w": 320, "h": 480},
            window_handle=0x1002,
            children=[
                make_element("Button", name="1",
                             rect={"x": 210, "y": 300, "w": 60, "h": 40},
                             automation_id="num1Button"),
                make_element("Button", name="2",
                             rect={"x": 280, "y": 300, "w": 60, "h": 40},
                             automation_id="num2Button"),
                make_element("Button", name="加",
                             rect={"x": 350, "y": 300, "w": 60, "h": 40},
                             automation_id="addButton"),
            ],
        )
        return [notepad, calc]

    # ------------------------------------------------------------------
    # 真实模式：lazy import pywinauto，枚举桌面窗口与控件树
    # ------------------------------------------------------------------
    def _real_tree(self) -> List[UIAElement]:
        try:
            from pywinauto import Desktop  # noqa: F401  (触发真实 import)
            from pywinauto import Desktop as _Desktop
        except Exception as e:  # 任何 import/初始化失败都给出清晰错误
            raise RuntimeError(f"UIA 观测依赖不可用（需 pywinauto，且仅 Windows 支持 UIA）：{e}")

        desktop = _Desktop(backend="uia")
        try:
            windows = desktop.windows()
        except Exception as e:
            raise RuntimeError(f"枚举桌面窗口失败：{e}")

        tree: List[UIAElement] = []
        for w in windows:
            try:
                info = w.element_info
                tree.append(self._element_from_info(info))
            except Exception:
                # 单个窗口解析失败不影响其他窗口（健壮性）
                continue
        return tree

    def _element_from_info(self, info) -> UIAElement:
        rect = info.rectangle
        try:
            x, y = int(rect.left), int(rect.top)
            w, h = max(0, int(rect.right) - int(rect.left)), \
                   max(0, int(rect.bottom) - int(rect.top))
        except Exception:
            x, y, w, h = 0, 0, 0, 0

        children: List[UIAElement] = []
        try:
            for child in info.children():
                children.append(self._element_from_info(child))
        except Exception:
            pass

        try:
            value = info.value if info.value is not None else ""
        except Exception:
            value = ""

        return make_element(
            control_type=getattr(info, "control_type", "") or "Unknown",
            name=getattr(info, "name", "") or "",
            rect={"x": x, "y": y, "w": w, "h": h},
            value=value if isinstance(value, str) else str(value),
            automation_id=getattr(info, "automation_id", "") or "",
            children=children,
            window_handle=getattr(info, "handle", None),
        )


# ---------------------------------------------------------------------------
# 测试辅助：注入一个极简的假 pywinauto，用于验证"真实模式 lazy import"路径，
# 而无需在 CI/无桌面环境安装/运行真正的 pywinauto。
# ---------------------------------------------------------------------------
def _install_fake_pywinauto() -> types.ModuleType:
    fake = types.ModuleType("pywinauto")

    class _FakeDesktop:
        def __init__(self, backend=None):
            pass

        def windows(self):
            return []

    fake.Desktop = _FakeDesktop
    sys.modules["pywinauto"] = fake
    return fake


def _uninstall_fake_pywinauto() -> None:
    sys.modules.pop("pywinauto", None)


if __name__ == "__main__":
    # 终端直跑演示：python uia_observer.py
    obs = UIAObserver(dry_run=True)
    print(obs.to_json())
