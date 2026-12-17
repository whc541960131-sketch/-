"""F045 录制器单元测试：事件序列 → 节点图转换 + 会话管理。

纯内存，不依赖 FastAPI / Engine / pyautogui。
"""
from __future__ import annotations

import pytest

from ai_shadowbot.flow_recorder import (
    DEFAULT_IDLE_THRESHOLD,
    MAX_EVENTS_PER_SESSION,
    ConvertResult,
    RecorderError,
    RecorderManager,
    RecorderSession,
    events_to_workflow,
)
from ai_shadowbot.workflow import NodeType, WorkflowSchema


# ---------------------------------------------------------------------------
# 转换器
# ---------------------------------------------------------------------------

def _types(wf):
    """业务节点的 atomic_action / 类型序列（跳过 start/end）。"""
    out = []
    for n in wf.nodes:
        if n.type in (NodeType.start, NodeType.end):
            continue
        if n.type == NodeType.wait:
            out.append("wait")
        else:
            out.append(n.params.get("atomic_action"))
    return out


def test_empty_events_yields_valid_minimal_workflow():
    r = events_to_workflow([])
    assert r.node_count == 0
    assert [n.type for n in r.workflow.nodes] == [NodeType.start, NodeType.end]
    WorkflowSchema.validate(r.workflow)  # 不抛异常


def test_click_coordinate_and_selector_channels():
    events = [
        {"type": "click", "t": 0.0, "x": 10, "y": 20},
        {"type": "click", "t": 0.5, "x": 30, "y": 40, "button": "right"},
        {"type": "click", "t": 1.0, "selector": {"control_type": "Button", "name": "确定"}},
    ]
    r = events_to_workflow(events)
    assert _types(r.workflow) == ["click", "right_click", "ui_click_element"]
    sel_node = r.workflow.nodes[3]
    assert sel_node.params["selector"]["name"] == "确定"
    assert sel_node.params["button"] == "click"


def test_double_click_via_button_and_flag():
    events = [
        {"type": "click", "t": 0.0, "x": 1, "y": 1, "button": "double"},
        {"type": "click", "t": 0.5, "x": 2, "y": 2, "double": True},
    ]
    r = events_to_workflow(events)
    assert _types(r.workflow) == ["double_click", "double_click"]


def test_consecutive_char_keys_merge_to_type_text():
    events = [
        {"type": "key", "t": 0.0, "key": "h"},
        {"type": "key", "t": 0.1, "key": "i"},
        {"type": "key", "t": 0.2, "key": "space"},
        {"type": "key", "t": 0.3, "key": "!"},
        {"type": "key", "t": 0.4, "key": "enter"},
    ]
    r = events_to_workflow(events)
    kinds = _types(r.workflow)
    assert kinds == ["type_text", "key_press"]
    text_node = r.workflow.nodes[1]
    assert text_node.params["text"] == "hi !"
    key_node = r.workflow.nodes[2]
    assert key_node.params["key"] == "enter"


def test_combo_keys_stay_key_press():
    events = [{"type": "key", "t": 0.0, "key": "ctrl+c"}]
    r = events_to_workflow(events)
    assert _types(r.workflow) == ["key_press"]


def test_idle_gap_inserts_wait_node():
    events = [
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
        {"type": "click", "t": 5.0, "x": 2, "y": 2},   # 5s 空闲 >= 3s 阈值
    ]
    r = events_to_workflow(events)
    kinds = _types(r.workflow)
    assert kinds == ["click", "wait", "click"]
    wait_node = [n for n in r.workflow.nodes if n.type == NodeType.wait][0]
    assert wait_node.params["seconds"] == 5.0


def test_idle_gap_below_threshold_no_wait():
    events = [
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
        {"type": "click", "t": 2.0, "x": 2, "y": 2},
    ]
    r = events_to_workflow(events)
    assert "wait" not in _types(r.workflow)


