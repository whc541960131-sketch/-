"""F043 网关 HTTP 端点测试：/api/bundles/export + /api/bundles/import。

用内存 FakeCanvasAPI + 内存 TemplateMarket 替换模块单例（monkeypatch），
避免真实 CanvasAPI 的 sqlite temp-db 抖动；同时覆盖调度器后台线程需要的
canvas 方法（no-op），保证 build_app() 正常启动。
"""
from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

import l5_gateway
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


@pytest.fixture
def client(monkeypatch):
    canvas = FakeCanvasAPI()
    canvas.import_workflow({"name": "演示流程", "flow": {"nodes": [{"id": "n1"}], "edges": []}})
    market = TemplateMarket()
    market.save_template("tpl_x", {"nodes": []}, description="demo")
    monkeypatch.setattr(l5_gateway, "_canvas_api", canvas)
    monkeypatch.setattr(l5_gateway, "get_template_market", lambda: market)
    app = l5_gateway.build_app()
    return TestClient(app), canvas, market


def test_export_endpoint_returns_sbot(client):
    tc, canvas, _ = client
    wf_id = next(iter(canvas._flows))
    resp = tc.post(
        "/api/bundles/export",
        json={"workflow_ids": [wf_id], "include_templates": True},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    # 可被 parse_bundle 还原
    from ai_shadowbot.flow_packager import parse_bundle

    parsed = parse_bundle(resp.content)
    assert len(parsed["workflows"]) == 1
    assert [t["name"] for t in parsed["templates"]] == ["tpl_x"]


def test_export_import_endpoints_roundtrip(client):
    tc, canvas, market = client
    wf_id = next(iter(canvas._flows))
    resp = tc.post("/api/bundles/export", json={"workflow_ids": [wf_id]})
    assert resp.status_code == 200
    blob = base64.b64encode(resp.content).decode()
    resp2 = tc.post("/api/bundles/import", json={"bundle": blob})
    assert resp2.status_code == 200
    body = resp2.json()
    assert body["success"] is True
    assert wf_id in body["workflows"]
    # 导入到同一个（被 monkeypatch 的）canvas，工作流数 +1
    assert len(canvas._flows) == 2


def test_import_bad_base64_rejected(client):
    tc, _, _ = client
    resp = tc.post("/api/bundles/import", json={"bundle": "!!!not-base64!!!"})
    assert resp.status_code == 400
