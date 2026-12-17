"""F027 元素级 UI 动作 worker —— 消费 F025 无障碍树 + F026 选择器。

与 browser_worker / excel_worker / http_worker / filesystem_worker 同构：
Engine._execute_ui_action 在真实/演练两种模式下都 lazy import 本模块委托执行，
真实操作才 lazy import pyautogui（绝不顶层 import）。

四类动作：
  ui_click_element  按选择器点击（button=click/double/right）
  ui_set_text      在选中元素输入文本
  ui_get_text      读取选中元素值（字符串，便于下游 {{nodes.<id>.output}} 引用）
  ui_wait_element  等待元素出现/消失（state=present/absent）

另含（同属 ui_ 前缀）：
  窗口管理（F028）：ui_activate_window / ui_minimize_window / ui_maximize_window /
                    ui_close_window / ui_list_windows / ui_wait_window
  模板匹配（F029）：ui_template_match —— 在截图里找一张小图，返回坐标（像素级定位通道）

铁律：dry_run 下用 F025 mock 树 resolve 选择器 / 用 F029 mock 截图匹配，绝不 import
     pywinauto/pyautogui；真实模式 lazy import pywinauto（经 observer）、pyautogui（操作）、
     pyautogui.screenshot（截活屏，仅真实模式）。
"""
from __future__ import annotations

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult
from ai_shadowbot.uia_observer import UIAObserver
from ai_shadowbot.uia_selector import parse_selector, resolve_selector, SelectorError

# 窗口管理动作集合（F028）—— 与元素动作同属 ui_ 前缀，
# 但按"窗口名"而非"选择器"寻址，统一经 F025 UIAObserver 的窗口层。
WINDOW_ACTIONS = {
    "ui_activate_window",
    "ui_minimize_window",
    "ui_maximize_window",
    "ui_close_window",
    "ui_list_windows",
    "ui_wait_window",
}


