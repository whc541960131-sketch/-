"""TDD 红阶段：规划层（F001）测试。

覆盖：
  - function-calling tools schema 含全部 9 个原子动作（AC2 schema 对齐）
  - 多步分解（≥3 步）映射到已注册原语（AC2）
  - 规划幻觉（无法规划）安全降级：不编造动作，返回原因（AC3）
  - 模型返回非法/未知动作：schema 强校验拦截，不崩溃（AC1）
  - mock 模式：无需真实 API key 即可产出计划（驱动 dry_run 演示）

迁移知识：
  - 「动作生成 ≠ 动作执行」：planner 只负责"生成"，执行校验交给 guardrails/executor。
  - 「原子动作词汇表」：planner 输出只能落在白名单原子动作上。
"""
import pytest

from ai_shadowbot.actions import build_tool_schema
from ai_shadowbot.config import Config
from ai_shadowbot.planner import Planner, MockLLMClient, PlanResult


ALL_ACTION_NAMES = {
    "click", "double_click", "right_click", "type_text", "key_press",
    "screenshot", "wait", "open_app", "scroll",
    # F015: 浏览器
    "browser_navigate", "browser_click", "browser_type", "browser_screenshot",
    "browser_wait", "browser_scroll", "browser_extract_text",
    # F016: Excel/CSV
    "excel_read", "excel_write",
    # F017: HTTP
    "http_request", "http_get", "http_post", "http_put", "http_delete",
    # F019: 文件系统
    "fs_read", "fs_write", "fs_append", "fs_copy", "fs_move",
    "fs_delete", "fs_list", "fs_mkdir", "fs_exists", "fs_info",
    # F027: 元素级 UI 自动化（消费 F025/F026）
    "ui_click_element", "ui_set_text", "ui_get_text", "ui_wait_element",
    # F028: 窗口管理（消费 F025 窗口层）
    "ui_activate_window", "ui_minimize_window", "ui_maximize_window",
    "ui_close_window", "ui_list_windows", "ui_wait_window",
    # F029: 模板匹配定位（像素级定位通道，与 UIA 树互补）
    "ui_template_match",
    # F030: 元素拾取器（坐标 → 选择器，反向反查）
    "ui_pick",
    # F032: 剪贴板 / 对话框 / 通知（GUI 辅助节点）
    "clipboard_read", "clipboard_write", "msgbox", "input_dialog", "notify",
    # F033: 子流程节点
    "subflow",
    # F035: 浏览器 DOM 级自动化（Playwright 通道）
    "browser_dom_click", "browser_dom_fill", "browser_dom_extract",
    # F036: 办公节点包（Word/PDF/邮件）
    "word_read", "word_write", "pdf_read", "mail_send", "mail_read",
    # F037: 本地 OCR（RapidOCR 通道）
    "ocr_read",
    # F038: 数据库（sqlite 标准库 / mysql / postgres）
    "db_query", "db_execute", "db_insert", "db_transaction",
    # F039: FTP / SFTP / SSH
    "ftp_upload", "ftp_download", "ftp_list", "sftp_upload", "sftp_download",
    "ssh_run", "ssh_upload", "ssh_download",
    # F040: 手机自动化 ADB
    "adb_tap", "adb_input_text", "adb_swipe", "adb_screenshot", "adb_install", "adb_launch",
    # F041: 远程桌面 RDP
    "rdp_connect",
    # GW1.3: AI 智能元素定位
    "ai_locate",
    # GW5: 数据与时间工具（get_time/get_date/is_workday/log_print + 数据工具集）
    "get_time", "get_date", "is_workday", "log_print",
    "json_parse", "json_dump", "regex_match", "regex_replace",
    "base64_encode", "base64_decode", "zip_archive", "zip_extract",
    # GW6.1: 数据抓取
    "web_scrape",
    # GW6.2: AI 大语言模型节点
    "ai_call",
}


def test_tool_schema_contains_all_atomic_actions():
    tools = build_tool_schema()
    names = {t["function"]["name"] for t in tools}
    assert names == ALL_ACTION_NAMES
    # 每个 tool 都有合法 parameters.required
    for t in tools:
        assert "parameters" in t["function"]
        assert isinstance(t["function"]["parameters"]["required"], list)


def test_plan_two_steps_opens_notepad_and_types():
    mock = MockLLMClient([
        {"name": "open_app", "args": {"name": "notepad"}},
        {"name": "type_text", "args": {"text": "hello"}},
    ])
    p = Planner(Config(mock=True), llm_client=mock)
    r: PlanResult = p.plan("打开记事本并输入 hello")
    assert r.success is True
    assert len(r.actions) == 2
    assert r.actions[0].type == "open_app"
    assert r.actions[0].params["name"] == "notepad"
    assert r.actions[1].type == "type_text"
    assert r.actions[1].params["text"] == "hello"


