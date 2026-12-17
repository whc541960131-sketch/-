"""AI 大语言模型 worker（GW6.2）：ai_call 纯文本补全节点。

复用 planner 的 LLM 客户端抽象（MockLLMClient / OpenAIClient）：
- **dry_run**：返回确定性 mock 文本，绝不调用真实 LLM。
- **真实模式**：经 `Config.make_llm_client()` 取客户端；无 API key /
  mock 配置 → 清晰 `blocked`（绝不崩溃、绝不编造响应）。
"""
from __future__ import annotations

from typing import Any, Dict, List

from ai_shadowbot.actions import Action
from ai_shadowbot.config import Config
from ai_shadowbot.executor import ExecResult
from ai_shadowbot.planner import MockLLMClient

# 本 worker 负责的动作集合（引擎据此路由）
AI_ACTIONS = frozenset({
    "ai_call",
})


class AIActionWorker:
    """执行 AI 大语言模型类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "ai_call":
            return self._do_ai_call(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 AI 动作：{action_type}",
            summary=f"[错误] 未知 AI 动作 {action_type}",
        )

    def _build_messages(self, params: dict) -> List[Dict[str, str]]:
        messages: List[Dict[str, str]] = []
        system = str(params.get("system", "")).strip()
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": str(params.get("prompt", ""))})
        return messages

    def _do_ai_call(self, params: dict, dry_run: bool) -> ExecResult:
        prompt = str(params.get("prompt", "")).strip()
        if not prompt:
            return ExecResult(
                action=Action(type="ai_call", params=params),
                performed=False, blocked=True,
                reason="ai_call 缺少 prompt 参数",
                summary="[错误] ai_call 缺少 prompt",
            )
        temperature = float(params.get("temperature", 0.7))
        max_tokens = int(params.get("max_tokens", 2000))
        messages = self._build_messages(params)

        if dry_run:
            return ExecResult(
                action=Action(type="ai_call", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实调用 LLM",
                summary=f"[dry_run] ai_call(model={params.get('model', '') or 'default'})",
                data=f"[mock] {prompt[:80]}{'...' if len(prompt) > 80 else ''}",
            )
        try:
            config = Config.from_env()
            client = config.make_llm_client()
            # 无 api_key / mock 配置 → MockLLMClient：真实模式必须 blocked
            if isinstance(client, MockLLMClient):
                return ExecResult(
                    action=Action(type="ai_call", params=params),
                    performed=False, blocked=True,
                    reason="未配置 LLM_API_KEY（或 LLM_MOCK=1），无法真实调用大模型",
                    summary="[错误] ai_call 缺 LLM_API_KEY",
                )
            text = client.complete(messages, temperature=temperature, max_tokens=max_tokens)
        except Exception as e:
            return ExecResult(
                action=Action(type="ai_call", params=params),
                performed=False, blocked=True,
                reason=f"LLM 调用失败：{e}", error=str(e),
                summary="[错误] ai_call 失败",
            )
        return ExecResult(
            action=Action(type="ai_call", params=params),
            performed=True, blocked=False,
            summary=f"[执行] ai_call 返回 {len(text)} 字符",
            data=text,
        )
