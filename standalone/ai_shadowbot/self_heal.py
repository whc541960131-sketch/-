"""自愈执行相关的「失败模式」记录库（F039）。

与 AgentLoop 解耦：AgentLoop 仅依赖本模块的 `BlockingHistory` 鸭子类型
（需有 `record_failure(action, error, fix_action)` 方法），self_heal 不反向
import agent_loop，避免循环依赖。

BlockHistory 把「某动作 + 某类错误」记为一条 blocking 记录，供：
- 自愈器快速查到历史修正方案（lookup）；
- 运维/人工复盘失败模式（all_records / 文件落盘）。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from ai_shadowbot.actions import Action


@dataclass
class BlockingRecord:
    """一条失败模式记录。"""
    pattern: str                       # 去重键：f"{action_type}::{error_signature}"
    action_type: str
    error_signature: str
    suggested_fix: Optional[Dict[str, Any]] = None   # 历史成功修正（若有）
    hits: int = 0
    last_seen: str = ""                # ISO 时间


class BlockingHistory:
    """失败模式记录库（内存 + 可选 JSON 落盘）。

    AgentLoop 在执行失败且自愈未成功时调用 `record_failure`；自愈器可先用
    `lookup` 查历史修正方案。纯新增，不依赖任何执行引擎。
    """

    def __init__(self, path: Optional[str] = None):
        self._path = path
        self._records: Dict[str, BlockingRecord] = {}
        if path and os.path.exists(path):
            self._load()

    # -- 公共 API -------------------------------------------------------
    def record_failure(
        self,
        action: Action,
        error: str,
        fix_action: Optional[Action] = None,
    ) -> BlockingRecord:
        """记录一次失败（或累加已有记录命中数）。"""
        atype = getattr(action, "type", "unknown")
        sig = self._normalize(error)
        pattern = f"{atype}::{sig}"
        rec = self._records.get(pattern)
        if rec is None:
            rec = BlockingRecord(
                pattern=pattern,
                action_type=atype,
                error_signature=sig,
            )
            self._records[pattern] = rec
        rec.hits += 1
        rec.last_seen = datetime.now().isoformat(timespec="seconds")
        if fix_action is not None:
            try:
                rec.suggested_fix = fix_action.to_dict()
            except Exception:
                rec.suggested_fix = None
        self._save()
        return rec

    def lookup(
        self,
        action_type: str,
        error_signature: Optional[str] = None,
    ) -> Optional[BlockingRecord]:
        """查失败模式。给 error_signature 时精确匹配；否则按 action_type 前缀返回首条。"""
        if error_signature is not None:
            pat = f"{action_type}::{self._normalize(error_signature)}"
            return self._records.get(pat)
        prefix = f"{action_type}::"
        for rec in self._records.values():
            if rec.pattern.startswith(prefix):
                return rec
        return None

    def all_records(self) -> List[BlockingRecord]:
        return list(self._records.values())

    # -- 持久化 ---------------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            for item in data.get("records", []):
                rec = BlockingRecord(**item)
                self._records[rec.pattern] = rec
        except Exception:
            self._records = {}

    def _save(self) -> None:
        if not self._path:
            return
        try:
            payload = {
                "records": [vars(r) for r in self._records.values()],
            }
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except Exception:
            pass  # 落盘失败不致命

    @staticmethod
    def _normalize(error: str) -> str:
        """把易变部分（数字 / 路径 / 引号内容）折叠，提升同类错误命中率。"""
        import re
        s = str(error)
        s = re.sub(r"0x[0-9a-fA-F]+", "0xX", s)
        s = re.sub(r"\d+", "#", s)
        s = re.sub(r"[A-Za-z]:[\\/][^\s]+", "<path>", s)
        s = re.sub(r"\"[^\"]*\"", "<str>", s)
        return s.strip()[:200]
