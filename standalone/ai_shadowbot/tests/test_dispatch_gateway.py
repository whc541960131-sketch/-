"""F044 网关端点测试：/api/dispatch/* 注册表 + 心跳 + 派发 + 查询。

用内存 FakeCanvasAPI（规避 sqlite 抖动）+ 注入 fake executor 的 DispatchCenter，
覆盖调度端点接线与派发逻辑，不依赖真实 Engine/pyautogui。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import l5_gateway
from ai_shadowbot.dispatch_center import DispatchCenter
from ai_shadowbot.template_market import TemplateMarket


class FakeCanvasAPI:
    def __init__(self):
        self._flows = {}
        self._seq = 0

    def _new_id(self):
        self._seq += 1
        return f"wf_{self._seq}"

    def get_workflow(self, wf_id):
        return self._flows.get(wf_id)

    def export_workflow(self, wf_id):
        wf = self._flows.get(wf_id)
        if not wf:
            return None
        flow = wf.get("flow_json")
        if isinstance(flow, str):
            flow = json.loads(flow)
        return {"id": wf["id"], "name": wf["name"], "flow": flow, "exported_at": "now"}

    def create_workflow(self, data):
        wf_id = self._new_id()
        self._flows[wf_id] = {
            "id": wf_id,
            "name": data.get("name", ""),
            "flow_json": json.dumps(data.get("flow", {}), ensure_ascii=False),
        }
        return wf_id

    def import_workflow(self, data):
        return self.create_workflow(data)

    def update_workflow(self, wf_id, data):
        if wf_id not in self._flows:
            return False
        if "name" in data:
            self._flows[wf_id]["name"] = data["name"]
        if "flow" in data:
            self._flows[wf_id]["flow_json"] = json.dumps(data["flow"], ensure_ascii=False)
        return True

    # 调度器后台线程所需（no-op）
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


def _fake_executor(wf, **kwargs):
    return {"success": True, "final_state": "SUCCESS", "node_count": len(wf.get("nodes", []))}


@pytest.fixture
def client(monkeypatch):
    canvas = FakeCanvasAPI()
    canvas.import_workflow({"name": "演示流程", "flow": {"nodes": [{"id": "n1"}], "edges": []}})
    market = TemplateMarket()
    center = DispatchCenter()
    monkeypatch.setattr(l5_gateway, "_canvas_api", canvas)
    monkeypatch.setattr(l5_gateway, "get_template_market", lambda: market)
    monkeypatch.setattr(l5_gateway, "_DISPATCH_CENTER", center)
    monkeypatch.setattr(l5_gateway, "_LOCAL_WORKER_EXECUTOR", _fake_executor)
    app = l5_gateway.build_app()
    return TestClient(app), center


def _wf():
    return {
        "id": "wf1",
        "nodes": [{"id": "start", "type": "start"}, {"id": "end", "type": "end"}],
    }


def test_register_and_list(client):
    tc, _ = client
    r = tc.post("/api/dispatch/register",
                json={"worker_id": "w1", "capabilities": ["ocr"], "address": "10.0.0.1"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    r2 = tc.get("/api/dispatch/workers")
    assert r2.status_code == 200
    workers = r2.json()["workers"]
    assert len(workers) == 1
    assert workers[0]["id"] == "w1"
    assert workers[0]["capabilities"] == ["ocr"]
    assert workers[0]["status"] == "idle"


def test_register_empty_id_rejected(client):
    tc, _ = client
    r = tc.post("/api/dispatch/register", json={"worker_id": ""})
    assert r.status_code == 400


def test_submit_and_poll(client):
    tc, _ = client
    tc.post("/api/dispatch/register", json={"worker_id": "w1"})
    r = tc.post("/api/dispatch/submit", json={"workflow": _wf()})
    assert r.status_code == 200
    body = r.json()
    assert body["worker_id"] == "w1"
    job_id = body["job_id"]
    # 轮询至终态
    final = None
    for _ in range(100):
        jr = tc.get(f"/api/dispatch/jobs/{job_id}")
        assert jr.status_code == 200
        final = jr.json()
        if final["status"] == "done":
            break
    assert final["status"] == "done"
    assert final["success"] is True
    assert final["result"]["node_count"] == 2


def test_heartbeat_and_unregister(client):
    tc, center = client
    tc.post("/api/dispatch/register", json={"worker_id": "w1"})
    r = tc.post("/api/dispatch/heartbeat", json={"worker_id": "w1"})
    assert r.status_code == 200
    r2 = tc.post("/api/dispatch/unregister", json={"worker_id": "w1"})
    assert r2.status_code == 200
    assert r2.json()["ok"] is True
    # 注销后无可用机
    r3 = tc.post("/api/dispatch/submit", json={"workflow": _wf()})
    assert r3.status_code == 409
    assert "无可用" in r3.json()["detail"]


def test_heartbeat_unknown_worker_404(client):
    tc, _ = client
    r = tc.post("/api/dispatch/heartbeat", json={"worker_id": "ghost"})
    assert r.status_code == 404


def test_get_unknown_job_404(client):
    tc, _ = client
    r = tc.get("/api/dispatch/jobs/nope")
    assert r.status_code == 404
