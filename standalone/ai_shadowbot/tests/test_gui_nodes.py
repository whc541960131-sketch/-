"""F032 测试：剪贴板 / 对话框 / 通知 节点。

验证：
- dry_run 返回确定性 mock，绝不 import 桌面/Tk/剪贴板库
- 真实模式依赖缺失（pyperclip 未装）时清晰 blocked
- 数据流：clipboard_read/input_dialog 的 data 是字符串，可经 {{nodes.<id>.output}} 引用
- guardrails 摘要分支存在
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


def _wf(action_type, params, node_id="g1"):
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


def _node(res, nid="g1"):
    return [n for n in res.node_logs if n.node_id == nid][0]


# --- 1. 类型注册入白名单 ------------------------------------------------
def test_gui_types_in_allowlist():
    for t in ["clipboard_read", "clipboard_write", "msgbox", "input_dialog", "notify"]:
        assert t in ALLOWED_ACTION_TYPES


# --- 2. clipboard_read dry_run ------------------------------------------
def test_clipboard_read_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("clipboard_read", {}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == "dry_run clipboard content"


# --- 3. clipboard_write dry_run -----------------------------------------
def test_clipboard_write_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("clipboard_write", {"text": "hello"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == {"text": "hello"}


# --- 4. msgbox dry_run --------------------------------------------------
def test_msgbox_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("msgbox", {"message": "确认?", "buttons": "yesno"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data["button"] == "ok"
    assert node.action_result.data["mock"] is True


# --- 5. input_dialog dry_run（数据流字符串）-----------------------------
def test_input_dialog_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("input_dialog", {"prompt": "名字?"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == "dry_run_input"


# --- 6. notify dry_run --------------------------------------------------
def test_notify_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("notify", {"title": "T", "message": "M"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data["mock"] is True


# --- 7. 缺必填参数被 guardrails 更早 BLOCK ------------------------------
def test_clipboard_write_missing_text():
    eng = _make_engine()
    res = eng.dry_run(_wf("clipboard_write", {}))  # 缺 text
    node = _node(res)
    assert node.status == "FAILED"
    assert node.error and "text" in node.error.lower()


# --- 8. 真实模式 clipboard_read 依赖缺失 → 清晰 blocked -----------------
def test_clipboard_read_real_no_dep_blocked():
    from ai_shadowbot.gui_worker import GUIWorker
    saved = sys.modules.get("pyperclip", None)
    sys.modules["pyperclip"] = None  # 强制 import 失败
    try:
        res = GUIWorker().execute("clipboard_read", {}, dry_run=False)
        assert res.blocked is True
        assert "剪贴板" in res.reason or "pyperclip" in res.reason
    finally:
        if saved is None:
            sys.modules.pop("pyperclip", None)
        else:
            sys.modules["pyperclip"] = saved


# --- 9. 数据流：clipboard_read 写入 _node_outputs -----------------------
def test_clipboard_read_registered_for_downstream():
    eng = _make_engine()
    res = eng.dry_run(_wf("clipboard_read", {}))
    # 引擎注册了输出，下游 {{nodes.g1.output}} 可引用（这里仅验证 data 存在）
    assert res.success is True
    assert eng._node_outputs.get("g1") == "dry_run clipboard content"


# --- 10. guardrails 摘要分支 --------------------------------------------
def test_guardrails_summary_branches():
    from ai_shadowbot.actions import Action
    from ai_shadowbot.guardrails import Guardrails
    g = Guardrails(strategy="skip")
    cases = {
        "clipboard_read": {},
        "clipboard_write": {"text": "x"},
        "msgbox": {"message": "m"},
        "input_dialog": {"prompt": "p"},
        "notify": {"message": "n"},
    }
    for t, p in cases.items():
        s = g.summarize(Action(type=t, params=p))
        assert t in s or "剪贴板" in s or "对话框" in s or "通知" in s or "输入" in s


# --- 11. 引擎路由：GUI_ACTIONS 集合包含全部 5 个 -------------------------
def test_engine_gui_actions_set():
    from ai_shadowbot.gui_worker import GUI_ACTIONS
    assert GUI_ACTIONS == frozenset({
        "clipboard_read", "clipboard_write", "msgbox", "input_dialog", "notify",
    })
