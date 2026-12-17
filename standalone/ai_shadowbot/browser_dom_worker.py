"""浏览器 DOM 级自动化 worker（F035）：基于 Playwright 的 CSS/XPath 选择器操作。

与坐标级 browser_worker（F015，依赖外部 Bridge:16789）互补：DOM 级选择器操作
比坐标更稳健（页面布局变化不失效）。

设计铁律（与 F025~F033 一致）：
- **dry_run**：返回确定性 mock 结果，绝不启动浏览器 / import playwright。
- **真实模式**：lazy import playwright（chromium），依赖缺失清晰 `blocked`。
"""
from __future__ import annotations

from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult

# 本 worker 负责的动作集合（引擎按前缀 browser_dom_ 路由）
BROWSER_DOM_ACTIONS = frozenset({
    "browser_dom_click",
    "browser_dom_fill",
    "browser_dom_extract",
})


class BrowserDomWorker:
    """执行 DOM 级浏览器动作（Playwright 通道）。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "browser_dom_click":
            return self._do_click(params, dry_run)
        if action_type == "browser_dom_fill":
            return self._do_fill(params, dry_run)
        if action_type == "browser_dom_extract":
            return self._do_extract(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 DOM 浏览器动作：{action_type}",
            summary=f"[错误] 未知 DOM 浏览器动作 {action_type}",
        )

    # ---- helpers -------------------------------------------------------
    @staticmethod
    def _resolve_selector(params: dict):
        """返回 (selector, selector_type)，校验必填 selector。"""
        sel = params.get("selector")
        if not sel:
            raise ValueError("browser_dom 动作缺少 selector 参数")
        stype = str(params.get("selector_type", "css")).lower()
        if stype not in ("css", "xpath"):
            raise ValueError(f"selector_type 仅支持 css/xpath，得到 {stype!r}")
        return sel, stype

    def _real_page(self, params: dict):
        """真实模式：lazy 启动/连接 Playwright 页面（沙箱无浏览器将抛错）。"""
        try:
            from playwright.sync_api import sync_playwright  # lazy
        except Exception as e:
            raise RuntimeError(f"Playwright 不可用（需 pip install playwright）：{e}")
        # 简易实现：启动一个 chromium 实例并打开 url（真实环境使用）
        url = params.get("url")
        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        if url:
            page.goto(url)
        return page, browser, pw

    # ---- 动作 ----------------------------------------------------------
    def _do_click(self, params: dict, dry_run: bool) -> ExecResult:
        try:
            sel, stype = self._resolve_selector(params)
        except ValueError as e:
            return ExecResult(
                action=Action(type="browser_dom_click", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[错误] browser_dom_click 参数错误 —— {e}",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="browser_dom_click", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实点击",
                summary=f"[dry_run] 将 DOM 点击 {stype} 选择器 {sel!r}",
                data={"selector": sel, "selector_type": stype},
            )
        try:
            page, browser, pw = self._real_page(params)
            if stype == "xpath":
                page.click(f"xpath={sel}")
            else:
                page.click(sel)
            browser.close(); pw.stop()
        except Exception as e:
            return ExecResult(
                action=Action(type="browser_dom_click", params=params),
                performed=False, blocked=True,
                reason=f"DOM 点击失败：{e}", error=str(e),
                summary=f"[错误] browser_dom_click —— {e}",
            )
        return ExecResult(
            action=Action(type="browser_dom_click", params=params),
            performed=True, blocked=False,
            summary=f"[执行] DOM 点击 {stype} 选择器 {sel!r}",
            data={"selector": sel, "selector_type": stype},
        )

    def _do_fill(self, params: dict, dry_run: bool) -> ExecResult:
        try:
            sel, stype = self._resolve_selector(params)
        except ValueError as e:
            return ExecResult(
                action=Action(type="browser_dom_fill", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[错误] browser_dom_fill 参数错误 —— {e}",
            )
        value = str(params.get("value", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="browser_dom_fill", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实输入",
                summary=f"[dry_run] 将向 {stype} 选择器 {sel!r} 填充 {value!r}",
                data={"selector": sel, "selector_type": stype, "value": value},
            )
        try:
            page, browser, pw = self._real_page(params)
            if stype == "xpath":
                page.fill(f"xpath={sel}", value)
            else:
                page.fill(sel, value)
            browser.close(); pw.stop()
        except Exception as e:
            return ExecResult(
                action=Action(type="browser_dom_fill", params=params),
                performed=False, blocked=True,
                reason=f"DOM 填充失败：{e}", error=str(e),
                summary=f"[错误] browser_dom_fill —— {e}",
            )
        return ExecResult(
            action=Action(type="browser_dom_fill", params=params),
            performed=True, blocked=False,
            summary=f"[执行] DOM 填充 {stype} 选择器 {sel!r} = {value!r}",
            data={"selector": sel, "selector_type": stype, "value": value},
        )

    def _do_extract(self, params: dict, dry_run: bool) -> ExecResult:
        try:
            sel, stype = self._resolve_selector(params)
        except ValueError as e:
            return ExecResult(
                action=Action(type="browser_dom_extract", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[错误] browser_dom_extract 参数错误 —— {e}",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="browser_dom_extract", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实提取",
                summary=f"[dry_run] 将提取 {stype} 选择器 {sel!r} 文本",
                data="dry_run extracted text",  # 字符串，便于下游 {{nodes.<id>.output}}
            )
        try:
            page, browser, pw = self._real_page(params)
            if stype == "xpath":
                text = page.text_content(f"xpath={sel}")
            else:
                text = page.text_content(sel)
            browser.close(); pw.stop()
        except Exception as e:
            return ExecResult(
                action=Action(type="browser_dom_extract", params=params),
                performed=False, blocked=True,
                reason=f"DOM 提取失败：{e}", error=str(e),
                summary=f"[错误] browser_dom_extract —— {e}",
            )
        return ExecResult(
            action=Action(type="browser_dom_extract", params=params),
            performed=True, blocked=False,
            summary=f"[执行] DOM 提取 {stype} 选择器 {sel!r} = {text!r}",
            data=text,
        )