def test_wait_capped_at_max_wait():
    events = [
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
        {"type": "click", "t": 9999.0, "x": 2, "y": 2},
    ]
    r = events_to_workflow(events, max_wait=60.0)
    wait_node = [n for n in r.workflow.nodes if n.type == NodeType.wait][0]
    assert wait_node.params["seconds"] == 60.0


def test_text_scroll_navigate_nodes():
    events = [
        {"type": "text", "t": 0.0, "text": "hello", "selector": {"name": "输入框"}},
        {"type": "text", "t": 0.5, "text": "world"},
        {"type": "scroll", "t": 1.0, "dx": 0, "dy": -120},
        {"type": "navigate", "t": 1.5, "url": "https://example.com"},
    ]
    r = events_to_workflow(events)
    assert _types(r.workflow) == ["ui_set_text", "type_text", "scroll", "browser_navigate"]


def test_malformed_and_unknown_events_skipped():
    events = [
        {"type": "alien", "t": 0.0},
        {"type": "click", "t": 0.1},               # 无坐标无 selector
        {"type": "key", "t": 0.2},                 # 无 key
        {"type": "navigate", "t": 0.3},            # 无 url
        "not-a-dict",
        {"type": "click", "t": 0.4, "x": 1, "y": 1},
    ]
    r = events_to_workflow(events)
    assert r.skipped == 5
    assert r.accepted == 1
    assert _types(r.workflow) == ["click"]


def test_events_sorted_by_timestamp():
    events = [
        {"type": "click", "t": 2.0, "x": 2, "y": 2},
        {"type": "click", "t": 1.0, "x": 1, "y": 1},
    ]
    r = events_to_workflow(events)
    biz = [n for n in r.workflow.nodes if n.type == NodeType.atomic]
    assert biz[0].params["x"] == 1
    assert biz[1].params["x"] == 2


def test_linear_chain_and_schema_valid():
    events = [{"type": "click", "t": float(i), "x": i, "y": i} for i in range(5)]
    r = events_to_workflow(events)
    # start → ... → end 全链路 next 相连
    for i, n in enumerate(r.workflow.nodes[:-1]):
        assert n.next == r.workflow.nodes[i + 1].id
    assert r.workflow.nodes[-1].next is None
    WorkflowSchema.validate(r.workflow)


# ---------------------------------------------------------------------------
# 会话与管理器
# ---------------------------------------------------------------------------

def test_session_lifecycle():
    mgr = RecorderManager()
    sess = mgr.start(name="演示录制")
    assert sess.status == "recording"
    accepted, overflow = sess.add_events([
        {"type": "click", "t": 0.0, "x": 1, "y": 1},
        {"type": "key", "t": 0.5, "key": "enter"},
    ])
    assert (accepted, overflow) == (2, 0)
    result = sess.stop()
    assert sess.status == "stopped"
    assert result.node_count == 2
    assert result.workflow.name == "演示录制"
    # 幂等：重复 stop 返回同一结果
    assert sess.stop() is result


def test_add_events_after_stop_rejected():
    mgr = RecorderManager()
    sess = mgr.start()
    sess.stop()
    with pytest.raises(RecorderError):
        sess.add_events([{"type": "click", "t": 0.0, "x": 1, "y": 1}])


def test_event_overflow_cap():
    sess = RecorderSession(id="s1")
    sess.events = [{"type": "click", "t": 0.0, "x": 1, "y": 1}] * (MAX_EVENTS_PER_SESSION - 1)
    accepted, overflow = sess.add_events([{"type": "key", "t": 1.0, "key": "a"}] * 5)
    assert accepted == 1
    assert overflow == 4


def test_manager_get_list_discard():
    mgr = RecorderManager()
    s1 = mgr.start(name="a")
    s2 = mgr.start(name="b")
    assert mgr.get(s1.id) is s1
    ids = [s["id"] for s in mgr.list()]
    assert ids == [s1.id, s2.id]
    assert mgr.discard(s1.id) is True
    assert mgr.discard(s1.id) is False
    assert mgr.get(s1.id) is None
