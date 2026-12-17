"""F034 调试器（后端半）—— 网关 HTTP/WS 端点测试。

用内存 FakeCanvasAPI 替换模块单例（避免 sqlite temp-db 抖动），并 monkeypatch
_make_debug_engine 为 FakeExecutor 引擎（确定性、不触碰真实系统），覆盖：
  1. POST /api/debug/start 启动会话（首节点暂停）
  2. GET /api/debug/{id} 读状态
  3. POST /api/debug/{id}/step 单步穿过 start→atomic→end
  4. POST /api/debug/{id}/abort 中断
  5. WebSocket /api/debug/{id}/ws 直播（resume 后收到 completed）
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import l5_gateway
from ai_shadowbot.engine import Engine
from ai_shadowbot.executor import ExecResult, Executor, Action
from ai_shadowbot.guardrails import ALLOW, Guardrails, GuardResult
from ai_shadowbot.template_market import TemplateMarket


_WF = {
    "id": "wf_dbg",
    "name": "debug",
    "nodes": [
        {"id": "start", "type": "start", "next": "a1"},
        {"id": "a1", "type": "atomic", "params": {"atomic_action": "my_action"}, "next": "end"},
        {"id": "end", "type": "end"},
    ],
    "variables": {},
}


class _PermissiveGuardrails(Guardrails):
    def check(self, action: Action) -> GuardResult:  # type: ignore[override]
        return GuardResult(ALLOW, "ok", action=action)


class _FakeExecutor(Executor):
    def execute(self, action: Action, dry_run=None) -> ExecResult:
        return ExecResult(action=action, performed=True, data={"ok": True}, summary="ok")


def _test_engine_factory():
    gr = _PermissiveGuardrails(strategy="single")
    ex = _FakeExecutor(guardrails=gr, dry_run=True)
    return Engine(executor=ex, guardrails=gr)


class FakeCanvasAPI:
    def __init__(self):
        self._flows = {}

    def list_triggers(self, *a, **k):
        return []

    def create_trigger(self, *a, **k):
        return "trig_0"

    def get_trigger(self, *a, **k):
        return None

    def update_trigger(self, *a, **k):
        return True

    def delete_trigger(self, *a, **k):
        return True

    def toggle_trigger(self, *a, **k):
        return True

    def execute_workflow(self, *a, **k):
        return None

    def get_workflow(self, *a, **k):
        return None

    def export_workflow(self, *a, **k):
        return None

    def create_workflow(self, *a, **k):
        return "wf_x"

    def import_workflow(self, *a, **k):
        return "wf_x"

    def update_workflow(self, *a, **k):
        return True


@pytest.fixture
def client(monkeypatch):
    canvas = FakeCanvasAPI()
    market = TemplateMarket()
    monkeypatch.setattr(l5_gateway, "_canvas_api", canvas)
    monkeypatch.setattr(l5_gateway, "get_template_market", lambda: market)
    monkeypatch.setattr(l5_gateway, "_make_debug_engine", lambda wf_json, mode: _test_engine_factory())
    app = l5_gateway.build_app()
    return TestClient(app)


def test_debug_start_and_step_http(client):
    tc = client
    resp = tc.post("/api/debug/start", json={"workflow_json": _WF, "mode": "dry_run", "start_paused": True})
    assert resp.status_code == 200
    body = resp.json()
    debug_id = body["debug_id"]
    assert body["status"] == "paused"

    st = tc.get(f"/api/debug/{debug_id}").json()
    assert st["status"] == "paused"
    assert st["current_node_id"] == "start"

    st = tc.post(f"/api/debug/{debug_id}/step").json()
    assert st["current_node_id"] == "a1"
    assert st["step_count"] == 1

    st = tc.post(f"/api/debug/{debug_id}/step").json()
    assert st["current_node_id"] == "end"
    assert st["step_count"] == 2

    st = tc.post(f"/api/debug/{debug_id}/step").json()
    assert st["status"] == "completed"
    assert st["success"] is True
    assert len(st["step_logs"]) == 3


def test_debug_abort_http(client):
    tc = client
    resp = tc.post("/api/debug/start", json={"workflow_json": _WF, "start_paused": True})
    debug_id = resp.json()["debug_id"]
    # 跑一步到 a1
    st = tc.post(f"/api/debug/{debug_id}/step").json()
    assert st["current_node_id"] == "a1"
    # 中止
    st = tc.post(f"/api/debug/{debug_id}/abort").json()
    assert st["status"] == "aborted"


def test_debug_404_for_unknown_id(client):
    tc = client
    assert tc.get("/api/debug/nope").status_code == 404
    assert tc.post("/api/debug/nope/step").status_code == 404


def test_debug_ws_streaming(client):
    tc = client
    resp = tc.post("/api/debug/start", json={"workflow_json": _WF, "start_paused": True})
    debug_id = resp.json()["debug_id"]

    with tc.websocket_connect(f"/api/debug/{debug_id}/ws") as ws:
        # 初始状态：paused @ start
        init = ws.receive_json()
        assert init["type"] == "state"
        assert init["state"]["status"] == "paused"
        assert init["state"]["current_node_id"] == "start"

        # 让会话一路跑到结束
        ws.send_json({"cmd": "resume"})

        last = None
        while True:
            msg = ws.receive_json()
            if msg.get("type") == "error":
                break
            last = msg
            if msg.get("state", {}).get("status") in ("completed", "aborted", "failed"):
                break
        assert last is not None
        assert last["state"]["status"] == "completed"
        assert len(last["state"]["step_logs"]) == 3


# ======================================================================
# GW2.1 断点/单步执行（/api/engine/run + /api/engine/resume）
# ======================================================================

def test_engine_run_with_breakpoint_pauses(client):
    """断点命中自动暂停；resume 后跑完。"""
    tc = client
    # 断点设在 a1（atomic 节点）
    resp = tc.post("/api/engine/run", json={
        "workflow_json": _WF, "mode": "dry_run",
        "breakpoints": ["a1"], "step_mode": False,
    })
    assert resp.status_code == 200
    body = resp.json()
    debug_id = body["debug_id"]
    assert body["status"] == "paused"
    assert body.get("current_node_id") == "a1"

    # resume → 后续无断点，一路跑到 completed（轮询等 finish）
    st = body
    for _ in range(6):
        if st["status"] == "completed":
            break
        st = tc.post("/api/engine/resume", json={"debug_id": debug_id}).json()
    assert st["status"] == "completed"
    assert st["success"] is True


def test_engine_run_step_mode_pauses_every_node(client):
    """step_mode=True → 每个节点后自动暂停；逐节点 resume 直至完成。"""
    tc = client
    resp = tc.post("/api/engine/run", json={
        "workflow_json": _WF, "mode": "dry_run",
        "breakpoints": [], "step_mode": True,
    })
    assert resp.status_code == 200
    body = resp.json()
    debug_id = body["debug_id"]
    # 首个节点 start 即暂停（step_mode 下 start 也暂停）
    assert body["status"] == "paused"
    # 循环 resume 直到 completed（最多 6 次）
    st = body
    for _ in range(6):
        if st["status"] == "completed":
            break
        st = tc.post("/api/engine/resume", json={"debug_id": debug_id}).json()
    assert st["status"] == "completed"
    assert st["success"] is True


def test_engine_run_no_breakpoint_runs_through(client):
    """无断点、非单步 → 直接跑完（不暂停）。"""
    tc = client
    resp = tc.post("/api/engine/run", json={
        "workflow_json": _WF, "mode": "dry_run",
        "breakpoints": [], "step_mode": False,
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "completed"
    assert body["success"] is True


def test_engine_resume_404(client):
    """resume 未知 debug_id → 404。"""
    tc = client
    assert tc.post("/api/engine/resume", json={"debug_id": "nope"}).status_code == 404


# ======================================================================
# GW2.2 执行中会话与实时变量（/api/executions/live）
# ======================================================================

def test_live_executions_empty(client):
    """无运行中会话 → 空列表。"""
    tc = client
    resp = tc.get("/api/executions/live")
    assert resp.status_code == 200
    assert resp.json()["executions"] == []


def test_live_executions_contains_paused_debug(client):
    """断点暂停中的调试会话出现在 live 列表中，且含实时变量。"""
    tc = client
    resp = tc.post("/api/engine/run", json={
        "workflow_json": _WF, "mode": "dry_run",
        "breakpoints": ["a1"], "step_mode": False,
    })
    assert resp.status_code == 200
    body = resp.json()
    debug_id = body["debug_id"]

    live = tc.get("/api/executions/live").json()["executions"]
    target = next((e for e in live if e["kind"] == "debug" and e["id"] == debug_id), None)
    assert target is not None
    assert target["status"] == "paused"
    assert target["current_node_id"] == "a1"
    assert isinstance(target["variables"], dict)

    # 清理：resume 到完成，避免残留会话
    st = body
    for _ in range(6):
        if st["status"] == "completed":
            break
        st = tc.post("/api/engine/resume", json={"debug_id": debug_id}).json()
    assert st["status"] == "completed"


def test_live_executions_omits_completed(client):
    """已完成的会话不出现在 live 列表中。"""
    tc = client
    # 无断点直接跑完
    resp = tc.post("/api/engine/run", json={
        "workflow_json": _WF, "mode": "dry_run",
        "breakpoints": [], "step_mode": False,
    })
    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"
    live = tc.get("/api/executions/live").json()["executions"]
    assert live == []
