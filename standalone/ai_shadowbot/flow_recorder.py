#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F045 录制器（后端半）：人工操作事件序列 → 工作流节点图。

职责边界：
- 本模块**不做**全局鼠标键盘钩子（那是前端/桌面端录制 UI 的事，产品化阶段接入）。
- 只负责：接收录制事件流（HTTP 推送的结构化事件）→ 清洗/合并 → 生成可执行的
  Workflow DAG（通过 WorkflowSchema 校验），可直接保存进画布或交给 Engine 执行。

事件协议（每个事件是一个 dict）：
    {"type": "click",    "t": 1.0, "x": 100, "y": 200,
     "button": "left|right|double", "selector": {...可选，拾取器产物...}}
    {"type": "key",      "t": 2.0, "key": "a" / "enter" / "ctrl+c"}
    {"type": "text",     "t": 3.0, "text": "hello", "selector": {...可选...}}
    {"type": "scroll",   "t": 4.0, "dx": 0, "dy": 120}
    {"type": "navigate", "t": 5.0, "url": "https://example.com"}

转换规则（§F045）：
1. 事件按时间戳排序；相邻事件间隔 >= idle_threshold（默认 3s）→ 插入 wait 节点。
2. 连续单字符 key 事件合并为一个 type_text 节点；命名键（enter/ctrl+c 等）→ key_press。
3. click 带 selector → ui_click_element（语义通道，稳健）；否则坐标 click/double_click/right_click。
4. text 带 selector → ui_set_text；否则 type_text。
5. 生成的 DAG 必过 WorkflowSchema.validate（start/end 唯一、无环、引用有效）。
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ai_shadowbot.workflow import Node, NodeType, Workflow, WorkflowSchema

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

SUPPORTED_EVENT_TYPES = frozenset({"click", "key", "text", "scroll", "navigate"})

#: 命名键集合之外的判定：单字符且可打印 → 视为文本输入的一部分
_NAMED_KEY_HINTS = ("+",)  # 含组合符的一律当命名键（ctrl+c 等）

MAX_EVENTS_PER_SESSION = 10000
MAX_SESSIONS = 50
DEFAULT_IDLE_THRESHOLD = 3.0
DEFAULT_MAX_WAIT = 300.0


def _is_text_char(key: str) -> bool:
    """单个可打印字符（含空格）→ 可合并进 type_text。"""
    if len(key) == 1 and key.isprintable():
        return True
    if key == "space":
        return True
    return False


def _char_of(key: str) -> str:
    return " " if key == "space" else key


# ---------------------------------------------------------------------------
# 事件 → 节点图 转换器（纯函数，可单测）
# ---------------------------------------------------------------------------

@dataclass
class ConvertResult:
    workflow: Workflow
    accepted: int          # 参与转换的事件数
    skipped: int           # 未知类型/畸形事件数
    node_count: int        # 生成的业务节点数（不含 start/end）


