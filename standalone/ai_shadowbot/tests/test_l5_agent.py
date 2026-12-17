"""F041 L5 接口扩展测试：agent_run / observe_state / act + PlannerDecider 回放 + HTTP 路由。

纯后端、可验证：所有测试不依赖真实显示器 / 外部 LLM / 网络，dry_run 即可跑通。
"""
from __future__ import annotations

from typing import Any, Dict, List

from ai_shadowbot.actions import Action
from ai_shadowbot.planner import PlanResult
from ai_shadowbot.l5_agent_bridge import (
    agent_run,
    observe_state,
    act,
    PlannerDecider,
)
from ai_shadowbot.self_heal import BlockingHistory
from ai_shadowbot.template_market import TemplateMarket


# ---------------------------------------------------------------------------
# 工具：构造「回放固定动作序列」的确定性 decider
# ---------------------------------------------------------------------------
def _scripted_decider(actions: List[Dict[str, Any]]):
    seq = list(actions)
    idx = {"i": 0}

    def decider(goal: str, obs: Any, history: List[Dict[str, Any]]) -> Dict[str, Any]:
        if idx["i"] >= len(seq):
            return {"done": True, "result": "完成"}
        a = seq[idx["i"]]
        idx["i"] += 1
        return {"action": {"type": a["type"], "params": a.get("params", {})}}

    return decider


# ---------------------------------------------------------------------------
# 1. agent_run：成功并把路径固化进模板市场（F040 复用）
# ---------------------------------------------------------------------------
def test_agent_run_success_records_template():
    tm = TemplateMarket()
    dec = _scripted_decider([
        {"type": "clipboard_write", "params": {"text": "hello"}},
        {"type": "clipboard_write", "params": {"text": "world"}},
    ])
    out = agent_run(
        "测试目标", "dry_run",
        decider=dec, template_market=tm, template_name="tpl_demo",
    )
    assert out["success"] is True
    assert out["template_name"] == "tpl_demo"
    assert out["steps"] >= 2

    rec = tm.get_template("tpl_demo")
    assert rec is not None
    nodes = rec.workflow["nodes"]
    atomic = [n for n in nodes if n["type"] == "atomic"]
    assert len(atomic) == 2
    # 固化图可被 Engine 直接复跑（F040 核心保证）
    from ai_shadowbot.workflow import Workflow
    wf = Workflow.from_dict(rec.workflow)
    assert wf is not None


# ---------------------------------------------------------------------------
# 2. agent_run：执行失败 → 自愈未成功 → 终止并写 blocking 记录（F039 复用）
# ---------------------------------------------------------------------------
def test_agent_run_failure_records_blocking():
    bh = BlockingHistory()
    # subflow 引用未注册的工作流 → 引擎确定性判 FAILED（dry_run 即可触发）
    dec = _scripted_decider([
        {"type": "subflow", "params": {"workflow_id": "missing_wf"}},
    ])
    out = agent_run(
        "必败目标", "dry_run",
        decider=dec, blocking_history=bh,
    )
    assert out["success"] is False
    records = bh.all_records()
    assert len(records) == 1
    assert records[0].action_type == "subflow"
    assert records[0].hits >= 1


# ---------------------------------------------------------------------------
# 3. agent_run：空 goal 直接返回失败，不崩溃
# ---------------------------------------------------------------------------
def test_agent_run_empty_goal():
    out = agent_run("", "dry_run", decider=_scripted_decider([]))
    assert out["success"] is False
    assert "goal" in out["reason"].lower() or "空" in out["reason"]


# ---------------------------------------------------------------------------
# 4. PlannerDecider：一次规划、逐步回放，耗尽后 done
# ---------------------------------------------------------------------------
class _FakePlanner:
    def __init__(self, actions: List[Action]):
        self._actions = actions

    def plan(self, instruction: str, screenshot_b64=None) -> PlanResult:
        return PlanResult(True, self._actions, "")


def test_planner_decider_replays():
    acts = [
        Action(type="clipboard_write", params={"text": "a"}),
        Action(type="notify", params={"message": "b"}),
    ]
    dec = PlannerDecider(_FakePlanner(acts), "goal-x")
    d1 = dec("goal-x", None, [])
    d2 = dec("goal-x", None, [{}])
    d3 = dec("goal-x", None, [{}, {}])
    assert d1 == {"action": {"type": "clipboard_write", "params": {"text": "a"}}}
    assert d2 == {"action": {"type": "notify", "params": {"message": "b"}}}
    assert d3 == {"done": True, "result": "规划动作已全部执行"}


def test_planner_decider_plan_failure_propagates():
    class _FailPlanner:
        def plan(self, instruction, screenshot_b64=None):
            return PlanResult(False, [], reason="无法规划")

    dec = PlannerDecider(_FailPlanner(), "goal-y")
    try:
        dec("goal-y", None, [])
        assert False, "应当抛 RuntimeError"
    except RuntimeError as e:
        assert "无法规划" in str(e)


# ---------------------------------------------------------------------------
# 5. observe_state：返回结构稳定（无显示环境字段为 None 不崩溃）
# ---------------------------------------------------------------------------
def test_observe_state_shape():
    obs = observe_state("dry_run")
    assert set(obs.keys()) >= {"screenshot_b64", "uia_tree", "mode"}
    assert obs["mode"] == "dry_run"


# ---------------------------------------------------------------------------
# 6. act：合法动作 dry_run 成功；非法动作被拒
# ---------------------------------------------------------------------------
def test_act_valid_dry_run_success():
    out = act("clipboard_write", {"text": "hi"}, "dry_run")
    assert out["success"] is True
    assert "node_logs" in out


def test_act_invalid_action_rejected():
    out = act("this_type_does_not_exist", {}, "dry_run")
    assert out["success"] is False
    assert "非法" in out["reason"] or "动作" in out["reason"]


# ---------------------------------------------------------------------------
# 7. HTTP 路由（FastAPI TestClient）：三个端点均可达且返回 200
# ---------------------------------------------------------------------------
def test_http_endpoints():
    from fastapi.testclient import TestClient
    from ai_shadowbot.l5_gateway import build_app

    app = build_app()
    with TestClient(app) as c:
        # /l5/observe
        r = c.get("/l5/observe", params={"mode": "dry_run"})
        assert r.status_code == 200
        body = r.json()
        assert "screenshot_b64" in body and "mode" in body

        # /l5/act
        r = c.post("/l5/act", json={"action_type": "clipboard_write",
                                    "params": {"text": "via-http"}, "mode": "dry_run"})
        assert r.status_code == 200
        assert r.json()["success"] is True

        # /l5/agent-run（真实 PlannerDecider，dr 环境返回 200 即可，不要求成功）
        r = c.post("/l5/agent-run", json={"goal": "测试 agent-run 路由", "mode": "dry_run"})
        assert r.status_code == 200
        b = r.json()
        assert isinstance(b["success"], bool)
        assert isinstance(b["history"], list)
        assert isinstance(b["steps"], int)
