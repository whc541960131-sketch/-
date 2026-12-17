"""F042 人机协作（后端半）测试：确认中枢 + 后台受控运行 + WebSocket 实时观测。

纯后端、可验证：不依赖前端/显示/外部 LLM，dry_run 即可跑通。
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Dict, List

from ai_shadowbot.guardrails import CONFIRM
from ai_shadowbot.l5_agent_bridge import (
    ConfirmationHub,
    SupervisedAgentRun,
    supervised_agent_run,
)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
class FakeGuardrails:
    """测试用：所有动作都判 CONFIRM（触发人工确认分支）。"""
    def check(self, action):
        return SimpleNamespace(decision=CONFIRM, reason="高危需确认")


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
# 1. ConfirmationHub 单元
# ---------------------------------------------------------------------------
def test_confirmation_hub_flow():
    hub = ConfirmationHub()
    assert hub.pending() == []
    cid = hub.request("act", None)
    assert cid.startswith("cfm_")
    assert len(hub.pending()) == 1
    # 未决议前等待应超时返回 False
    assert hub.wait(cid, timeout=0.05) is False
    # 决议批准
    assert hub.resolve(cid, True) is True
    assert hub.wait(cid) is True
    # 二次决议无效
    assert hub.resolve(cid, True) is False
    assert hub.pending() == []


def test_confirmation_hub_deny_and_unknown():
    hub = ConfirmationHub()
    cid = hub.request("act", None)
    assert hub.resolve(cid, False) is True
    assert hub.wait(cid) is False
    # 未知 cid
    assert hub.resolve("cfm_999", True) is False
    assert hub.wait("cfm_999") is False


# ---------------------------------------------------------------------------
# 2. 后台受控运行 + 人工批准 → 完成
# ---------------------------------------------------------------------------
def test_supervised_approve_flow():
    hub = ConfirmationHub()
    run = SupervisedAgentRun(
        "r1", "目标", "dry_run", hub,
        decider=_scripted_decider([{"type": "clipboard_write", "params": {"text": "x"}}]),
        guardrails=FakeGuardrails(),
    )
    run.start()
    # 等待闭环登记待确认
    for _ in range(200):
        if hub.pending():
            break
        time.sleep(0.01)
    pending = hub.pending()
    assert pending, "应产生一条待确认"
    cid = pending[0]["id"]
    assert hub.resolve(cid, True) is True
    run.join(timeout=5)
    assert run.status.status == "completed"
    assert run.status.confirmation_id == cid
    assert run.status.steps >= 1


# ---------------------------------------------------------------------------
# 3. 后台受控运行 + 人工拒绝 → 中止
# ---------------------------------------------------------------------------
def test_supervised_deny_flow():
    hub = ConfirmationHub()
    run = SupervisedAgentRun(
        "r2", "目标", "dry_run", hub,
        decider=_scripted_decider([{"type": "clipboard_write", "params": {"text": "x"}}]),
        guardrails=FakeGuardrails(),
    )
    run.start()
    for _ in range(200):
        if hub.pending():
            break
        time.sleep(0.01)
    pending = hub.pending()
    assert pending
    cid = pending[0]["id"]
    assert hub.resolve(cid, False) is True
    run.join(timeout=5)
    assert run.status.status == "aborted"
    assert "拒绝" in run.status.reason


# ---------------------------------------------------------------------------
# 4. WebSocket 实时观测（HTTP 层）
# ---------------------------------------------------------------------------
def test_ws_streaming():
    from fastapi.testclient import TestClient
    from ai_shadowbot.l5_gateway import build_app

    app = build_app()
    with TestClient(app) as c:
        with c.websocket_connect("/l5/ws/agent-run") as ws:
            ws.send_json({"goal": "测试直播通道", "mode": "dry_run"})
            msgs = []
            while True:
                m = ws.receive_json()
                msgs.append(m)
                if m.get("type") == "done":
                    break
    assert msgs[-1]["type"] == "done"
    assert any(m["type"] == "step" for m in msgs)


def test_ws_empty_goal_rejected():
    from fastapi.testclient import TestClient
    from ai_shadowbot.l5_gateway import build_app

    app = build_app()
    with TestClient(app) as c:
        with c.websocket_connect("/l5/ws/agent-run") as ws:
            ws.send_json({"goal": "", "mode": "dry_run"})
            m = ws.receive_json()
            assert m["type"] == "error"


# ---------------------------------------------------------------------------
# 5. HTTP 受控运行 + 确认端点（HTTP 层）
# ---------------------------------------------------------------------------
def test_http_supervised_and_confirm_endpoints():
    from fastapi.testclient import TestClient
    from ai_shadowbot.l5_gateway import build_app, _CONFIRM_HUB

    app = build_app()
    with TestClient(app) as c:
        # 后台受控运行（happy path，无 CONFIRM）
        r = c.post("/l5/agent-run", json={"goal": "HTTP 受控运行", "mode": "dry_run",
                                          "supervised": True})
        assert r.status_code == 200
        rid = r.json()["run_id"]
        # 轮询直到终态
        final = None
        for _ in range(100):
            rr = c.get(f"/l5/runs/{rid}")
            assert rr.status_code == 200
            st = rr.json()
            if st["status"] in ("completed", "failed", "aborted"):
                final = st
                break
            time.sleep(0.02)
        assert final is not None
        assert final["status"] in ("completed", "failed")

        # 确认端点：先造一条待确认，再决议
        cid = _CONFIRM_HUB.request({"type": "clipboard_write", "params": {}}, None)
        lst = c.get("/l5/confirmations")
        assert lst.status_code == 200
        assert any(item["id"] == cid for item in lst.json())

        rz = c.post(f"/l5/confirmations/{cid}", json={"approve": True})
        assert rz.status_code == 200
        assert rz.json()["approved"] is True
        # 已决议，列表不再包含
        lst2 = c.get("/l5/confirmations").json()
        assert all(item["id"] != cid for item in lst2)

        # 未知 cid 决议 → 404
        rz2 = c.post("/l5/confirmations/nope", json={"approve": True})
        assert rz2.status_code == 404
