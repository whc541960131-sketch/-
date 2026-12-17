"""模板市场（F040）：把 agent loop 跑通的成功路径固化为可复用节点图。

与 agent_loop 解耦：AgentLoop 仅依赖本模块的 `TemplateMarket` 鸭子类型
（需有 `save_template(name, workflow, source=...)` 方法），template_market 不
反向 import agent_loop，避免循环依赖。

模板本质是「Workflow 的 to_dict() 快照」，可直接被 Engine 复跑——
即"AI 替代人工录制器"：AI 自己执行成功后，把操作序列沉淀为可复用流程。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class TemplateRecord:
    """一条已固化的流程模板。"""
    name: str
    workflow: Dict[str, Any]          # Workflow.to_dict() 快照
    tags: List[str] = field(default_factory=list)
    source: str = "agent_loop"        # 来源：agent_loop / manual / recorder
    description: str = ""
    created_at: str = ""              # ISO 时间


class TemplateMarket:
    """流程模板存储（内存 + 可选 JSON 落盘）。"""

    def __init__(self, path: Optional[str] = None):
        self._path = path
        self._templates: Dict[str, TemplateRecord] = {}
        if path and os.path.exists(path):
            self._load()

    # -- 公共 API -------------------------------------------------------
    def save_template(
        self,
        name: str,
        workflow: Any,                       # Workflow 实例或已 to_dict 的 dict
        tags: Optional[List[str]] = None,
        source: str = "agent_loop",
        description: str = "",
    ) -> TemplateRecord:
        """固化一个模板。workflow 可为 Workflow 实例（自动 to_dict）或 dict。"""
        if hasattr(workflow, "to_dict"):
            wf_dict = workflow.to_dict()
        else:
            wf_dict = dict(workflow)
        rec = TemplateRecord(
            name=name,
            workflow=wf_dict,
            tags=list(tags or []),
            source=source,
            description=description,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )
        self._templates[name] = rec
        self._save()
        return rec

    def get_template(self, name: str) -> Optional[TemplateRecord]:
        return self._templates.get(name)

    def list_templates(self) -> List[TemplateRecord]:
        return list(self._templates.values())

    def remove_template(self, name: str) -> bool:
        if name in self._templates:
            del self._templates[name]
            self._save()
            return True
        return False

    # -- 持久化 ---------------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data.get("templates", []):
                rec = TemplateRecord(**item)
                self._templates[rec.name] = rec
        except Exception:
            self._templates = {}

    def _save(self) -> None:
        if not self._path:
            return
        try:
            payload = {"templates": [vars(r) for r in self._templates.values()]}
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except Exception:
            pass  # 落盘失败不致命
