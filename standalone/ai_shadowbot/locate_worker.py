"""GW1.3 AI 智能元素定位 worker —— 自然语言描述 → UI 元素坐标。

动作：ai_locate（params: desc / method=uia|vision|auto / screenshot_b64 可选）

定位通道（按 method 选择）：
  - uia    ：uia_selector.resolve_selector（F025/F026 无障碍树 + 选择器），
            以 desc 作为 name 模糊匹配，返回元素中心坐标。
  - vision ：VisionLocator.vision_resolve（F005 视觉坐标），
            需 screenshot_b64 与 LLM key；无 key 降级返回候选提示。
  - auto   ：先 uia，失败回退 vision；再失败返回 blocked + 候选列表。

铁律（与其余 worker 一致）：
  - dry_run 返回确定性 mock，绝不触达真实屏幕/视觉模型。
  - 真实模式 lazy import pywinauto / PIL / vision，依赖缺失时优雅 blocked。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult


LOCATE_ACTIONS = frozenset({
    "ai_locate",
})


class LocateWorker:
    """AI 智能元素定位执行器（GW1.3）。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "ai_locate":
            return self._do_locate(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知定位动作：{action_type}",
            summary=f"[错误] 未知定位动作 {action_type}",
        )

    # ------------------------------------------------------------------
    # 定位主入口
    # ------------------------------------------------------------------

    def _do_locate(self, params: dict, dry_run: bool) -> ExecResult:
        desc = str(params.get("desc", "")).strip()
        if not desc:
            return ExecResult(
                action=Action(type="ai_locate", params=params),
                performed=False, blocked=True,
                reason="ai_locate 缺少 desc（自然语言元素描述）",
                summary="[错误] ai_locate 缺少 desc",
            )
        method = str(params.get("method", "auto")).lower()
        screenshot_b64 = params.get("screenshot_b64") or ""

        if dry_run:
            return ExecResult(
                action=Action(type="ai_locate", params=params),
                performed=False,
                data={"x": 0, "y": 0, "confidence": 0.0,
                      "method": method, "mock": True},
                summary=f"[dry_run] 将定位：{desc}（method={method}）",
            )

        candidates: List[Dict[str, Any]] = []
        last_err = ""

        # 1) uia 通道
        if method in ("uia", "auto"):
            try:
                r = self._locate_via_uia(desc)
                if r is not None:
                    return self._ok(r, method="uia")
            except Exception as e:  # noqa: BLE001
                last_err = f"uia 定位失败：{e}"
                candidates.append({"method": "uia", "error": str(e)})

        # 2) vision 通道（需截图 + key；无则记录候选提示）
        if method in ("vision", "auto"):
            if not screenshot_b64:
                if method == "vision":
                    last_err = "vision 定位需要 screenshot_b64 参数"
                candidates.append({"method": "vision",
                                   "error": "缺少 screenshot_b64"})
            else:
                try:
                    r = self._locate_via_vision(desc, screenshot_b64)
                    if r is not None:
                        return self._ok(r, method="vision")
                except Exception as e:  # noqa: BLE001
                    last_err = f"vision 定位失败：{e}"
                    candidates.append({"method": "vision", "error": str(e)})

        # 3) 未命中 → blocked + 候选列表
        return ExecResult(
            action=Action(type="ai_locate", params=params),
            performed=False, blocked=True,
            reason=last_err or f"未定位到元素：{desc}",
            data={"candidates": candidates},
            summary=f"[blocked] 未定位到元素：{desc}",
        )

    # ------------------------------------------------------------------
    # 通道实现
    # ------------------------------------------------------------------

    def _locate_via_uia(self, desc: str) -> Optional[Dict[str, Any]]:
        """uia_selector 通道：desc → name 模糊匹配，返回中心坐标。"""
        from ai_shadowbot.uia_observer import UIAObserver
        from ai_shadowbot.uia_selector import UIASelector, resolve_selector

        observer = UIAObserver(dry_run=False)
        sel = UIASelector(name=desc, index=0)
        try:
            resolved = resolve_selector(sel, observer=observer, retries=1)
        except Exception:  # noqa: BLE001
            # 精确失败 → 用窗口名再试（desc 可能指窗口）
            sel2 = UIASelector(window=desc, index=0)
            resolved = resolve_selector(sel2, observer=observer, retries=1)
        cx, cy = resolved.center
        return {
            "x": int(round(cx)), "y": int(round(cy)),
            "label": desc, "confidence": 0.9,
        }

    def _locate_via_vision(
        self, desc: str, screenshot_b64: str,
    ) -> Optional[Dict[str, Any]]:
        """vision 通道：desc + 截图 → 视觉定位坐标。"""
        import base64

        from ai_shadowbot.config import Config
        from ai_shadowbot.vision import VisionLocator

        config = Config.from_env()
        locator = VisionLocator(config)
        try:
            shot = base64.b64decode(screenshot_b64)
        except Exception:  # noqa: BLE001
            return None
        return locator.vision_resolve(shot, desc)

    def _ok(self, loc: Dict[str, Any], method: str) -> ExecResult:
        return ExecResult(
            action=Action(type="ai_locate", params={"desc": loc.get("label", ""),
                                                    "method": method}),
            performed=True,
            data={"x": loc.get("x", 0), "y": loc.get("y", 0),
                  "confidence": loc.get("confidence", 1.0),
                  "method": method},
            summary=f"[成功] 定位「{loc.get('label', '')}」→ ({loc.get('x', 0)},{loc.get('y', 0)})",
        )
