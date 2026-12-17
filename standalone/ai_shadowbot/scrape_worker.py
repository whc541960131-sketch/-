"""数据抓取 worker（GW6.1）：网页表格/列表 → 结构化数据。

与 browser_dom_worker 同构（Playwright 通道）：web_scrape 动作按
type（table/list/custom）抓取页面内容并返回结构化 `[{...}]` 数据。

设计铁律（与 F025~F036 一致）：
- **dry_run**：返回确定性 mock 结构化数据，绝不启动浏览器 / import playwright。
- **真实模式**：lazy import playwright（chromium），依赖缺失清晰 `blocked`。
"""
from __future__ import annotations

from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult

# 本 worker 负责的动作集合（引擎据此路由）
SCRAPE_ACTIONS = frozenset({
    "web_scrape",
})


class ScrapeWorker:
    """执行网页数据抓取动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "web_scrape":
            return self._do_web_scrape(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知抓取动作：{action_type}",
            summary=f"[错误] 未知抓取动作 {action_type}",
        )

    def _do_web_scrape(self, params: dict, dry_run: bool) -> ExecResult:
        url = str(params.get("url", ""))
        selector = str(params.get("selector", ""))
        scrape_type = str(params.get("type", "list")).lower()
        limit = int(params.get("limit", 100))
        if scrape_type not in ("table", "list", "custom"):
            return ExecResult(
                action=Action(type="web_scrape", params=params),
                performed=False, blocked=True,
                reason=f"type 仅支持 table/list/custom，得到 {scrape_type!r}",
                summary="[错误] web_scrape type 参数非法",
            )
        if not url:
            return ExecResult(
                action=Action(type="web_scrape", params=params),
                performed=False, blocked=True,
                reason="web_scrape 缺少 url 参数",
                summary="[错误] web_scrape 缺少 url",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="web_scrape", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实抓取网页",
                summary=f"[dry_run] 将抓取 {url}（type={scrape_type}）",
                data=[{"col": "dry_run"}],  # 结构化数据，便于下游 {{nodes.<id>.output}}
            )
        try:
            rows = self._scrape_with_playwright(
                url=url, selector=selector, scrape_type=scrape_type, limit=limit,
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="web_scrape", params=params),
                performed=False, blocked=True,
                reason=f"数据抓取失败（Playwright 不可用？）：{e}", error=str(e),
                summary="[错误] web_scrape 失败",
            )
        return ExecResult(
            action=Action(type="web_scrape", params=params),
            performed=True, blocked=False,
            summary=f"[执行] web_scrape 抓取 {len(rows)} 行",
            data=rows,
        )

    def _scrape_with_playwright(
        self, url: str, selector: str, scrape_type: str, limit: int
    ) -> list:
        """真实抓取：lazy import playwright 并返回结构化行列表。"""
        from playwright.sync_api import sync_playwright  # lazy

        pw = sync_playwright().start()
        try:
            browser = pw.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded")
            rows: list = []
            if scrape_type == "table":
                # 抓取 <table>：第一行作表头，后续行为记录
                tables = page.query_selector_all(selector or "table")
                for table in tables[:1]:
                    header_cells = table.query_selector_all("thead th, tr:first-child th, tr:first-child td")
                    headers = [c.inner_text().strip() for c in header_cells] or [
                        f"col_{i}" for i in range(3)
                    ]
                    body_rows = table.query_selector_all("tbody tr")
                    for tr in body_rows[:limit]:
                        cells = [c.inner_text().strip() for c in tr.query_selector_all("td")]
                        if len(cells) > len(headers):
                            cells = cells[: len(headers)]
                        record = {headers[i]: cells[i] if i < len(cells) else "" for i in range(len(headers))}
                        rows.append(record)
            elif scrape_type == "list":
                # 抓取 selector 匹配的元素列表，每项 {text}
                for el in page.query_selector_all(selector or "li")[:limit]:
                    rows.append({"text": el.inner_text().strip()})
            else:  # custom：按 selector 提取文本列表
                for el in page.query_selector_all(selector or "body")[:limit]:
                    rows.append({"text": el.inner_text().strip()})
            browser.close()
            return rows
        finally:
            try:
                pw.stop()
            except Exception:
                pass
