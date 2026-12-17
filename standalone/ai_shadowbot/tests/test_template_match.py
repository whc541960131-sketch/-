"""F029 模板匹配定位通道 —— 单元测试。

覆盖：numpy NCC 定位正确性、阈值拒绝、region 限定搜索、dry_run 确定性 mock、
给定截图匹配、缺失/未找到护栏拦截、引擎 dry_run 数据流注册、planner 类型同步。

铁律：全部用例不截活屏、不 import pyautogui；cv2 不可用时自动走 numpy 兜底。
"""

import numpy as np
import pytest
from PIL import Image

from ai_shadowbot.actions import ALLOWED_ACTION_TYPES, Action
from ai_shadowbot.executor import ExecResult
from ai_shadowbot.image_matcher import (
    TemplateMatchResult,
    load_image,
    make_mock_screen,
    match_template,
)
from ai_shadowbot.ui_worker import UIWorker


def _random_template(seed=0, h=30, w=40):
    return np.random.RandomState(seed).randint(0, 256, (h, w, 3), dtype=np.uint8)


def _save(arr, path):
    Image.fromarray(arr.astype("uint8")).save(path)


def _make_engine():
    from ai_shadowbot.engine import Engine
    from ai_shadowbot.executor import Executor
    from ai_shadowbot.guardrails import Guardrails

    g = Guardrails(strategy="skip")
    return Engine(executor=Executor(guardrails=g, dry_run=True),
                  guardrails=g, dry_run=True)


def _wf(action_type, params, node_id="ui1"):
    from ai_shadowbot.workflow import Node, NodeType, Workflow

    return Workflow(
        id="wf", name="t",
        nodes=[
            Node(id="start", type=NodeType.start, next=node_id),
            Node(id=node_id, type=NodeType.atomic, next="end",
                  params={"atomic_action": action_type, **params}),
            Node(id="end", type=NodeType.end),
        ],
        variables={},
    )


# ---------------------------------------------------------------------------
# image_matcher 核心算法
# ---------------------------------------------------------------------------
def test_match_finds_known_location():
    tmpl = _random_template(seed=1)
    screen, known = make_mock_screen(tmpl, (100, 100))
    res = match_template(screen, tmpl, threshold=0.8)
    assert res is not None
    tw, th = tmpl.shape[1], tmpl.shape[0]
    assert res.center == (100 + tw // 2, 100 + th // 2)
    assert res.confidence > 0.99  # 精确嵌入应近 1.0


def test_match_threshold_rejects_low():
    tmpl = _random_template(seed=2)
    screen, _ = make_mock_screen(tmpl, (100, 100))
    # 提高阈值到不可能达到的高度 → 拒绝
    assert match_template(screen, tmpl, threshold=1.5) is None


def test_match_absent_on_uniform_bg():
    tmpl = _random_template(seed=3)
    screen = np.full((600, 800, 3), 240, dtype=np.uint8)  # 纯色背景，无模板
    assert match_template(screen, tmpl, threshold=0.8) is None


def test_match_region_limits_search():
    tmpl = _random_template(seed=4)
    screen, _ = make_mock_screen(tmpl, (500, 400))  # 贴在右下
    # 搜索区仅左上 200x200 → 找不到
    assert match_template(screen, tmpl, threshold=0.8,
                          region=[0, 0, 200, 200]) is None
    # 全屏搜索 → 命中
    res = match_template(screen, tmpl, threshold=0.8)
    assert res is not None
    tw, th = tmpl.shape[1], tmpl.shape[0]
    assert res.center == (500 + tw // 2, 400 + th // 2)


def test_make_mock_screen_rect():
    tmpl = _random_template(seed=5)
    screen, known = make_mock_screen(tmpl, (120, 80), screen_size=(640, 480))
    assert known == (120, 80, tmpl.shape[1], tmpl.shape[0])
    assert screen.shape == (480, 640, 3)


def test_load_image_shape(tmp_path):
    tmpl = _random_template(seed=6)
    p = tmp_path / "t.png"
    _save(tmpl, p)
    arr = load_image(str(p))
    assert arr.shape == tmpl.shape
    assert arr.dtype == np.uint8


def test_result_to_dict_shape():
    r = TemplateMatchResult(x=10, y=20, w=40, h=30, confidence=0.9)
    d = r.to_dict()
    assert d["center"] == [30, 35]
    assert isinstance(d["confidence"], float)
    assert set(d.keys()) >= {"x", "y", "w", "h", "confidence", "center"}


# ---------------------------------------------------------------------------
# UIWorker.ui_template_match
# ---------------------------------------------------------------------------
def test_ui_template_match_dry_run_mock(tmp_path):
    tmpl = _random_template(seed=7)
    p = tmp_path / "t.png"
    _save(tmpl, p)
    worker = UIWorker()
    res = worker.execute("ui_template_match",
                         {"template": str(p)}, dry_run=True)
    assert isinstance(res, ExecResult)
    assert res.blocked is False
    assert res.performed is False
    assert res.data["center"] == [100 + tmpl.shape[1] // 2,
                                  100 + tmpl.shape[0] // 2]


def test_ui_template_match_with_screenshot_param(tmp_path):
    tmpl = _random_template(seed=8)
    tp = tmp_path / "t.png"
    sp = tmp_path / "s.png"
    _save(tmpl, tp)
    screen, known = make_mock_screen(tmpl, (200, 150))
    _save(screen, sp)
    worker = UIWorker()
    res = worker.execute("ui_template_match",
                         {"template": str(tp), "screenshot": str(sp)},
                         dry_run=True)
    assert res.blocked is False
    tw, th = tmpl.shape[1], tmpl.shape[0]
    assert res.data["center"] == [200 + tw // 2, 150 + th // 2]


def test_ui_template_match_missing_template_blocked():
    worker = UIWorker()
    res = worker.execute("ui_template_match", {}, dry_run=True)
    assert res.blocked is True
    assert "template" in res.reason


def test_ui_template_match_not_found_blocked(tmp_path):
    tmpl = _random_template(seed=9)
    tp = tmp_path / "t.png"
    _save(tmpl, tp)
    screen = np.full((600, 800, 3), 200, dtype=np.uint8)  # 无模板
    sp = tmp_path / "s.png"
    _save(screen, sp)
    worker = UIWorker()
    res = worker.execute("ui_template_match",
                         {"template": str(tp), "screenshot": str(sp)},
                         dry_run=True)
    assert res.blocked is True


# ---------------------------------------------------------------------------
# 引擎集成：dry_run 数据流注册
# ---------------------------------------------------------------------------
def test_engine_dry_run_registers_center(tmp_path):
    tmpl = _random_template(seed=10)
    tp = tmp_path / "t.png"
    _save(tmpl, tp)
    eng = _make_engine()
    wf = _wf("ui_template_match", {"template": str(tp)})
    result = eng.dry_run(wf)
    assert result.success is True
    ui_node = [n for n in result.node_logs if n.node_id == "ui1"][0]
    assert ui_node.status == "SUCCESS"
    # 注册进 _node_outputs，供下游 {{nodes.ui1.output}} 引用
    assert eng._node_outputs["ui1"]["center"] == [
        100 + tmpl.shape[1] // 2, 100 + tmpl.shape[0] // 2]


def test_type_registered_in_allowlist():
    assert "ui_template_match" in ALLOWED_ACTION_TYPES


def test_action_instance_constructible():
    a = Action(type="ui_template_match",
               params={"template": "x.png", "threshold": 0.9})
    assert a.type == "ui_template_match"
    assert a.params["threshold"] == 0.9
