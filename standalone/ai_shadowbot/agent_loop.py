"""Agent Loop 引擎（F038）：AI 全程自主操控闭环。

把"单轮编译执行"升级为"多轮 agent loop"：
    goal → 观测(截图 + UIA 树) → LLM 决策下一动作 → 护栏 → 执行 → 再观测
循环直到：目标达成 / 超步数(默认 ≤30) / 紧急停止；全程节点级日志。

设计要点（与 F025~F036 同构，纯新增，不改动既有引擎）：
- **decider 可注入**：真实环境传 LLM 决策器（OpenAI function calling），测试传脚本化/
  确定性 decider，无需真实 LLM 即可验证闭环。
- **执行复用引擎**：每步决策出的原子动作构造为单节点工作流，复用 Engine（含 guardrails
  + 全部 worker），保证执行语义与画布节点完全一致。
- **观测复用 F025**：observation 含 UIA 无障碍树（dry_run mock）+ 截图 base64。
- **硬护栏**：max_steps 上限 + 每步过 guardrails + 紧急停止可中断。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ai_shadowbot.actions import Action, validate_action
from ai_shadowbot.engine import Engine
from ai_shadowbot.guardrails import BLOCK, CONFIRM, Guardrails, EmergencyStop
from ai_shadowbot.workflow import Node, NodeType, Workflow


# 决策器返回结构约定：
#   {"action": {"type": str, "params": dict}}  → 执行该原子动作
#   {"done": True, "result": Any}              → 目标达成，结束
#   {"action": None, "error": str}             → 决策失败，结束
DeciderFn = Callable[[str, "Observation", List[Dict[str, Any]]], Dict[str, Any]]

# 自愈器：给定「失败动作 + 错误 + 当前观测」返回修正后的动作，或 None（无法自愈）。
# 真实环境接 LLM（读失败上下文+截图提修正动作），测试传确定性 healer。
HealerFn = Callable[["Action", str, "Observation"], Optional["Action"]]

# F042 人机协作（后端半）钩子类型：
#  - StepHookFn：每步观测/执行后回调（实时直播给前端/WS 客户端），异常被忽略不致命。
#  - ConfirmationFn：护栏判 CONFIRM 时回调，返回 True=人工批准继续 / False=拒绝终止。
StepHookFn = Callable[["Observation", Dict[str, Any]], None]
ConfirmationFn = Callable[["Action", "Observation"], bool]


@dataclass
class Observation:
    """一步观测快照。"""
    goal: str
    step: int
    screenshot: Optional[str] = None          # base64 PNG（供 LLM 视觉观测）
    uia_tree: List[Dict[str, Any]] = field(default_factory=list)  # F025 无障碍树（扁平）
    history: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class AgentLoopResult:
    success: bool
    goal: str
    steps: int
    reason: str = ""
    history: List[Dict[str, Any]] = field(default_factory=list)
    final_observation: Optional[Observation] = None


class AgentLoop:
    """目标驱动的自主操控循环。"""

    def __init__(
        self,
        engine: Engine,
        observer: Any,                       # 提供 get_tree() / get_screenshot()
        decider: DeciderFn,
        guardrails: Optional[Guardrails] = None,
        emergency_stop: Optional[EmergencyStop] = None,
        max_steps: int = 30,
        # —— F039 自愈执行扩展（默认关闭，不改变既有行为）——
        healer: Optional[HealerFn] = None,
        blocking_history: Optional[Any] = None,   # duck-typed: 需有 record_failure()
        max_retries: int = 2,
        # —— F040 AI 流程生成 v2（默认关闭，不改变既有行为）——
        template_market: Optional[Any] = None,    # duck-typed: 需有 save_template()
        template_name: Optional[str] = None,
        # —— F042 人机协作（后端半，默认关闭，不改变既有行为）——
        on_step: Optional[StepHookFn] = None,     # 每步观测/执行后回调（实时直播）
        confirmation: Optional[ConfirmationFn] = None,  # CONFIRM 时回调，True=批准
    ):
        self.engine = engine
        self.observer = observer
        self.decider = decider
        self.guardrails = guardrails or engine.guardrails
        self.emergency_stop = emergency_stop
        self.max_steps = max(1, min(max_steps, 30))  # 硬上限 30
        self.healer = healer
        self.blocking_history = blocking_history
        self.max_retries = max(0, max_retries)
        self._retries_left = self.max_retries
        self.template_market = template_market
        self.template_name = template_name
        self.on_step = on_step
        self.confirmation = confirmation

    # ------------------------------------------------------------------
    def run(self, goal: str, dry_run: bool = True) -> AgentLoopResult:
        """执行 agent loop，返回最终结果。"""
        history: List[Dict[str, Any]] = []
        started_at = time.time()

        for step in range(1, self.max_steps + 1):
            # 紧急停止
            if self.emergency_stop is not None and self.emergency_stop.is_stopped():
                return AgentLoopResult(
                    success=False, goal=goal, steps=step - 1,
                    reason="紧急停止触发", history=history,
                )

            # 1. 观测
            obs = self._observe(goal, step, history)
            if self.on_step is not None:
                try:
                    self.on_step(obs, {"step": step, "phase": "observe"})
                except Exception:
                    pass  # 直播回调异常不致命

            # 2. 决策
            try:
                decision = self.decider(goal, obs, history)
            except Exception as e:
                return AgentLoopResult(
                    success=False, goal=goal, steps=step,
                    reason=f"决策器异常：{e}", history=history,
                    final_observation=obs,
                )
            if not isinstance(decision, dict):
                return AgentLoopResult(
                    success=False, goal=goal, steps=step,
                    reason="决策器返回值非法（非 dict）", history=history,
                    final_observation=obs,
                )

            # 3. 目标达成
            if decision.get("done"):
                # F040：把成功路径固化为可复用节点图，存入模板市场
                if self.template_market is not None and self.template_name:
                    try:
                        wf = self._history_to_workflow(history, self.template_name)
                        self.template_market.save_template(
                            self.template_name, wf, source="agent_loop",
                        )
                    except Exception:
                        pass  # 固化失败不致命，不影响闭环结果
                return AgentLoopResult(
                    success=True, goal=goal, steps=step,
                    reason=str(decision.get("result", "达成")),
                    history=history, final_observation=obs,
                )

            action_raw = decision.get("action")
            if action_raw is None:
                return AgentLoopResult(
                    success=False, goal=goal, steps=step,
                    reason=decision.get("error", "决策未给出动作"),
                    history=history, final_observation=obs,
                )

            # 4. 动作强校验（复用 actions.validate_action）
            try:
                action = validate_action(action_raw)
            except Exception as e:
                return AgentLoopResult(
                    success=False, goal=goal, steps=step,
                    reason=f"动作非法：{e}", history=history,
                    final_observation=obs,
                )

            # 5. 过护栏
            guard_result = self.guardrails.check(action)
            if guard_result.decision == BLOCK:
                return AgentLoopResult(
                    success=False, goal=goal, steps=step,
                    reason=f"护栏拦截：{guard_result.reason}", history=history,
                    final_observation=obs,
                )

            wf = self._single_step_workflow(action)

            if guard_result.decision == CONFIRM:
                # CONFIRM：需人工确认（F042 后端半）。无 confirmation 钩子 → 终止；
                # 有钩子则交外部决议：拒绝→终止，批准→本次临时放行 confirm 闸门后执行。
                if self.confirmation is None:
                    return AgentLoopResult(
                        success=False, goal=goal, steps=step,
                        reason=f"需人工确认（CONFIRM）：{guard_result.reason}", history=history,
                        final_observation=obs,
                    )
                try:
                    approved = self.confirmation(action, obs)
                except Exception:
                    approved = False
                if not approved:
                    return AgentLoopResult(
                        success=False, goal=goal, steps=step,
                        reason=f"人工拒绝执行（CONFIRM）：{guard_result.reason}",
                        history=history, final_observation=obs,
                    )
                # 人工已批准 → 本次执行临时放行 executor 的 confirm 闸门（执行完复位）
                executor = getattr(self.engine, "executor", None)
                prev_auto = getattr(executor, "auto_confirm", False) if executor else False
                if executor is not None:
                    executor.auto_confirm = True
                try:
                    res = self.engine.dry_run(wf) if dry_run else self.engine.execute(wf)
                finally:
                    if executor is not None:
                        executor.auto_confirm = prev_auto
            else:
                # 正常执行（复用 Engine，单节点工作流）
                try:
                    res = self.engine.dry_run(wf) if dry_run else self.engine.execute(wf)
                except Exception as e:
                    return AgentLoopResult(
                        success=False, goal=goal, steps=step,
                        reason=f"执行异常：{e}", history=history,
                        final_observation=obs,
                    )

            status = "SUCCESS" if res.success else "FAILED"
            record = {
                "step": step, "action": action_raw,
                "status": status,
                "logs": [getattr(n, "status", None) for n in res.node_logs],
            }
            if self.on_step is not None:
                try:
                    self.on_step(obs, record)
                except Exception:
                    pass
            history.append(record)
            # 执行失败：尝试自愈（F039）
            if not res.success:
                if self._try_heal(goal, step, action, res, obs, history, dry_run):
                    continue  # 自愈成功，进入下一步
                # 自愈失败/不可用 → 终止并记录 blocking
                if self.blocking_history is not None:
                    self.blocking_history.record_failure(
                        action, self._extract_error(res), None,
                    )
                return AgentLoopResult(
                    success=False, goal=goal, steps=step,
                    reason=f"第 {step} 步执行失败（自愈未成功）", history=history,
                    final_observation=obs,
                )

        # 步数耗尽
        return AgentLoopResult(
            success=False, goal=goal, steps=self.max_steps,
            reason=f"超过最大步数 {self.max_steps}", history=history,
        )

    # ------------------------------------------------------------------
    def _observe(self, goal: str, step: int, history: list) -> Observation:
        """获取当前观测：UIA 树 + 截图。"""
        tree: List[Dict[str, Any]] = []
        screenshot: Optional[str] = None
        try:
            if hasattr(self.observer, "get_tree"):
                tree = self.observer.get_tree()
            if hasattr(self.observer, "get_screenshot"):
                screenshot = self.observer.get_screenshot()
        except Exception:
            pass  # 观测失败不致命，决策器可基于历史继续
        return Observation(
            goal=goal, step=step, screenshot=screenshot,
            uia_tree=tree, history=list(history),
        )

    # ------------------------------------------------------------------
    def _extract_error(self, res: Any) -> str:
        """从单节点执行结果里提取人类可读错误（优先 node.error，再 action_result.reason）。"""
        try:
            for n in res.node_logs:
                if getattr(n, "status", None) != "SUCCESS":
                    if getattr(n, "error", None):
                        return n.error
                    ar = getattr(n, "action_result", None)
                    if ar is not None and getattr(ar, "reason", None):
                        return ar.reason
        except Exception:
            pass
        return "未知执行错误"

    def _try_heal(
        self, goal: str, step: int, action: Action, res: Any,
        obs: "Observation", history: list, dry_run: bool,
    ) -> bool:
        """F039 自愈：执行失败后尝试用 healer 修正并重试当前步。

        返回 True 表示自愈成功（调用方应 `continue` 进入下一步）；
        返回 False 表示无法自愈（调用方终止并记录 blocking）。
        自愈过程中任一环节不合法（修正动作非法 / 被护栏拦截 / 再次执行失败且无重试额度）
        均视为自愈失败。
        """
        if self.healer is None or self._retries_left <= 0:
            return False
        error = self._extract_error(res)
        while self._retries_left > 0:
            candidate = self.healer(action, error, obs)
            if candidate is None:
                return False
            self._retries_left -= 1
            # 修正动作强校验
            try:
                candidate = validate_action(candidate.to_dict())
            except Exception:
                return False
            # 修正动作过护栏（BLOCK/CONFIRM 即视为自愈失败）
            gr = self.guardrails.check(candidate)
            if gr.decision in (BLOCK, CONFIRM):
                return False
            # 用修正动作重跑当前步（复用 Engine 单节点工作流）
            wf = self._single_step_workflow(candidate)
            try:
                r2 = self.engine.dry_run(wf) if dry_run else self.engine.execute(wf)
            except Exception:
                return False
            if r2.success:
                history.append({
                    "step": step, "action": candidate.to_dict(),
                    "status": "HEALED",
                    "logs": [getattr(n, "status", None) for n in r2.node_logs],
                })
                return True
            # 修正后仍失败：用新错误/新动作再尝试自愈
            error = self._extract_error(r2)
            action = candidate
        return False

    @staticmethod
    def _history_to_workflow(history: list, name: str) -> "Workflow":
        """F040：把成功路径（history 中的 SUCCESS/HEALED 动作）固化为可复用 Workflow。

        生成的图结构为 start → n0 → n1 → ... → end，每个节点是一个原子动作，
        与引擎 `_execute_atomic` 期望的 `params["atomic_action"]` 完全一致，
        因此可直接被 Engine 复跑（"AI 替代人工录制器"）。
        """
        import re
        slug = re.sub(r"[^a-zA-Z0-9_\-]", "_", name) or "tpl"
        nodes: list = []
        start = Node(id="start", type=NodeType.start, next=None)
        nodes.append(start)
        prev = start
        idx = 0
        for h in history:
            if h.get("status") not in ("SUCCESS", "HEALED"):
                continue
            action = h.get("action") or {}
            atype = action.get("type")
            if not atype:
                continue
            nid = f"n{idx}"
            node = Node(
                id=nid, type=NodeType.atomic,
                params={"atomic_action": atype, **(action.get("params") or {})},
            )
            nodes.append(node)
            prev.next = nid
            prev = node
            idx += 1
        end = Node(id="end", type=NodeType.end)
        nodes.append(end)
        prev.next = "end"
        return Workflow(id=f"tpl_{slug}", name=name, nodes=nodes, variables={})

    @staticmethod
    def _single_step_workflow(action: Action) -> Workflow:
        """把单个原子动作包装成单节点工作流，复用 Engine 执行。"""
        return Workflow(
            id="agent_step", name="agent_step",
            nodes=[
                Node(id="start", type=NodeType.start, next="a1"),
                Node(id="a1", type=NodeType.atomic, next="end",
                      params={"atomic_action": action.type, **action.params}),
                Node(id="end", type=NodeType.end),
            ],
            variables={},
        )
