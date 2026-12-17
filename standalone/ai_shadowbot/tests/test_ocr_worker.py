"""F037 本地 OCR worker 单元测试。

RapidOCR 已成功安装在本机 Python venv（rapidocr-onnxruntime v1.2.3），
本测试同时覆盖 dry_run mock 与真实 OCR 识别路径（合成图片，无外部文件依赖）。
"""
from __future__ import annotations

import base64
import json
import os

import cv2
import numpy as np
import pytest

from ai_shadowbot.actions import ACTION_TYPES
from ai_shadowbot.engine import Engine, ExecutionResult
from ai_shadowbot.executor import Executor, ExecResult
from ai_shadowbot.guardrails import EmergencyStop, Guardrails
from ai_shadowbot.ocr_worker import OCR_ACTIONS, OCRWorker
from ai_shadowbot.workflow import Node, NodeType, Workflow, WorkflowSchema


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _make_text_image(text: str = "Hello OCR 123", size=(200, 60)):
    """生成一张包含指定文本的白底黑字图片（numpy BGR）。"""
    img = np.ones((size[1], size[0], 3), dtype=np.uint8) * 255
    cv2.putText(img, text, (10, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
    return img

def _img_to_base64(img: np.ndarray) -> str:
    _, buf = cv2.imencode('.png', img)
    return base64.b64encode(buf.tobytes()).decode('ascii')

def _img_to_tempfile(img: np.ndarray, suffix=".png") -> str:
    import tempfile
    fd, path = tempfile.mkstemp(suffix=suffix)
    os.close(fd)
    cv2.imwrite(path, img)
    return path


# ---------------------------------------------------------------------------
# actions.py 注册
# ---------------------------------------------------------------------------

def test_ocr_read_registered_in_actions():
    types = {a["type"] for a in ACTION_TYPES}
    assert "ocr_read" in types
    assert "ocr_read" in OCR_ACTIONS


# ---------------------------------------------------------------------------
# dry_run
# ---------------------------------------------------------------------------

def test_dry_run_returns_mock():
    w = OCRWorker()
    result = w.execute("ocr_read", {"image_path": "any.png"}, dry_run=True)
    assert isinstance(result, ExecResult)
    assert result.performed is False
    assert result.data is not None
    assert "dry_run" in result.data["text"]


# ---------------------------------------------------------------------------
# 真实 OCR — 合成图片 base64
# ---------------------------------------------------------------------------

def test_real_ocr_base64_english():
    w = OCRWorker()
    img = _make_text_image("Hello World")
    b64 = _img_to_base64(img)
    result = w.execute("ocr_read", {"image_b64": b64}, dry_run=False)
    assert result.performed is True
    assert result.error is None
    full_text = result.data["text"].lower()
    assert "hello" in full_text
    assert "world" in full_text
    assert result.data["block_count"] >= 1


def test_real_ocr_base64_chinese():
    w = OCRWorker()
    img = _make_text_image("你好 OCR 识别测试")
    b64 = _img_to_base64(img)
    result = w.execute("ocr_read", {"image_b64": b64}, dry_run=False)
    assert result.performed is True
    full_text = result.data["text"]
    assert "你好" in full_text or "OCR" in full_text or any(
        c in full_text for c in "\u4e00-\u9fff"
    )


def test_real_ocr_blocks_have_confidence():
    w = OCRWorker()
    img = _make_text_image("Test 123")
    b64 = _img_to_base64(img)
    result = w.execute("ocr_read", {"image_b64": b64}, dry_run=False)
    assert result.performed
    for b in result.data["blocks"]:
        assert "text" in b
        assert "confidence" in b
        assert 0.0 <= b["confidence"] <= 1.0


# ---------------------------------------------------------------------------
# 真实 OCR — 文件路径
# ---------------------------------------------------------------------------

def test_real_ocr_from_file_path():
    w = OCRWorker()
    img = _make_text_image("File Path OCR")
    path = _img_to_tempfile(img)
    try:
        result = w.execute("ocr_read", {"image_path": path}, dry_run=False)
        assert result.performed is True
        assert "path" in result.data["text"].lower()
    finally:
        os.unlink(path)


def test_missing_image_path_returns_blocked():
    w = OCRWorker()
    result = w.execute("ocr_read", {}, dry_run=False)
    assert result.performed is False
    assert result.blocked is True


def test_file_not_found():
    w = OCRWorker()
    result = w.execute("ocr_read", {"image_path": "/no/such/file.png"}, dry_run=False)
    assert result.performed is False
    assert result.blocked is True


# ---------------------------------------------------------------------------
# region 裁剪
# ---------------------------------------------------------------------------

def test_ocr_with_valid_region():
    w = OCRWorker()
    img = _make_text_image("Region Test ABC", (300, 80))
    b64 = _img_to_base64(img)
    # 裁剪左半部分（应该只识别到 "Region Test"）
    result = w.execute("ocr_read", {"image_b64": b64, "region": [0, 0, 150, 80]}, dry_run=False)
    assert result.performed is True
    # 右半部分被裁掉，"ABC"不应出现（至少置信度低或缺失）
    text = result.data["text"].lower()
    assert "region" in text or "test" in text


def test_invalid_region_blocked():
    w = OCRWorker()
    img = _make_text_image("test")
    b64 = _img_to_base64(img)
    result = w.execute("ocr_read", {"image_b64": b64, "region": [100, 100, 50, 50]}, dry_run=False)
    assert result.performed is False
    assert result.blocked is True


# ---------------------------------------------------------------------------
# Engine 集成（dry_run 路由验证）
# ---------------------------------------------------------------------------

def _build_minimal_wf() -> Workflow:
    return Workflow(
        id="wf_ocr_test",
        name="OCR 测试流程",
        nodes=[
            Node(id="start", type=NodeType.start, label="开始", next="ocr1"),
            Node(id="ocr1", type=NodeType.atomic, label="OCR 识别",
                 params={"atomic_action": "ocr_read", "image_b64": "dummy"},
                 next="end"),
            Node(id="end", type=NodeType.end, label="结束"),
        ],
    )


class _FakeOCRWorker:
    """注入 engine 的 mock OCR worker，避免真实调用 RapidOCR。"""

    def execute(self, action_type, params, dry_run):
        from ai_shadowbot.actions import Action
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=not dry_run,
            blocked=False,
            summary="fake ocr",
            data={"text": "fake text", "blocks": [], "block_count": 0},
        )


def test_engine_routes_ocr_node():
    """验证引擎在 dry_run 模式下正确路由 ocr_read 节点。"""
    guardrails = Guardrails()
    engine = Engine(
        executor=Executor(dry_run=True, guardrails=guardrails,
                          emergency_stop=EmergencyStop()),
        guardrails=guardrails,
    )
    wf = _build_minimal_wf()
    result = engine.dry_run(wf)
    assert result.success
    ocr_logs = [l for l in result.node_logs if l.node_id == "ocr1"]
    assert len(ocr_logs) == 1
    assert ocr_logs[0].status == "SUCCESS"


def test_engine_without_injection_still_works():
    """未注入 ocr_worker 时，engine 自动创建 OCRWorker。"""
    guardrails = Guardrails()
    engine = Engine(
        executor=Executor(dry_run=True, guardrails=guardrails,
                          emergency_stop=EmergencyStop()),
        guardrails=guardrails,
    )
    wf = Workflow(
        id="wf_min",
        name="min",
        nodes=[
            Node(id="start", type=NodeType.start, label="开始", next="ocr1"),
            Node(id="ocr1", type=NodeType.atomic, label="OCR",
                 params={"atomic_action": "ocr_read", "image_path": "test.png"},
                 next="end"),
            Node(id="end", type=NodeType.end, label="结束"),
        ],
    )
    result = engine.dry_run(wf)
    assert result.success
    ocr_logs = [l for l in result.node_logs if l.node_id == "ocr1"]
    assert len(ocr_logs) == 1


# ---------------------------------------------------------------------------
# 引擎 routing with unknown type
# ---------------------------------------------------------------------------

def test_unknown_action_routed_to_executor():
    ocr = OCRWorker()
    result = ocr.execute("ocr_unknown", {}, dry_run=True)
    assert result.performed is False
    assert result.blocked is True
