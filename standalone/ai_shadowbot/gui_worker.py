"""GUI 辅助节点 worker（F032）：剪贴板 / 对话框 / 通知。

与 browser/excel/http/fs/ui worker 同构：引擎按 GUI_ACTIONS 集合路由到本模块。

设计铁律（与 F025~F030 一致）：
- **dry_run**：返回确定性 mock 结果，绝不 import 任何桌面/Tk/剪贴板库。
- **真实模式**：lazy import（pyperclip / tkinter / plyer），依赖缺失或环境无显示
  时转化为清晰 `blocked` / 降级结果，不崩溃。

本模块纯新增，不改动任何既有文件的逻辑。
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult

# 本 worker 负责的动作集合（引擎据此路由，避免与 ui_/fs_ 等前缀冲突）
GUI_ACTIONS = frozenset({
    "clipboard_read",
    "clipboard_write",
    "msgbox",
    "input_dialog",
    "notify",
})


class GUIWorker:
    """执行剪贴板 / 对话框 / 通知类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        """执行单个 gui_* 动作，返回 ExecResult。"""
        if action_type == "clipboard_read":
            return self._do_clipboard_read(params, dry_run)
        if action_type == "clipboard_write":
            return self._do_clipboard_write(params, dry_run)
        if action_type == "msgbox":
            return self._do_msgbox(params, dry_run)
        if action_type == "input_dialog":
            return self._do_input_dialog(params, dry_run)
        if action_type == "notify":
            return self._do_notify(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 GUI 动作：{action_type}",
            summary=f"[错误] 未知 GUI 动作 {action_type}",
        )

    # ---- 剪贴板 ----------------------------------------------------------
    def _do_clipboard_read(self, params: dict, dry_run: bool) -> ExecResult:
        if dry_run:
            return ExecResult(
                action=Action(type="clipboard_read", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实读取剪贴板",
                summary="[dry_run] 将读取剪贴板文本",
                data="dry_run clipboard content",  # 字符串，便于下游 {{nodes.<id>.output}}
            )
        try:
            import pyperclip  # lazy
            text = pyperclip.paste()
        except Exception as e:
            return ExecResult(
                action=Action(type="clipboard_read", params=params),
                performed=False, blocked=True,
                reason=f"剪贴板读取失败（pyperclip 不可用？）：{e}", error=str(e),
                summary="[错误] clipboard_read 失败",
            )
        return ExecResult(
            action=Action(type="clipboard_read", params=params),
            performed=True, blocked=False,
            summary=f"[执行] clipboard_read 读取 {len(text)} 字",
            data=text,
        )

    def _do_clipboard_write(self, params: dict, dry_run: bool) -> ExecResult:
        text = str(params.get("text", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="clipboard_write", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实写入剪贴板",
                summary=f"[dry_run] 将写入剪贴板：{text!r}",
                data={"text": text},
            )
        try:
            import pyperclip  # lazy
            pyperclip.copy(text)
        except Exception as e:
            return ExecResult(
                action=Action(type="clipboard_write", params=params),
                performed=False, blocked=True,
                reason=f"剪贴板写入失败（pyperclip 不可用？）：{e}", error=str(e),
                summary="[错误] clipboard_write 失败",
            )
        return ExecResult(
            action=Action(type="clipboard_write", params=params),
            performed=True, blocked=False,
            summary=f"[执行] clipboard_write 写入 {len(text)} 字",
            data={"text": text},
        )

    # ---- 对话框 ----------------------------------------------------------
    def _do_msgbox(self, params: dict, dry_run: bool) -> ExecResult:
        message = str(params.get("message", ""))
        title = str(params.get("title", "提示"))
        buttons = str(params.get("buttons", "ok")).lower()
        if dry_run:
            return ExecResult(
                action=Action(type="msgbox", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实弹窗",
                summary=f"[dry_run] 将弹窗 msgbox：{title!r}/{message!r} buttons={buttons}",
                data={"button": "ok", "mock": True},
            )
        try:
            import tkinter as tk  # lazy（本机无显示环境会抛 TclError）
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            if buttons == "yesno":
                clicked = messagebox.askyesno(title, message)
                res = "yes" if clicked else "no"
            elif buttons == "okcancel":
                clicked = messagebox.askokcancel(title, message)
                res = "ok" if clicked else "cancel"
            else:
                messagebox.showinfo(title, message)
                res = "ok"
            root.destroy()
        except Exception as e:
            return ExecResult(
                action=Action(type="msgbox", params=params),
                performed=False, blocked=True,
                reason=f"对话框弹出失败（环境无显示/Tk 不可用）：{e}", error=str(e),
                summary="[错误] msgbox 失败",
            )
        return ExecResult(
            action=Action(type="msgbox", params=params),
            performed=True, blocked=False,
            summary=f"[执行] msgbox 用户点击 {res!r}",
            data={"button": res},
        )

    def _do_input_dialog(self, params: dict, dry_run: bool) -> ExecResult:
        prompt = str(params.get("prompt", ""))
        title = str(params.get("title", "输入"))
        default = str(params.get("default", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="input_dialog", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实弹窗",
                summary=f"[dry_run] 将弹窗 input_dialog：{title!r}/{prompt!r}",
                data="dry_run_input",  # 字符串，便于下游 {{nodes.<id>.output}}
            )
        try:
            import tkinter as tk  # lazy
            from tkinter import simpledialog
            root = tk.Tk()
            root.withdraw()
            value = simpledialog.askstring(title, prompt, initialvalue=default)
            root.destroy()
        except Exception as e:
            return ExecResult(
                action=Action(type="input_dialog", params=params),
                performed=False, blocked=True,
                reason=f"输入对话框弹出失败（环境无显示/Tk 不可用）：{e}", error=str(e),
                summary="[错误] input_dialog 失败",
            )
        return ExecResult(
            action=Action(type="input_dialog", params=params),
            performed=True, blocked=False,
            summary=f"[执行] input_dialog 返回 {value!r}",
            data=value if value is not None else "",
        )

    # ---- 通知 ------------------------------------------------------------
    def _do_notify(self, params: dict, dry_run: bool) -> ExecResult:
        title = str(params.get("title", "通知"))
        message = str(params.get("message", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="notify", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实发送通知",
                summary=f"[dry_run] 将发送通知：{title!r}/{message!r}",
                data={"title": title, "message": message, "mock": True},
            )
        # 真实模式：优先 plyer，不可用则降级为"已记录"（best-effort）
        try:
            from plyer import notification  # lazy
            notification.notify(title=title, message=message)
            return ExecResult(
                action=Action(type="notify", params=params),
                performed=True, blocked=False,
                summary=f"[执行] notify 发送：{title!r}",
                data={"title": title, "message": message},
            )
        except Exception as e:
            # 通知是 best-effort，后端缺失不阻断流程
            return ExecResult(
                action=Action(type="notify", params=params),
                performed=False, blocked=False,
                reason=f"notify 后端不可用（plyer 缺失？），已跳过：{e}",
                summary=f"[执行] notify 跳过（无后端）：{title!r}",
                data={"title": title, "message": message, "skipped": True},
            )
