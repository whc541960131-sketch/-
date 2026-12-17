"""F043 流程打包/导入导出：纯数据层 + 适配层（FakeCanvasAPI + 真实 TemplateMarket）测试。

刻意不依赖真实 CanvasAPI（sqlite，本沙箱 temp-db 易 WinError 32 抖动），用
内存 FakeCanvasAPI 覆盖 export/import/update 契约，模板用 path=None 的
TemplateMarket（纯内存、不落盘）。
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from ai_shadowbot.flow_packager import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    ImportResult,
    build_bundle,
    export_bundle,
    import_bundle,
    parse_bundle,
    _slug,
)
from ai_shadowbot.template_market import TemplateMarket


# ---------------------------------------------------------------------------
# 样本数据
# ---------------------------------------------------------------------------
SAMPLE_WF = {
    "id": "wf_abc123",
    "name": "登录并截图",
    "exported_at": "2026-07-28T00:00:00",
    "flow": {"nodes": [{"id": "n1", "type": "start"}], "edges": []},
}
SAMPLE_TPL = {
    "name": "tpl_login",
    "workflow": {"nodes": [], "edges": []},
    "tags": ["demo"],
    "source": "agent_loop",
    "description": "d",
    "created_at": "t",
}


# ---------------------------------------------------------------------------
# 纯数据层（不依赖 DB / CanvasAPI）
# ---------------------------------------------------------------------------
def test_build_parse_roundtrip():
    data = build_bundle([SAMPLE_WF], [SAMPLE_TPL], name="demo-bundle")
    parsed = parse_bundle(data)
    assert parsed["workflows"] == [SAMPLE_WF]
    assert parsed["templates"] == [SAMPLE_TPL]
    assert parsed["manifest"]["format"] == BUNDLE_FORMAT
    assert parsed["manifest"]["name"] == "demo-bundle"
    assert parsed["manifest"]["workflow_ids"] == ["wf_abc123"]


def test_manifest_fields():
    data = build_bundle([SAMPLE_WF], [SAMPLE_TPL])
    m = parse_bundle(data)["manifest"]
    assert m["version"] == BUNDLE_VERSION
    assert m["format"] == BUNDLE_FORMAT
    assert m["workflow_ids"] == ["wf_abc123"]
    assert m["template_names"] == ["tpl_login"]
    assert "exported_at" in m


def test_empty_bundle():
    data = build_bundle([], [])
    parsed = parse_bundle(data)
    assert parsed["workflows"] == []
    assert parsed["templates"] == []
    assert parsed["manifest"]["format"] == BUNDLE_FORMAT


def test_not_a_zip_raises():
    with pytest.raises(ValueError):
        parse_bundle(b"this is not a zip")


def test_missing_manifest_raises():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("workflows/x.json", "{}")
    with pytest.raises(ValueError):
        parse_bundle(buf.getvalue())


def test_unknown_format_raises():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "other", "version": 1}))
    with pytest.raises(ValueError):
        parse_bundle(buf.getvalue())


def test_zip_slip_rejected():
    # 构造含越界成员名的 zip，parse 必须拒绝（不信任成员名 → 杜绝 zip-slip）
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": BUNDLE_FORMAT, "version": 1}))
        zf.writestr("../escape.json", "{}")
    with pytest.raises(ValueError):
        parse_bundle(buf.getvalue())


def test_slug_sanitizes():
    assert _slug("a/b\\c") == "a_b_c"
    assert _slug("") == "untitled"
    assert _slug("  ..foo.. ") == "foo"


# ---------------------------------------------------------------------------
# 适配层（FakeCanvasAPI + 真实 TemplateMarket）
# ---------------------------------------------------------------------------
class FakeCanvasAPI:
    """内存版 CanvasAPI，覆盖 export/import/update/get 契约（不碰 sqlite）。"""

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

    # —— 调度器线程可能调用的方法，全部安全 no-op ——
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


def _make_canvas_with_one():
    c = FakeCanvasAPI()
    c.import_workflow({"name": "源流程", "flow": {"nodes": [{"id": "n1"}], "edges": []}})
    return c


def test_export_import_roundtrip_fake():
    src = _make_canvas_with_one()
    wf_id = next(iter(src._flows))
    data = export_bundle(src, [wf_id], template_market=TemplateMarket(), include_templates=False)
    # 导入到全新目标
    dst = FakeCanvasAPI()
    res = import_bundle(data, canvas_api=dst, template_market=TemplateMarket())
    assert wf_id in res.workflows
    new_id = res.workflows[wf_id]
    assert new_id in dst._flows
    assert dst.export_workflow(new_id)["flow"] == {"nodes": [{"id": "n1"}], "edges": []}


def test_export_includes_templates():
    src = _make_canvas_with_one()
    wf_id = next(iter(src._flows))
    mkt = TemplateMarket()
    mkt.save_template("tpl_a", {"nodes": [], "edges": []}, description="demo")
    data = export_bundle(src, [wf_id], template_market=mkt, include_templates=True)
    parsed = parse_bundle(data)
    assert [t["name"] for t in parsed["templates"]] == ["tpl_a"]


def test_import_overwrite_updates_existing():
    src = _make_canvas_with_one()
    wf_id = next(iter(src._flows))
    data = export_bundle(src, [wf_id], include_templates=False)
    # 目标已存在同 id 的工作流
    dst = FakeCanvasAPI()
    dst._flows[wf_id] = {
        "id": wf_id,
        "name": "旧",
        "flow_json": json.dumps({"nodes": []}),
    }
    res = import_bundle(data, canvas_api=dst, template_market=TemplateMarket(), overwrite=True)
    assert res.workflows[wf_id] == wf_id  # 幂等：沿用原 id
    assert dst.export_workflow(wf_id)["name"] == "源流程"


def test_import_template_skip_vs_overwrite():
    # 模板已存在时：非 overwrite 跳过，overwrite 覆盖
    src = FakeCanvasAPI()
    data = build_bundle(
        [],
        [{
            "name": "tpl_a",
            "workflow": {"nodes": [{"id": "new"}]},
            "tags": [],
            "source": "bundle",
            "description": "",
            "created_at": "",
        }],
    )
    dst_mkt = TemplateMarket()
    dst_mkt.save_template("tpl_a", {"nodes": [{"id": "keep"}]})
    res = import_bundle(data, canvas_api=src, template_market=dst_mkt, overwrite=False)
    assert res.skipped_templates == ["tpl_a"]
    assert dst_mkt.get_template("tpl_a").workflow == {"nodes": [{"id": "keep"}]}
    # overwrite
    res2 = import_bundle(data, canvas_api=src, template_market=dst_mkt, overwrite=True)
    assert res2.templates == ["tpl_a"]
    assert dst_mkt.get_template("tpl_a").workflow == {"nodes": [{"id": "new"}]}


def test_import_result_dataclass():
    r = ImportResult(workflows={"a": "b"}, templates=["t"], skipped_templates=["s"])
    assert r.to_dict()["success"] is True
    assert r.to_dict()["workflows"] == {"a": "b"}
