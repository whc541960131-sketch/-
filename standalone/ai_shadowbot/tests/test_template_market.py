"""F040 测试：AI 流程生成 v2（模板市场 + agent loop 成功路径固化 + 可回放）。

验证：
- TemplateMarket 基础 CRUD（内存）
- TemplateMarket JSON 持久化 round-trip（临时文件）
- AgentLoop 成功后将 history 固化为 Workflow 存入模板市场
- 固化得到的模板可被 Engine 直接复跑（"AI 替代人工录制器"）
- template_name=None 时不落盘
- 既有 agent_loop / self_heal 测试不受影响（默认关闭）
"""
import tempfile

from ai_shadowbot.guardrails import Guardrails
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.workflow import Workflow, NodeType
from ai_shadowbot.agent_loop import AgentLoop
from ai_shadowbot.template_market import TemplateMarket, TemplateRecord


# --- 复用脚手架 ----------------------------------------------------------
class _MockObserver:
    def get_tree(self):
        return [{"role": "window", "name": "计算器"}]

    def get_screenshot(self):
        return "shot_b64"


def _engine():
    g = Guardrails(strategy="skip")
    e = Executor(guardrails=g, dry_run=True)
    return Engine(executor=e, guardrails=g, dry_run=True)


def _scripted_decider(actions, done_result="达成"):
    queue = list(actions)
    def decider(goal, obs, history):
        if queue:
            return {"action": queue.pop(0)}
        return {"done": True, "result": done_result}
    return decider


# --- 1. TemplateMarket 基础 CRUD -----------------------------------------
def test_market_crud():
    m = TemplateMarket()
    wf_dict = {"id": "w1", "name": "demo", "nodes": []}
    rec = m.save_template("登录流程", wf_dict, tags=["登录"], source="agent_loop")
    assert isinstance(rec, TemplateRecord)
    assert m.get_template("登录流程").name == "登录流程"
    assert len(m.list_templates()) == 1
    assert m.remove_template("登录流程") is True
    assert m.get_template("登录流程") is None


# --- 2. JSON 持久化 round-trip -------------------------------------------
def test_market_persist():
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    path = tmp.name
    tmp.close()
    m1 = TemplateMarket(path=path)
    m1.save_template("t1", {"id": "w", "name": "t1", "nodes": []}, tags=["x"])
    m2 = TemplateMarket(path=path)
    assert m2.get_template("t1") is not None
    assert "x" in m2.get_template("t1").tags


# --- 3. AgentLoop 成功路径固化为模板 -------------------------------------
def test_agent_loop_records_template():
    eng = _engine()
    actions = [
        {"type": "ui_click_element", "params": {"selector": {"window": "计算器", "name": "1"}}},
        {"type": "clipboard_read", "params": {}},
    ]
    market = TemplateMarket()
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider(actions),
        template_market=market, template_name="计算并复制", max_steps=10,
    )
    res = loop.run("目标")
    assert res.success is True
    rec = market.get_template("计算并复制")
    assert rec is not None
    nodes = rec.workflow["nodes"]
    # start + 2 原子 + end
    assert len(nodes) == 4
    atomic = [n for n in nodes if n["type"] == "atomic"]
    assert atomic[0]["params"]["atomic_action"] == "ui_click_element"
    assert atomic[1]["params"]["atomic_action"] == "clipboard_read"


# --- 4. 固化模板可被 Engine 复跑（可复用节点图）-------------------------
def test_recorded_template_replayable():
    eng = _engine()
    actions = [
        {"type": "ui_click_element", "params": {"selector": {"window": "计算器", "name": "1"}}},
        {"type": "clipboard_read", "params": {}},
    ]
    market = TemplateMarket()
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider(actions),
        template_market=market, template_name="replay_me", max_steps=10,
    )
    res = loop.run("目标")
    assert res.success is True

    rec = market.get_template("replay_me")
    wf = Workflow.from_dict(rec.workflow)
    replay = eng.dry_run(wf)           # 直接用 Engine 复跑固化图
    assert replay.success is True
    # 复跑产生的节点日志数 = start/a1/end 三层（dry_run 单节点结构）
    assert len(replay.node_logs) >= 3


# --- 5. template_name=None 时不落盘 --------------------------------------
def test_no_template_when_name_none():
    eng = _engine()
    market = TemplateMarket()
    loop = AgentLoop(
        eng, _MockObserver(),
        _scripted_decider([{"type": "clipboard_read", "params": {}}]),
        template_market=market, template_name=None, max_steps=10,
    )
    res = loop.run("目标")
    assert res.success is True
    assert market.list_templates() == []
