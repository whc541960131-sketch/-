"""F036 测试：Word / PDF / 邮件 节点包。

验证：
- dry_run 返回确定性 mock，绝不 import python-docx / pypdf / 连接邮件服务器
- 缺必填参数 → 清晰 blocked
- 真实模式依赖缺失（python-docx 未装）→ 清晰 blocked
- 数据流：word_read / pdf_read 的 data 是字符串，可经 {{nodes.<id>.output}} 引用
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


def _wf(action_type, params, node_id="o1"):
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


def _node(res, nid="o1"):
    return [n for n in res.node_logs if n.node_id == nid][0]


# --- 1. 类型入白名单 ----------------------------------------------------
def test_office_types_in_allowlist():
    for t in ["word_read", "word_write", "pdf_read", "mail_send", "mail_read"]:
        assert t in ALLOWED_ACTION_TYPES


# --- 2. word_read dry_run（数据流字符串）------------------------------
def test_word_read_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("word_read", {"path": "a.docx"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == "dry_run word content"


# --- 3. word_write dry_run --------------------------------------------
def test_word_write_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("word_write", {"path": "a.docx", "content": "hi"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == {"path": "a.docx", "written": True}


# --- 4. pdf_read dry_run（数据流字符串）------------------------------
def test_pdf_read_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("pdf_read", {"path": "a.pdf"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data == "dry_run pdf text"


# --- 5. mail_send dry_run ---------------------------------------------
def test_mail_send_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("mail_send", {"to": "x@y.com", "subject": "S", "body": "B"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert node.action_result.data["to"] == "x@y.com"


# --- 6. mail_read dry_run ---------------------------------------------
def test_mail_read_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("mail_read", {"imap_server": "imap.x.com", "user": "u", "password": "p"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert isinstance(node.action_result.data, list)


# --- 7. 缺 path → 清晰 blocked ----------------------------------------
def test_word_read_missing_path():
    eng = _make_engine()
    res = eng.dry_run(_wf("word_read", {}))  # 缺 path
    node = _node(res)
    assert node.status == "FAILED"
    assert "path" in (node.error or node.action_result.reason)


# --- 8. 真实模式 python-docx 缺失 → 清晰 blocked ----------------------
def test_word_read_real_no_docx_blocked():
    from ai_shadowbot.office_worker import OfficeWorker
    saved = sys.modules.get("docx", None)
    sys.modules["docx"] = None  # 强制 import 失败
    try:
        res = OfficeWorker().execute("word_read", {"path": "a.docx"}, dry_run=False)
        assert res.blocked is True
        assert "docx" in res.reason.lower() or "python-docx" in res.reason.lower()
    finally:
        if saved is None:
            sys.modules.pop("docx", None)
        else:
            sys.modules["docx"] = saved


# --- 9. 数据流：word_read 写入 _node_outputs ---------------------------
def test_word_read_registered():
    eng = _make_engine()
    res = eng.dry_run(_wf("word_read", {"path": "a.docx"}))
    assert eng._node_outputs.get("o1") == "dry_run word content"


# --- 10. guardrails 摘要分支 ------------------------------------------
def test_guardrails_summary_office():
    from ai_shadowbot.actions import Action
    g = Guardrails(strategy="skip")
    s = g.summarize(Action(type="word_read", params={"path": "a.docx"}))
    assert "Word" in s and "a.docx" in s
    s2 = g.summarize(Action(type="mail_send", params={"to": "x@y.com", "subject": "S"}))
    assert "x@y.com" in s2


# --- 11. 引擎路由：OFFICE_ACTIONS 集合 --------------------------------
def test_engine_office_actions_set():
    from ai_shadowbot.office_worker import OFFICE_ACTIONS
    assert OFFICE_ACTIONS == frozenset({
        "word_read", "word_write", "pdf_read", "mail_send", "mail_read",
    })
