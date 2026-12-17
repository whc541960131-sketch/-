"""GW1.4 执行后 AI 摘要测试。

覆盖：
  - execution_summary 无 key → 结构化统计不报错
  - mock config → 返回统计摘要（llm_used=False）
  - 空日志不崩溃
  - /api/canvas/execution-summary 端点可达（TestClient 200）
"""
from __future__ import annotations

import os
import sys
from unittest.mock import patch
import pytest

_PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJ not in sys.path:
    sys.path.insert(0, _PROJ)

from ai_shadowbot.planner import execution_summary, structured_to_summary


SAMPLE_LOGS = [
    {"node_id": "start", "node_type": "start", "status": "SUCCESS", "duration": 0.1},
    {"node_id": "n1", "node_type": "atomic", "status": "SUCCESS", "duration": 1.2},
    {"node_id": "n2", "node_type": "atomic", "status": "FAILED",
     "error": "网络超时", "duration": 2.0},
    {"node_id": "n3", "node_type": "end", "status": "SUCCESS", "duration": 0.1},
]


class _NoKeyConfig:
    mock = False
    api_key = ""
    base_url = ""
    model = ""


class _MockConfig:
    mock = True
    api_key = ""
    base_url = ""
    model = ""


def test_summary_no_key_returns_stats():
    """无 LLM key → 返回结构化统计，不报错。"""
    with patch("ai_shadowbot.planner.Config", return_value=_NoKeyConfig()):
        result = execution_summary(SAMPLE_LOGS, workflow_id="wf1", execution_id="run1")
    assert "summary" in result
    assert result["llm_used"] is False
    s = result["structured"]
    assert s["node_total"] == 4
    assert s["node_success"] == 3
    assert s["node_failed"] == 1
    assert s["failed_nodes"] == ["n2(atomic)"]
    assert s["total_duration"] > 0


def test_summary_mock_config():
    """mock config → 同样返回统计摘要（无真实 LLM）。"""
    with patch("ai_shadowbot.planner.Config", return_value=_MockConfig()):
        result = execution_summary(SAMPLE_LOGS)
    assert result["llm_used"] is False
    assert "共 4 个节点" in result["summary"]


def test_summary_empty_logs():
    """空日志不崩溃。"""
    with patch("ai_shadowbot.planner.Config", return_value=_NoKeyConfig()):
        result = execution_summary([], workflow_id="", execution_id="")
    assert result["structured"]["node_total"] == 0


def test_structured_to_summary():
    s = {"node_total": 3, "node_success": 2, "node_failed": 1,
         "node_skipped": 0, "node_degraded": 0, "total_duration": 3.5,
         "failed_nodes": ["n2"]}
    out = structured_to_summary(s)
    assert "失败 1" in out
    assert "n2" in out
    assert len(out) < 200


def test_summary_endpoint_reachable():
    """/api/canvas/execution-summary 端点可达。"""
    from fastapi.testclient import TestClient
    from ai_shadowbot.l5_gateway import build_app

    with patch("ai_shadowbot.l5_gateway._scheduler.start"):
        app = build_app()
        with TestClient(app) as c:
            # 不存在的 execution_id → 返回统计（空日志），200
            resp = c.post("/api/canvas/execution-summary", json={
                "workflow_id": "wf_unknown",
                "execution_id": "run_unknown",
            })
            assert resp.status_code == 200
            body = resp.json()
            assert "summary" in body
            assert body["structured"]["node_total"] == 0
