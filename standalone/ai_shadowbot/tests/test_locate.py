"""GW1.3 AI 智能元素定位测试（ai_locate）。

覆盖：
  - dry_run 返回确定性 mock（performed=False, data.mock=True）
  - uia 命中 → 返回坐标 {x, y, confidence}
  - uia 未命中 → 回退 vision；vision 也未命中 → blocked + candidates
  - 参数校验：缺 desc → blocked
"""
import pytest

from ai_shadowbot.actions import Action, ACTION_TYPES
from ai_shadowbot.locate_worker import LocateWorker
from ai_shadowbot.executor import ExecResult


def test_ai_locate_registered():
    types = {a["type"] for a in ACTION_TYPES}
    assert "ai_locate" in types


def test_ai_locate_dry_run_mock():
    r = LocateWorker().execute(
        "ai_locate", {"desc": "登录按钮", "method": "auto"}, dry_run=True,
    )
    assert r.performed is False
    assert r.data.get("mock") is True


def test_ai_locate_missing_desc_blocked():
    r = LocateWorker().execute("ai_locate", {}, dry_run=True)
    assert r.performed is False and r.blocked is True


def test_ai_locate_uia_hit(monkeypatch):
    worker = LocateWorker()

    def fake_uia(self, desc):
        return {"x": 120, "y": 340, "label": desc, "confidence": 0.9}

    monkeypatch.setattr(LocateWorker, "_locate_via_uia", fake_uia)
    r = worker.execute("ai_locate", {"desc": "登录按钮", "method": "uia"}, dry_run=False)
    assert r.performed is True
    assert r.data["x"] == 120
    assert r.data["y"] == 340
    assert r.data["method"] == "uia"


def test_ai_locate_uia_miss_then_vision_hit(monkeypatch):
    worker = LocateWorker()

    def fake_uia(self, desc):
        raise RuntimeError("uia 未命中")

    def fake_vision(self, desc, b64):
        return {"x": 30, "y": 60, "label": desc, "confidence": 0.75}

    monkeypatch.setattr(LocateWorker, "_locate_via_uia", fake_uia)
    monkeypatch.setattr(LocateWorker, "_locate_via_vision", fake_vision)
    r = worker.execute(
        "ai_locate",
        {"desc": "保存", "method": "auto", "screenshot_b64": "aGVsbG8="},
        dry_run=False,
    )
    assert r.performed is True
    assert r.data["x"] == 30 and r.data["y"] == 60
    assert r.data["method"] == "vision"


def test_ai_locate_all_miss_blocked(monkeypatch):
    worker = LocateWorker()

    def fake_uia(self, desc):
        raise RuntimeError("uia 未命中")

    def fake_vision(self, desc, b64):
        return None

    monkeypatch.setattr(LocateWorker, "_locate_via_uia", fake_uia)
    monkeypatch.setattr(LocateWorker, "_locate_via_vision", fake_vision)
    r = worker.execute(
        "ai_locate",
        {"desc": "不存在的东西", "method": "auto", "screenshot_b64": "aGVsbG8="},
        dry_run=False,
    )
    assert r.performed is False and r.blocked is True
    assert isinstance(r.data.get("candidates"), list)


def test_ai_locate_vision_without_screenshot(monkeypatch):
    """vision 模式缺截图 → 优雅 blocked（不崩溃）。"""
    worker = LocateWorker()
    r = worker.execute(
        "ai_locate", {"desc": "按钮", "method": "vision"}, dry_run=False,
    )
    assert r.performed is False and r.blocked is True
