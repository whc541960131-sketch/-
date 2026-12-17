"""手机自动化节点 worker（F040）：ADB 控制安卓设备。

设计铁律（与 F016/F017/F019/F036 一致）：
- **dry_run**：返回确定性 mock 结果，绝不连接设备。
- **真实模式**：调用 adb 命令行（subprocess）；adb 不可用或设备无响应时返回 blocked。

动作覆盖影刀手机自动化：点击、输入文本、滑动、截图、安装、启动 App。
"""
from __future__ import annotations

import subprocess
from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult


# 本 worker 负责的动作集合（引擎据此路由）
ADB_ACTIONS = frozenset({
    "adb_collect_market",
    "adb_tap",
    "adb_input_text",
    "adb_swipe",
    "adb_screenshot",
    "adb_install",
    "adb_launch",
})


def _adb(args: list, timeout: int = 30) -> str:
    """执行 adb 命令，返回标准输出。"""
    try:
        out = subprocess.run(
            ["adb"] + args, capture_output=True, text=True, timeout=timeout
        )
    except FileNotFoundError:
        raise RuntimeError("未找到 adb 命令（请安装 Android SDK Platform-Tools）")
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "adb 执行失败")
    return out.stdout


class ADBWorker:
    """执行 ADB 手机自动化类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool, should_stop=None, report_progress=None) -> ExecResult:
        if action_type == "adb_collect_market":
            action = Action(type=action_type, params=params)
            if dry_run:
                count = params.get("count", 1)
                quantity = f"{count} 件" if count else "不限件数"
                return ExecResult(action=action, performed=False,
                                  summary=f"[dry_run] 采集{params.get('brand') or '爱马仕'}箱包，{quantity}")
            from pathlib import Path
            from ai_shadowbot.market_collector import MarketCollector

            try:
                limit = int(params.get("count", 1))
                if limit < 0:
                    raise ValueError("采集件数不能为负数，0 表示持续采集")
                output = Path(params.get("output") or "market-captures")
                summary = MarketCollector(params.get("device", ""), output, should_stop, params.get("brand") or "爱马仕", report_progress).run(limit, resume_market=params.get("resume_market", False),
                                          today_only=params.get("today_only", False))
                return ExecResult(action=action, performed=True, summary=summary)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                return ExecResult(action=action, performed=False, blocked=True, reason=str(exc),
                                  summary=f"采集停止：{exc}")
        if action_type == "adb_tap":
            return self._do_tap(params, dry_run)
        if action_type == "adb_input_text":
            return self._do_input_text(params, dry_run)
        if action_type == "adb_swipe":
            return self._do_swipe(params, dry_run)
        if action_type == "adb_screenshot":
            return self._do_screenshot(params, dry_run)
        if action_type == "adb_install":
            return self._do_install(params, dry_run)
        if action_type == "adb_launch":
            return self._do_launch(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 ADB 动作：{action_type}",
            summary=f"[错误] 未知 ADB 动作 {action_type}",
        )

    def _serial(self, params: dict) -> list:
        ser = str(params.get("device", "") or params.get("serial", "")).strip()
        return ["-s", ser] if ser else []

    def _do_tap(self, params: dict, dry_run: bool) -> ExecResult:
        x = params.get("x")
        y = params.get("y")
        if x is None or y is None:
            return ExecResult(
                action=Action(type="adb_tap", params=params),
                performed=False, blocked=True,
                reason="adb_tap 缺少 x/y",
                summary="[错误] adb_tap 缺少坐标",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="adb_tap", params=params),
                performed=False,
                data={"mock": True, "x": x, "y": y},
                summary=f"[dry_run] 将在 ({x},{y}) 点击",
            )
        try:
            _adb(self._serial(params) + ["shell", "input", "tap", str(x), str(y)])
            return ExecResult(
                action=Action(type="adb_tap", params=params),
                performed=True, data={"x": x, "y": y},
                summary=f"[成功] 点击 ({x},{y})",
            )
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="adb_tap", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )

    def _do_input_text(self, params: dict, dry_run: bool) -> ExecResult:
        text = str(params.get("text", ""))
        if not text:
            return ExecResult(
                action=Action(type="adb_input_text", params=params),
                performed=False, blocked=True,
                reason="adb_input_text 缺少 text",
                summary="[错误] adb_input_text 缺少 text",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="adb_input_text", params=params),
                performed=False, data={"mock": True, "text": text},
                summary=f"[dry_run] 将输入文本：{text[:40]}",
            )
        try:
            _adb(self._serial(params) + ["shell", "input", "text", text])
            return ExecResult(
                action=Action(type="adb_input_text", params=params),
                performed=True, data={"text": text},
                summary=f"[成功] 输入文本",
            )
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="adb_input_text", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )

    def _do_swipe(self, params: dict, dry_run: bool) -> ExecResult:
        x1, y1 = params.get("x1"), params.get("y1")
        x2, y2 = params.get("x2"), params.get("y2")
        if None in (x1, y1, x2, y2):
            return ExecResult(
                action=Action(type="adb_swipe", params=params),
                performed=False, blocked=True,
                reason="adb_swipe 缺少 x1/y1/x2/y2",
                summary="[错误] adb_swipe 缺少坐标",
            )
        duration = int(params.get("duration", 300))
        if dry_run:
            return ExecResult(
                action=Action(type="adb_swipe", params=params),
                performed=False,
                data={"mock": True, "from": [x1, y1], "to": [x2, y2]},
                summary=f"[dry_run] 将从 ({x1},{y1}) 滑动到 ({x2},{y2})",
            )
        try:
            _adb(self._serial(params) + ["shell", "input", "swipe",
                 str(x1), str(y1), str(x2), str(y2), str(duration)])
            return ExecResult(
                action=Action(type="adb_swipe", params=params),
                performed=True, data={"from": [x1, y1], "to": [x2, y2]},
                summary=f"[成功] 滑动",
            )
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="adb_swipe", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )

    def _do_screenshot(self, params: dict, dry_run: bool) -> ExecResult:
        path = str(params.get("path", ""))
        if not path:
            return ExecResult(
                action=Action(type="adb_screenshot", params=params),
                performed=False, blocked=True,
                reason="adb_screenshot 缺少 path",
                summary="[错误] adb_screenshot 缺少 path",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="adb_screenshot", params=params),
                performed=False, data={"mock": True, "path": path},
                summary=f"[dry_run] 将截图保存至 {path}",
            )
        try:
            _adb(self._serial(params) + ["shell", "screencap", "-p", "/sdcard/_shot.png"])
            _adb(self._serial(params) + ["pull", "/sdcard/_shot.png", path])
            _adb(self._serial(params) + ["shell", "rm", "/sdcard/_shot.png"])
            return ExecResult(
                action=Action(type="adb_screenshot", params=params),
                performed=True, data={"path": path},
                summary=f"[成功] 截图 → {path}",
            )
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="adb_screenshot", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )

    def _do_install(self, params: dict, dry_run: bool) -> ExecResult:
        apk = str(params.get("apk_path", ""))
        if not apk:
            return ExecResult(
                action=Action(type="adb_install", params=params),
                performed=False, blocked=True,
                reason="adb_install 缺少 apk_path",
                summary="[错误] adb_install 缺少 apk_path",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="adb_install", params=params),
                performed=False, data={"mock": True, "apk": apk},
                summary=f"[dry_run] 将安装 {apk}",
            )
        try:
            out = _adb(self._serial(params) + ["install", "-r", apk])
            return ExecResult(
                action=Action(type="adb_install", params=params),
                performed=True, data={"apk": apk, "output": out.strip()},
                summary=f"[成功] 安装 {apk}",
            )
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="adb_install", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )

    def _do_launch(self, params: dict, dry_run: bool) -> ExecResult:
        pkg = str(params.get("package", ""))
        if not pkg:
            return ExecResult(
                action=Action(type="adb_launch", params=params),
                performed=False, blocked=True,
                reason="adb_launch 缺少 package",
                summary="[错误] adb_launch 缺少 package",
            )
        activity = str(params.get("activity", "")) or None
        if dry_run:
            return ExecResult(
                action=Action(type="adb_launch", params=params),
                performed=False, data={"mock": True, "package": pkg},
                summary=f"[dry_run] 将启动 {pkg}",
            )
        try:
            comp = f"{pkg}/{activity}" if activity else f"{pkg}"
            _adb(self._serial(params) + ["shell", "monkey", "-p", pkg, "-c",
                 "android.intent.category.LAUNCHER", "1"])
            return ExecResult(
                action=Action(type="adb_launch", params=params),
                performed=True, data={"package": pkg},
                summary=f"[成功] 启动 {pkg}",
            )
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="adb_launch", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