def test_plan_three_steps():
    mock = MockLLMClient([
        {"name": "open_app", "args": {"name": "calc"}},
        {"name": "click", "args": {"x": 100, "y": 100}},
        {"name": "wait", "args": {"seconds": 1}},
    ])
    p = Planner(Config(mock=True), llm_client=mock)
    r = p.plan("打开计算器并点击然后等待")
    assert r.success is True
    assert len(r.actions) == 3
    assert {a.type for a in r.actions} == {"open_app", "click", "wait"}


def test_planning_hallucination_safe_degrade():
    # 模型未返回任何 tool_calls → 无法规划，安全降级
    mock = MockLLMClient([])
    p = Planner(Config(mock=True), llm_client=mock)
    r = p.plan("做一道量子料理并送到火星")
    assert r.success is False
    assert r.actions == []
    assert r.reason  # 必须给出非空原因，不得编造动作


def test_illegal_action_from_model_is_blocked_by_schema():
    # 模型幻觉出未知动作 → planner schema 强校验拦截，不崩溃
    mock = MockLLMClient([{"name": "launch_nukes", "args": {}}])
    p = Planner(Config(mock=True), llm_client=mock)
    r = p.plan("毁灭世界")
    assert r.success is False
    assert r.actions == []
    assert "未知" in r.reason or "白名单" in r.reason


def test_mock_mode_works_without_api_key():
    # 默认 mock 客户端带启发式：识别"打开X并输入Y"
    cfg = Config(mock=True)  # 无 api_key
    p = Planner(cfg)
    r = p.plan("打开记事本并输入 hello")
    assert r.success is True
    assert r.actions[0].type == "open_app"
    assert r.actions[1].type == "type_text"


def test_screenshot_context_accepted():
    # 截图上下文输入不报错（AC4 视觉闭环）
    mock = MockLLMClient([{"name": "screenshot", "args": {}}])
    p = Planner(Config(mock=True), llm_client=mock)
    r = p.plan("看一眼屏幕", screenshot_b64="iVBORw0KGgoAAAANSUhEUg==")
    assert r.success is True
    assert r.actions[0].type == "screenshot"


# ---------------------------------------------------------------------------
# GW6.2: ai_call AI 大语言模型节点
# ---------------------------------------------------------------------------

def test_ai_call_dry_run_returns_mock_text():
    """dry_run 返回确定性 mock 文本，绝不调用真实 LLM。"""
    from ai_shadowbot.ai_worker import AIActionWorker

    res = AIActionWorker().execute(
        "ai_call",
        {"model": "gpt-4o", "prompt": "总结这段文字", "system": "你是助手"},
        dry_run=True,
    )
    assert res.performed is False
    assert res.blocked is False
    assert res.data.startswith("[mock]")


def test_ai_call_missing_prompt_blocked():
    """缺少 prompt → blocked。"""
    from ai_shadowbot.ai_worker import AIActionWorker

    res = AIActionWorker().execute("ai_call", {"prompt": ""}, dry_run=False)
    assert res.blocked is True
    assert "prompt" in res.reason


def test_ai_call_no_api_key_blocked(monkeypatch):
    """真实模式无 LLM_API_KEY → 清晰 blocked（MockLLMClient 回退）。"""
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MOCK", raising=False)
    from ai_shadowbot.ai_worker import AIActionWorker

    res = AIActionWorker().execute(
        "ai_call", {"prompt": "你好"}, dry_run=False,
    )
    assert res.blocked is True
    assert "LLM_API_KEY" in res.reason


def test_ai_call_with_api_key_calls_complete(monkeypatch):
    """有 API key 时经 client.complete 返回文本。"""
    from ai_shadowbot.ai_worker import AIActionWorker

    monkeypatch.setenv("LLM_API_KEY", "dummy-key")
    monkeypatch.setenv("LLM_MOCK", "0")

    class FakeClient:
        def __init__(self, config):
            self.config = config

        def complete(self, messages, temperature=0.7, max_tokens=2000):
            assert messages[-1]["content"] == "总结这段文字"
            return "这是模型输出"

    # 注入 fake 客户端：模拟 OpenAIClient
    from ai_shadowbot.ai_worker import AIActionWorker as W
    w = W()
    import ai_shadowbot.config as cfg_mod
    orig = cfg_mod.Config.make_llm_client
    cfg_mod.Config.make_llm_client = lambda self: FakeClient(self)
    try:
        res = w.execute(
            "ai_call",
            {"prompt": "总结这段文字", "system": "你是助手", "max_tokens": 500},
            dry_run=False,
        )
    finally:
        cfg_mod.Config.make_llm_client = orig
    assert res.performed is True
    assert res.data == "这是模型输出"