class UIWorker:
    """元素级 UI 动作执行器（F027）。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        """执行单个 ui_* 动作，返回 ExecResult。"""
        # 0a. 窗口管理动作走独立分支（F028）：无需 selector，按窗口名匹配
        if action_type in WINDOW_ACTIONS:
            return self._execute_window(action_type, params, dry_run)

        # 0b. 模板匹配定位（F029）：按像素在截图里找小图，无需 selector
        if action_type == "ui_template_match":
            return self._execute_template(action_type, params, dry_run)

        # 0c. 元素拾取器（F030）：坐标 → 选择器（反向反查），可选截模板
        if action_type == "ui_pick":
            return self._execute_pick(action_type, params, dry_run)

        # 1. 取选择器（容错 dict / JSON 字符串），解析失败 → 清晰失败
        selector_raw = params.get("selector")
        if selector_raw is None:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason="ui 动作缺少 selector 参数",
                summary=f"[错误] {action_type} 缺少 selector",
            )
        try:
            if isinstance(selector_raw, str):
                import json as _json
                selector_raw = _json.loads(selector_raw)
            selector = parse_selector(selector_raw)
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"选择器解析失败：{e}",
                summary=f"[错误] {action_type} 选择器非法 —— {e}",
            )

        # 2. bounds 越界拒绝（可选 [x0,y0,x1,y1]）
        bounds = self._parse_bounds(params.get("bounds"))

        # 3. dry_run：用 mock 树验证锚定，不触真实系统
        if dry_run:
            return self._dry_run(action_type, selector, params, bounds)

        # 4. 真实模式：lazy import pywinauto（经 observer）解析元素坐标
        try:
            obs = UIAObserver(dry_run=False)
            res = resolve_selector(selector, observer=obs, bounds=bounds,
                                   retries=3, delay=0.2)
        except SelectorError as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"选择器无法解析：{e}",
                summary=f"[错误] {action_type} 锚定失败 —— {e}",
            )

        # ui_get_text 只需读元素值，无需操作鼠标
        if action_type == "ui_get_text":
            value = res.element.value
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=True, blocked=False,
                summary=f"[执行] {action_type} 读取文本 {value!r}",
                data=value,  # 直接返回字符串，便于下游 {{nodes.<id>.output}}
            )

        # 其余动作需要 pyautogui 真实操作（lazy import）
        try:
            import pyautogui
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"pyautogui 不可用：{e}", error=str(e),
                summary=f"[错误] {action_type} pyautogui 不可用",
            )

        try:
            if action_type == "ui_click_element":
                button = str(params.get("button", "click")).lower()
                cx, cy = res.center
                if button == "double":
                    pyautogui.doubleClick(cx, cy)
                elif button == "right":
                    pyautogui.rightClick(cx, cy)
                else:
                    pyautogui.click(cx, cy)
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=True, blocked=False,
                    summary=f"[执行] {action_type} 点击元素 ({cx:.0f},{cy:.0f})",
                    data={"selector": selector.to_dict(), "center": list(res.center),
                          "button": button},
                )
            elif action_type == "ui_set_text":
                text = str(params.get("text", ""))
                cx, cy = res.center
                pyautogui.click(cx, cy)        # 先聚焦
                pyautogui.write(text, interval=0.02)
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=True, blocked=False,
                    summary=f"[执行] {action_type} 在元素输入文本 {text!r}",
                    data={"selector": selector.to_dict(), "center": list(res.center),
                          "text": text},
                )
            elif action_type == "ui_wait_element":
                state = str(params.get("state", "present")).lower()
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=True, blocked=False,
                    summary=f"[执行] {action_type} 等待元素(state={state})达成",
                    data={"selector": selector.to_dict(), "state": state,
                          "center": list(res.center)},
                )
            else:
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=True,
                    reason=f"未知 UI 动作：{action_type}",
                    summary=f"[错误] 未知 UI 动作 {action_type}",
                )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=False,
                reason=f"执行出错：{e}", error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

    @staticmethod
    def _parse_bounds(raw) -> "Optional[tuple]":
        """把 [x0,y0,x1,y1] 解析为边界元组；非法/缺省返回 None（不检查）。"""
        if raw is None:
            return None
        if isinstance(raw, (list, tuple)) and len(raw) == 4:
            try:
                return tuple(int(x) for x in raw)
            except (TypeError, ValueError):
                return None
        return None

    def _dry_run(self, action_type, selector, params, bounds) -> ExecResult:
        """dry_run 模式：用 F025 mock 树验证选择器可锚定，绝不触真实系统。"""
        obs = UIAObserver(dry_run=True)

        if action_type == "ui_wait_element":
            state = str(params.get("state", "present")).lower()
            try:
                res = resolve_selector(selector, observer=obs, bounds=bounds)
                found = True
            except SelectorError:
                found = False
            ok = (found and state != "absent") or ((not found) and state == "absent")
            if ok:
                summary = (f"[dry_run] {action_type} 将等待元素(state={state})达成"
                           + (f"（已锚定中心 {res.center}）" if found else
                              "（目标不存在，符合 absent）"))
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=False,
                    reason="dry_run 模式未真实等待",
                    summary=summary,
                    data={"selector": selector.to_dict(), "state": state, "found": found},
                )
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"dry_run 等待超时：state={state} 但元素 found={found}",
                summary=f"[dry_run] {action_type} 等待超时",
            )

        # 其余 ui 动作：用 mock 树 resolve 验证可锚定
        try:
            res = resolve_selector(selector, observer=obs, bounds=bounds)
        except SelectorError as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"[dry_run] 选择器无法锚定：{e}",
                summary=f"[dry_run] {action_type} 选择器无法锚定 —— {e}",
            )
        if action_type == "ui_get_text":
            data = res.element.value  # 字符串，便于下游 {{nodes.<id>.output}} 引用
        elif action_type == "ui_set_text":
            data = {"selector": selector.to_dict(), "center": list(res.center),
                    "text": str(params.get("text", ""))}
        else:  # ui_click_element
            data = {"selector": selector.to_dict(), "center": list(res.center),
                    "button": str(params.get("button", "click")).lower()}
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=False,
            reason="dry_run 模式未真实执行 UI 动作",
            summary=f"[dry_run] 将执行 {action_type} 于元素 {selector.to_dict()} (中心 {res.center})",
            data=data,
        )

    # ------------------------------------------------------------------
    # 窗口管理动作（F028）
    # ------------------------------------------------------------------
    @staticmethod
    def _list_window_names(obs):
        """从 observer 树中收集顶层窗口名（role == 'window'）。"""
        try:
            tree = obs.get_tree()
        except Exception:
            return []
        return [el.name for el in tree if el.role == "window"]

    @staticmethod
    def _find_window(obs, name):
        """在 observer 树中按 name 匹配窗口（精确优先，模糊回退包含）。

        返回 (window_handle, matched_name)，未匹配返回 None。
        """
        try:
            tree = obs.get_tree()
        except Exception:
            return None
        windows = [el for el in tree if el.role == "window"]
        for el in windows:                      # 精确匹配
            if el.name == name:
                return (el.window_handle, el.name)
        for el in windows:                      # 模糊匹配（包含）
            if name and name in el.name:
                return (el.window_handle, el.name)
        return None

    def _execute_window(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        """窗口管理动作（F028）：激活/最小化/最大化/关闭/枚举/等待窗口。

        统一经 F025 UIAObserver 的窗口层：dry_run 用 mock 树，真实模式
        lazy import pywinauto 操作窗口；dry_run 全程绝不 import pywinauto。
        """
        from ai_shadowbot.uia_observer import UIAObserver

        # 枚举窗口不需要 window 参数
        if action_type == "ui_list_windows":
            obs = UIAObserver(dry_run=dry_run)
            names = self._list_window_names(obs)
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=(not dry_run), blocked=False,
                summary=f"[{'执行' if not dry_run else 'dry_run'}] {action_type} 枚举到 {len(names)} 个窗口",
                data=names,  # 列表，便于下游 {{nodes.<id>.output}} 引用
            )

        window_name = params.get("window")
        if not window_name:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"{action_type} 缺少 window 参数",
                summary=f"[错误] {action_type} 缺少 window",
            )

        obs = UIAObserver(dry_run=dry_run)
        matched = self._find_window(obs, window_name)
        if matched is None:
            # 等待"窗口消失"(state=absent) 时，目标本就不应存在 → 视为达成
            if action_type == "ui_wait_window" and \
                    str(params.get("state", "present")).lower() == "absent":
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=False,
                    reason="dry_run 模式未真实等待窗口",
                    summary=f"[dry_run] {action_type} 窗口(state=absent)达成（本就不存在）",
                    data={"window": window_name, "state": "absent", "found": False},
                )
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"未找到窗口：{window_name!r}",
                summary=f"[错误] {action_type} 窗口未找到 —— {window_name!r}",
            )

        # 等待窗口出现/消失
        if action_type == "ui_wait_window":
            state = str(params.get("state", "present")).lower()
            found = matched is not None
            ok = (found and state != "absent") or ((not found) and state == "absent")
            if ok:
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=False,
                    reason="dry_run 模式未真实等待窗口",
                    summary=f"[dry_run] {action_type} 窗口(state={state})达成: {matched[1]!r}",
                    data={"window": matched[1], "state": state, "found": found},
                )
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"dry_run 等待超时：state={state} 但窗口 found={found}",
                summary=f"[dry_run] {action_type} 等待窗口超时",
            )

        # dry_run：仅验证窗口可寻址，不触真实系统
        if dry_run:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实操作窗口",
                summary=f"[dry_run] 将执行 {action_type} 于窗口 {matched[1]!r}",
                data={"window": matched[1], "handle": matched[0]},
            )

        # 真实模式：lazy import pywinauto 操作窗口
        try:
            from pywinauto import Application
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"pywinauto 不可用：{e}", error=str(e),
                summary=f"[错误] {action_type} pywinauto 不可用",
            )
        try:
            hwnd = matched[0]
            app = Application(backend="uia").connect(handle=hwnd)
            win = app.window(handle=hwnd)
            if action_type == "ui_activate_window":
                win.set_focus()
            elif action_type == "ui_minimize_window":
                win.minimize()
            elif action_type == "ui_maximize_window":
                win.maximize()
            elif action_type == "ui_close_window":
                win.close()
            else:
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=True,
                    reason=f"未知窗口动作：{action_type}",
                    summary=f"[错误] 未知窗口动作 {action_type}",
                )
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=True, blocked=False,
                summary=f"[执行] {action_type} 窗口 {matched[1]!r}",
                data={"window": matched[1], "handle": hwnd},
            )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=False,
                reason=f"执行出错：{e}", error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

    # ------------------------------------------------------------------
    # 模板匹配定位（F029）
    # ------------------------------------------------------------------
    def _execute_template(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        """模板匹配定位（F029）：在截图里找一张小图，返回坐标（像素级定位通道）。

        - 参数：template（必填，小图路径）、threshold（默认 0.8）、region（可选 [x,y,w,h]）、
          screenshot（可选，指定截图路径；给定则用它匹配，否则 dry_run 用 mock、真实模式截活屏）。
        - 只做「定位」不点击；匹配结果 center 可喂给后续 ui_click_element 等动作。
        - 铁律：dry_run 用给定 screenshot 或 make_mock_screen，绝不截活屏。
        """
        from ai_shadowbot.image_matcher import (
            load_image, match_template, make_mock_screen,
        )

        template_path = params.get("template")
        if not template_path:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason="ui_template_match 缺少 template 参数",
                summary="[错误] ui_template_match 缺少 template",
            )
        try:
            template = load_image(template_path)
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"模板图像加载失败：{e}", error=str(e),
                summary=f"[错误] {action_type} 模板加载失败 —— {e}",
            )

        try:
            threshold = float(params.get("threshold", 0.8))
        except (TypeError, ValueError):
            threshold = 0.8
        region = self._parse_bounds(params.get("region"))  # 复用 [x,y,w,h]

        # 获取搜索截图：优先给定 screenshot 参数（测试/可复现）；
        # 否则 dry_run 用确定性 mock，真实模式才截活屏。
        screenshot_param = params.get("screenshot")
        if screenshot_param:
            try:
                screenshot = load_image(screenshot_param)
            except Exception as e:
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=True,
                    reason=f"截图加载失败：{e}", error=str(e),
                    summary=f"[错误] {action_type} 截图加载失败 —— {e}",
                )
        elif dry_run:
            # 确定性 mock：把模板贴在 (100,100)，生成截图，保证可复现
            screenshot, _known = make_mock_screen(template, (100, 100))
        else:
            # 真实模式截活屏（lazy import pyautogui / numpy）
            try:
                import pyautogui
                import numpy as np
                buf = pyautogui.screenshot()
                screenshot = np.asarray(buf)
            except Exception as e:
                return ExecResult(
                    action=Action(type=action_type, params=params),
                    performed=False, blocked=True,
                    reason=f"截屏失败/pyautogui 不可用：{e}", error=str(e),
                    summary=f"[错误] {action_type} 截屏不可用",
                )

        result = match_template(screenshot, template, threshold=threshold, region=region)
        if result is None:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"模板未匹配（置信度 < {threshold}）",
                summary=f"[错误] {action_type} 模板未找到",
            )
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=(not dry_run), blocked=False,
            summary=(f"[{'执行' if not dry_run else 'dry_run'}] {action_type} "
                     f"匹配于 {result.center}，置信度 {result.confidence:.2f}"),
            data=result.to_dict(),  # 含 center，便于下游 {{nodes.<id>.output}} 引用
        )

    # ------------------------------------------------------------------
    # 元素拾取器（F030）
    # ------------------------------------------------------------------
    def _execute_pick(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        """元素拾取器（F030）：给定屏幕坐标反查其下最内层元素，生成可复用选择器。

        - 参数：x / y（必填，屏幕坐标）、capture_template（可选 bool，真实模式截元素区域图）。
        - 输出 selector dict：直接喂给 F026/F027 的 ui_* 节点参数（window/role/name/
          automation_id/index），实现"拾取即生成节点属性"的影刀式体验。
        - 铁律：dry_run 用 mock 树 + 给定坐标，绝不 import pywinauto/pyautogui。
        """
        from ai_shadowbot.uia_picker import pick_at, capture_template, PickError

        # 1. 取坐标（必填）
        try:
            px = int(params["x"])
            py = int(params["y"])
        except (KeyError, TypeError, ValueError):
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"{action_type} 缺少合法 x/y 坐标参数",
                summary=f"[错误] {action_type} 缺少 x/y",
            )

        # 2. 反查坐标下元素 → 生成选择器
        obs = UIAObserver(dry_run=dry_run)
        try:
            picked = pick_at(px, py, observer=obs)
        except PickError as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"拾取失败：{e}",
                summary=f"[错误] {action_type} 拾取失败 —— {e}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=params),
                performed=False, blocked=True,
                reason=f"拾取出错：{e}", error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

        data = picked.to_dict()  # {selector, element, window, x, y}

        # 3. 可选：真实模式截取元素区域模板（dry_run 不截屏）
        if str(params.get("capture_template", "")).lower() in ("1", "true", "yes"):
            try:
                template_b64 = capture_template(picked.element.get("rect", {}),
                                                observer=obs, dry_run=dry_run)
                if template_b64 is not None:
                    data["template"] = template_b64
                else:
                    data["template_rect"] = picked.element.get("rect")
            except PickError as e:
                # 截屏依赖不可用 → 降级为仅返回 rect，不阻断拾取本身
                data["template_rect"] = picked.element.get("rect")
                data["template_error"] = str(e)

        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=(not dry_run), blocked=False,
            summary=(f"[{'执行' if not dry_run else 'dry_run'}] {action_type} "
                     f"拾取于 ({px},{py}) → 选择器 {picked.selector}"),
            data=data,  # selector 经 _node_outputs 注册，下游 {{nodes.<id>.output}} 可引用
        )
