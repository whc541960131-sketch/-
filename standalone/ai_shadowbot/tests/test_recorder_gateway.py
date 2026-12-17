"""F045 网关端点测试：/api/recorder/* 会话生命周期 + 事件推送 + 转换保存。

用内存 FakeCanvasAPI（规避 sqlite 抖动）+ 独立 RecorderManager，
覆盖端点接线与保存链路，不依赖真实 Engine/pyautogui。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import l5_gateway
from ai_shadowbot.flow_recorder import RecorderManager
from ai_shadowbot.template_market import TemplateMarket


class FakeCanvasAPI:
    def __init__(self):
        self._flows = {}
        self._seq = 0

    def create_workflow(self, data):
        self._seq += 1
        wf_id = f"wf_{self._seq}"
        self._flows[wf_id] = {
            "id": wf_id,
            "name": data.get("name", ""),
            "compiled_from": data.get("compiled_from", ""),
            "flow_json": json.dumps(data.get("flow", {}), ensure_ascii=False),
        }
        return wf_id

    def get_workflow(self, wf_id):
        return self._flows.get(wf_id)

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


@pytest.fixture
def client(monkeypatch):
    canvas = FakeCanvasAPI()
    market = TemplateMarket()
    manager = RecorderManager()
    monkeypatch.setattr(l5_gateway, "_canvas_api", canvas)
    monkeypatch.setattr(l5_gateway, "get_template_market", lambda: market)
    monkeypatch.setattr(l5_gateway, "_RECORDER_MANAGER", manager)
    app = l5_gateway.build_app()
    return TestClient(app), canvas


def test_start_push_stop_roundtrip(client):
    tc, _ = client
    r = tc.post("/api/recorder/start", json={"name": "录制A"})
    assert r.status_code == 200
    sid = r.json()["session_id"]

    r2 = tc.post(f"/api/recorder/{sid}/events", json={"events": [
        {"type": "click", "t": 0.0, "x": 10, "y": 20},
        {"type": "key", "t": 0.5, "key": "h"},
        {"type": "key", "t": 0.6, "key": "i"},
        {"type": "key", "t": 0.7, "key": "enter"},
    ]})
    assert r2.status_code == 200
    assert r2.json()["accepted"] == 4

    r3 = tc.post(f"/api/recorder/{sid}/stop", json={})
    assert r3.status_code == 200
    body = r3.json()
    assert body["ok"] is True
    assert body["node_count"] == 3  # click + type_text(hi) + key_press(enter)
    wf = body["workflow"]
    assert wf["nodes"][0]["type"] == "start"
    assert wf["nodes"][-1]["type"] == "end"
    assert "saved_workflow_id" not in body


def test_stop_with_save_persists_to_canvas(client):
    tc, canvas = client
    sid = tc.post("/api/recorder/start", json={"name": "存画布"}).json()["session_id"]
    tc.post(f"/api/recorder/{sid}/events", json={"events": [
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
    ]})
    r = tc.post(f"/api/recorder/{sid}/stop", json={"save": True})
    assert r.status_code == 200
    wf_id = r.json()["saved_workflow_id"]
    stored = canvas.get_workflow(wf_id)
    assert stored is not None
    assert stored["name"] == "存画布"
    assert stored["compiled_from"] == "recorder"
    flow = json.loads(stored["flow_json"])
    assert "nodes" in flow and "edges" in flow


def test_session_status_and_list(client):
    tc, _ = client
    sid = tc.post("/api/recorder/start", json={}).json()["session_id"]
    r = tc.get(f"/api/recorder/{sid}")
    assert r.status_code == 200
    assert r.json()["status"] == "recording"
    r2 = tc.get("/api/recorder/sessions")
    assert [s["id"] for s in r2.json()["sessions"]] == [sid]


def test_push_after_stop_conflict(client):
    tc, _ = client
    sid = tc.post("/api/recorder/start", json={}).json()["session_id"]
    tc.post(f"/api/recorder/{sid}/stop", json={})
    r = tc.post(f"/api/recorder/{sid}/events", json={"events": [
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
    ]})
    assert r.status_code == 409


def test_discard_and_404s(client):
    tc, _ = client
    sid = tc.post("/api/recorder/start", json={}).json()["session_id"]
    assert tc.delete(f"/api/recorder/{sid}").status_code == 200
    assert tc.delete(f"/api/recorder/{sid}").status_code == 404
    assert tc.get(f"/api/recorder/{sid}").status_code == 404
    assert tc.post(f"/api/recorder/{sid}/stop", json={}).status_code == 404
    assert tc.post(f"/api/recorder/{sid}/events",
                   json={"events": []}).status_code == 404


def test_stop_idempotent(client):
    tc, _ = client
    sid = tc.post("/api/recorder/start", json={}).json()["session_id"]
    tc.post(f"/api/recorder/{sid}/events", json={"events": [
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
    ]})
    b1 = tc.post(f"/api/recorder/{sid}/stop", json={}).json()
    b2 = tc.post(f"/api/recorder/{sid}/stop", json={}).json()
    assert b1["workflow"]["id"] == b2["workflow"]["id"]
    assert b1["node_count"] == b2["node_count"] == 1
