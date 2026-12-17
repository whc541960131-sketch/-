"""F035 测试：浏览器 DOM 级自动化（Playwright 通道）。

验证：
- dry_run 返回确定性 mock，绝不启动浏览器 / import playwright
- 真实模式 playwright 缺失 → 清晰 blocked（沙箱无浏览器）
- selector 必填 / selector_type 仅 css|xpath 校验
- 数据流：browser_dom_extract 的 data 是字符串，可经 {{nodes.<id>.output}} 引用
- guardrails 摘要分支
"""
import sys

from ai_shadowbot.guardrails import Guardrails
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.workflow import Workflow, Node, NodeType
from ai_shadowbot.actions import ALLOWED_ACTION_TYPES


def _make_engine(dry_run=True):
    g = Guardrails(strategy="skip")
    e = Executor(guardrails=g, dry_run=dry_run)
    return Engine(executor=e, guardrails=g, dry_run=dry_run)


def _wf(action_type, params, node_id="b1"):
    return Workflow(
        id="wf", name="t",
        nodes=[
            Node(id="start", type=NodeType.start, next=node_id),
            Node(id=node_id, type=NodeType.atomic, next="end",
                  params={"atomic_action": action_type, **params}),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


def _node(res, nid="b1"):
    return [n for n in res.node_logs if n.node_id == nid][0]


# --- 1. 类型入白名单 ----------------------------------------------------
def test_dom_types_in_allowlist():
    for t in ["browser_dom_click", "browser_dom_fill", "browser_dom_extract"]:
        assert t in ALLOWED_ACTION_TYPES


# --- 2. click dry_run ---------------------------------------------------
def test_dom_click_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("browser_dom_click", {"selector": "#btn", "selector_type": "css"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data["selector"] == "#btn"


# --- 3. fill dry_run ----------------------------------------------------
def test_dom_fill_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("browser_dom_fill", {"selector": "//input", "selector_type": "xpath", "value": "abc"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data["value"] == "abc"


# --- 4. extract dry_run（数据流字符串）--------------------------------
def test_dom_extract_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("browser_dom_extract", {"selector": ".title"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == "dry_run extracted text"


# --- 5. 缺 selector → 清晰 blocked -------------------------------------
def test_dom_missing_selector():
    eng = _make_engine()
    res = eng.dry_run(_wf("browser_dom_click", {}))  # 缺 selector
    node = _node(res)
    assert node.status == "FAILED"
    assert "selector" in (node.error or node.action_result.reason)


# --- 6. selector_type 非法 → 清晰 blocked -----------------------------
def test_dom_bad_selector_type():
    eng = _make_engine()
    res = eng.dry_run(_wf("browser_dom_click", {"selector": "#x", "selector_type": "regex"}))
    node = _node(res)
    assert node.status == "FAILED"
    assert "selector_type" in (node.error or node.action_result.reason)


# --- 7. 真实模式 playwright 缺失 → 清晰 blocked -----------------------
def test_dom_real_no_playwright_blocked():
    from ai_shadowbot.browser_dom_worker import BrowserDomWorker
    saved = sys.modules.get("playwright", None)
    sys.modules["playwright"] = None  # 强制 import 失败
    try:
        res = BrowserDomWorker().execute("browser_dom_click", {"selector": "#x"}, dry_run=False)
        assert res.blocked is True
        assert "playwright" in res.reason.lower() or "Playwright" in res.reason
    finally:
        if saved is None:
            sys.modules.pop("playwright", None)
        else:
            sys.modules["playwright"] = saved


# --- 8. 数据流：extract 写入 _node_outputs -----------------------------
def test_dom_extract_registered():
    eng = _make_engine()
    res = eng.dry_run(_wf("browser_dom_extract", {"selector": ".t"}))
    assert eng._node_outputs.get("b1") == "dry_run extracted text"


# --- 9. guardrails 摘要分支 --------------------------------------------
def test_guardrails_summary_dom():
    from ai_shadowbot.actions import Action
    g = Guardrails(strategy="skip")
    s = g.summarize(Action(type="browser_dom_click", params={"selector": "#x", "selector_type": "css"}))
    assert "DOM" in s and "#x" in s


# --- 10. 引擎路由：BROWSER_DOM_ACTIONS 集合 ----------------------------
def test_engine_dom_actions_set():
    from ai_shadowbot.browser_dom_worker import BROWSER_DOM_ACTIONS
    assert BROWSER_DOM_ACTIONS == frozenset({
        "browser_dom_click", "browser_dom_fill", "browser_dom_extract",
    })