def _clean_events(raw_events: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """过滤未知类型/缺字段的畸形事件，按时间排序。返回 (clean, skipped)。"""
    clean: List[Dict[str, Any]] = []
    skipped = 0
    for ev in raw_events:
        if not isinstance(ev, dict):
            skipped += 1
            continue
        etype = ev.get("type")
        if etype not in SUPPORTED_EVENT_TYPES:
            skipped += 1
            continue
        if etype == "click" and ("x" not in ev or "y" not in ev) and not ev.get("selector"):
            skipped += 1
            continue
        if etype == "key" and not ev.get("key"):
            skipped += 1
            continue
        if etype == "text" and not ev.get("text"):
            skipped += 1
            continue
        if etype == "navigate" and not ev.get("url"):
            skipped += 1
            continue
        clean.append(ev)
    clean.sort(key=lambda e: float(e.get("t", 0.0)))
    return clean, skipped


def _merge_key_runs(events: List[Dict[str, Any]],
                    idle_threshold: float) -> List[Dict[str, Any]]:
    """把连续的单字符 key 事件合并为 text 事件（间隔 < idle_threshold 才合并）。"""
    out: List[Dict[str, Any]] = []
    buf: List[str] = []
    buf_start_t = 0.0
    last_t = 0.0

    def _flush():
        nonlocal buf
        if buf:
            out.append({"type": "text", "t": buf_start_t, "text": "".join(buf)})
            buf = []

    for ev in events:
        t = float(ev.get("t", 0.0))
        key = str(ev.get("key", ""))
        is_char_key = (ev["type"] == "key" and _is_text_char(key)
                       and (key == "space" or "+" not in key))
        if is_char_key:
            # 单字符按键：尝试并入缓冲
            if buf and (t - last_t) >= idle_threshold:
                _flush()
            if not buf:
                buf_start_t = t
            buf.append(_char_of(key))
            last_t = t
            continue
        _flush()
        out.append(ev)
        last_t = t
    _flush()
    return out


def _click_node(ev: Dict[str, Any], nid: str) -> Node:
    button = str(ev.get("button", "left")).lower()
    if ev.get("double") or button == "double":
        button = "double"
    selector = ev.get("selector")
    if isinstance(selector, dict) and selector:
        btn_map = {"left": "click", "double": "double", "right": "right"}
        return Node(
            id=nid, type=NodeType.atomic,
            label=f"点击元素（{btn_map.get(button, 'click')}）",
            params={"atomic_action": "ui_click_element",
                    "selector": selector,
                    "button": btn_map.get(button, "click")},
        )
    type_map = {"left": "click", "double": "double_click", "right": "right_click"}
    atype = type_map.get(button, "click")
    x, y = int(ev.get("x", 0)), int(ev.get("y", 0))
    label_map = {"click": "单击", "double_click": "双击", "right_click": "右键单击"}
    return Node(
        id=nid, type=NodeType.atomic,
        label=f"{label_map[atype]} ({x},{y})",
        params={"atomic_action": atype, "x": x, "y": y},
    )


def _text_node(ev: Dict[str, Any], nid: str) -> Node:
    text = str(ev.get("text", ""))
    selector = ev.get("selector")
    if isinstance(selector, dict) and selector:
        return Node(
            id=nid, type=NodeType.atomic, label=f"元素输入: {text[:20]}",
            params={"atomic_action": "ui_set_text",
                    "selector": selector, "text": text},
        )
    return Node(
        id=nid, type=NodeType.atomic, label=f"输入文本: {text[:20]}",
        params={"atomic_action": "type_text", "text": text},
    )


def events_to_workflow(raw_events: List[Dict[str, Any]],
                       name: str = "",
                       idle_threshold: float = DEFAULT_IDLE_THRESHOLD,
                       max_wait: float = DEFAULT_MAX_WAIT) -> ConvertResult:
    """录制事件序列 → 校验过的 Workflow。

    空事件列表也合法：产出 start→end 的空流程。
    """
    clean, skipped = _clean_events(list(raw_events or []))
    merged = _merge_key_runs(clean, idle_threshold)

    nodes: List[Node] = [Node(id="start", type=NodeType.start, label="开始")]
    seq = 0
    prev_t: Optional[float] = None

    def _next_id() -> str:
        nonlocal seq
        seq += 1
        return f"rec_{seq}"

    for ev in merged:
        t = float(ev.get("t", 0.0))
        # 规则 1：空闲间隔 → wait 节点
        if prev_t is not None:
            gap = t - prev_t
            if gap >= idle_threshold:
                secs = round(min(gap, max_wait), 1)
                nid = _next_id()
                nodes.append(Node(id=nid, type=NodeType.wait,
                                  label=f"等待 {secs}s",
                                  params={"seconds": secs}))
        prev_t = t

        etype = ev["type"]
        if etype == "click":
            nodes.append(_click_node(ev, _next_id()))
        elif etype == "text":
            nodes.append(_text_node(ev, _next_id()))
        elif etype == "key":
            key = str(ev["key"])
            nodes.append(Node(
                id=_next_id(), type=NodeType.atomic, label=f"按键 {key}",
                params={"atomic_action": "key_press", "key": key},
            ))
        elif etype == "scroll":
            dx, dy = int(ev.get("dx", 0)), int(ev.get("dy", 0))
            nodes.append(Node(
                id=_next_id(), type=NodeType.atomic, label=f"滚动 ({dx},{dy})",
                params={"atomic_action": "scroll", "dx": dx, "dy": dy},
            ))
        elif etype == "navigate":
            url = str(ev["url"])
            nodes.append(Node(
                id=_next_id(), type=NodeType.atomic, label=f"打开网页 {url[:30]}",
                params={"atomic_action": "browser_navigate", "url": url},
            ))

    nodes.append(Node(id="end", type=NodeType.end, label="结束"))
    # 线性链接 next
    for i in range(len(nodes) - 1):
        nodes[i].next = nodes[i + 1].id

    wf = Workflow(
        id=f"rec_{uuid.uuid4().hex[:8]}",
        name=name or f"录制流程 {time.strftime('%Y-%m-%d %H:%M')}",
        nodes=nodes,
        description="由录制器自动生成（F045）",
        metadata={"source": "recorder", "event_count": len(clean)},
    )
    WorkflowSchema.validate(wf)  # 生成的图必须过 9 条约束
    return ConvertResult(workflow=wf, accepted=len(clean),
                         skipped=skipped, node_count=seq)


# ---------------------------------------------------------------------------
# 录制会话（服务端缓冲事件；线程安全）
# ---------------------------------------------------------------------------

class RecorderError(Exception):
    pass


@dataclass
class RecorderSession:
    id: str
    name: str = ""
    idle_threshold: float = DEFAULT_IDLE_THRESHOLD
    status: str = "recording"          # recording | stopped
    created_at: float = field(default_factory=time.time)
    events: List[Dict[str, Any]] = field(default_factory=list)
    result: Optional[ConvertResult] = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_events(self, evs: List[Dict[str, Any]]) -> Tuple[int, int]:
        """追加一批事件。返回 (accepted, rejected_overflow)。"""
        with self._lock:
            if self.status != "recording":
                raise RecorderError("会话已停止，无法追加事件")
            room = MAX_EVENTS_PER_SESSION - len(self.events)
            if room <= 0:
                return 0, len(evs)
            accepted = evs[:room]
            self.events.extend(accepted)
            return len(accepted), len(evs) - len(accepted)

    def stop(self, name: str = "") -> ConvertResult:
        """停止录制并转换为工作流（幂等：重复 stop 返回已生成结果）。"""
        with self._lock:
            if self.status == "stopped" and self.result is not None:
                return self.result
            self.status = "stopped"
            self.result = events_to_workflow(
                self.events,
                name=name or self.name,
                idle_threshold=self.idle_threshold,
            )
            return self.result

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            d: Dict[str, Any] = {
                "id": self.id,
                "name": self.name,
                "status": self.status,
                "event_count": len(self.events),
                "created_at": self.created_at,
                "idle_threshold": self.idle_threshold,
            }
            if self.result is not None:
                d["node_count"] = self.result.node_count
                d["skipped"] = self.result.skipped
            return d


class RecorderManager:
    """录制会话注册表（线程安全）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions: Dict[str, RecorderSession] = {}

    def start(self, name: str = "",
              idle_threshold: float = DEFAULT_IDLE_THRESHOLD) -> RecorderSession:
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                # 优先淘汰最老的已停止会话
                stopped = sorted(
                    (s for s in self._sessions.values() if s.status == "stopped"),
                    key=lambda s: s.created_at,
                )
                if not stopped:
                    raise RecorderError(f"录制会话数已达上限 {MAX_SESSIONS}")
                del self._sessions[stopped[0].id]
            sid = f"recs_{uuid.uuid4().hex[:8]}"
            sess = RecorderSession(id=sid, name=name,
                                   idle_threshold=float(idle_threshold))
            self._sessions[sid] = sess
            return sess

    def get(self, sid: str) -> Optional[RecorderSession]:
        with self._lock:
            return self._sessions.get(sid)

    def list(self) -> List[Dict[str, Any]]:
        with self._lock:
            sessions = list(self._sessions.values())
        return [s.snapshot() for s in sorted(sessions, key=lambda s: s.created_at)]

    def discard(self, sid: str) -> bool:
        with self._lock:
            return self._sessions.pop(sid, None) is not None
