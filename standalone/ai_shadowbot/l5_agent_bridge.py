"""L5 接口扩展（F041）：把 F038 Agent Loop / F039 自愈 / F040 模板市场暴露给外部 AI。

对外暴露三个核心能力：
  - agent_run(goal, ...)     用自然语言目标驱动 Agent Loop（规划→逐步执行→自愈→固化模板）
  - observe_state(mode)      取当前屏幕观测（截图，供外部 AI 决策）
  - act(action_type, params) 执行单个原子动作（带护栏）

纯新增，复用既有 Engine / Planner / AgentLoop / BlockingHistory / TemplateMarket，
不改动任何引擎代码。decider 默认用 PlannerDecider（一次规划、逐步回放），也可由
调用方注入确定性 decider（测试 / 脚本化场景）。
"""
from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ai_shadowbot.actions import Action, validate_action
from ai_shadowbot.agent_loop import (
    AgentLoop,
    AgentLoopResult,
    DeciderFn,
    HealerFn,
    StepHookFn,
    ConfirmationFn,
)
from ai_shadowbot.config import Config
from ai_shadowbot.engine import Engine
from ai_shadowbot.executor import Executor
from ai_shadowbot.guardrails import BLOCK, CONFIRM, Guardrails, EmergencyStop
from ai_shadowbot.observer import Observer
from ai_shadowbot.planner import Planner
from ai_shadowbot.self_heal import BlockingHistory
from ai_shadowbot.template_market import TemplateMarket


# ---------------------------------------------------------------------------
# 默认持久化单例（网关跨请求共享；path=None 时纯内存，落盘需显式传 path）
# ---------------------------------------------------------------------------
_TEMPLATE_MARKET = TemplateMarket()
_BLOCKING_HISTORY = BlockingHistory()


def get_template_market() -> TemplateMarket:
    return _TEMPLATE_MARKET


def get_blocking_history() -> BlockingHistory:
    return _BLOCKING_HISTORY


# ---------------------------------------------------------------------------
# PlannerDecider：把 Planner 的一次性规划结果逐步回放为 loop 的逐动作决策
# ---------------------------------------------------------------------------
class PlannerDecider:
    """真实环境用：先用 Planner 把目标规划成原子动作列表，再在 loop 中逐个回放。

    与 Agent Loop 的 decider 契约一致（见 agent_loop.DeciderFn）：
      {"action": {"type": str, "params": dict}} | {"done": True, "result": Any}
    规划只做一次（首次调用），失败抛 RuntimeError 由 loop 捕获为「决策器异常」终止。
    """

    def __init__(self, planner: Planner, goal: str):
        self._planner = planner
        self._goal = goal
        self._actions: Optional[List[Action]] = None
        self._idx = 0

    def _ensure_plan(self, obs: Any) -> None:
        if self._actions is None:
            shot = getattr(obs, "screenshot", None)
            pr = self._planner.plan(self._goal, screenshot_b64=shot)
            if not pr.success:
                raise RuntimeError(pr.reason or "规划失败")
            self._actions = list(pr.actions)

    def __call__(
        self, goal: str, obs: Any, history: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        self._ensure_plan(obs)
        if self._idx >= len(self._actions):
            return {"done": True, "result": "规划动作已全部执行"}
        a = self._actions[self._idx]
        self._idx += 1
        return {"action": {"type": a.type, "params": dict(a.params)}}


# ---------------------------------------------------------------------------
# 引擎装配（与 l5_gateway.run_workflow 同构，独立可测）
# ---------------------------------------------------------------------------
def _make_engine(mode: str, guardrails: Optional[Guardrails] = None):
    config = Config.from_env()
    if guardrails is None:
        guardrails = Guardrails(config=config, strategy="single")
    emergency = EmergencyStop()
    observer = Observer(screen_mask_sensitive=config.screen_mask_sensitive)
    executor = Executor(
        dry_run=(mode != "real"),
        guardrails=guardrails,
        emergency_stop=emergency,
        observer=observer,
    )
    from ai_shadowbot.browser_worker import BrowserWorker
    browser_worker = BrowserWorker(auto_start=False)
    engine = Engine(
        executor=executor,
        guardrails=guardrails,
        emergency_stop=emergency,
        browser_worker=browser_worker,
    )
    return engine, observer, guardrails, emergency


# ---------------------------------------------------------------------------
# 核心能力 1：agent_run —— 用目标驱动 Agent Loop 闭环
# ---------------------------------------------------------------------------
def _run_loop(
    goal: str,
    mode: str,
    *,
    max_steps: int = 30,
    decider: Optional[DeciderFn] = None,
    healer: Optional[HealerFn] = None,
    blocking_history: Optional[Any] = None,
    template_market: Optional[Any] = None,
    template_name: Optional[str] = None,
    planner: Optional[Planner] = None,
    guardrails: Optional[Guardrails] = None,
    on_step: Optional[StepHookFn] = None,
    confirmation: Optional[ConfirmationFn] = None,
) -> AgentLoopResult:
    """装配引擎并跑一次 Agent Loop，返回 AgentLoopResult（内部复用，前台/后台共用）。"""
    engine, observer, gr, emergency = _make_engine(mode, guardrails=guardrails)
    if decider is None:
        planner = planner or Planner(Config.from_env())
        decider = PlannerDecider(planner, goal)
    loop = AgentLoop(
        engine=engine, observer=observer, decider=decider,
        guardrails=gr, emergency_stop=emergency,
        max_steps=max_steps,
        healer=healer, blocking_history=blocking_history,
        template_market=template_market, template_name=template_name,
        on_step=on_step, confirmation=confirmation,
    )
    return loop.run(goal, dry_run=(mode != "real"))


def agent_run(
    goal: str,
    mode: str = "dry_run",
    *,
    max_steps: int = 30,
    decider: Optional[DeciderFn] = None,
    healer: Optional[HealerFn] = None,
    blocking_history: Optional[Any] = None,
    template_market: Optional[Any] = None,
    template_name: Optional[str] = None,
    planner: Optional[Planner] = None,
    guardrails: Optional[Guardrails] = None,
    on_step: Optional[StepHookFn] = None,
    confirmation: Optional[ConfirmationFn] = None,
) -> Dict[str, Any]:
    """用自然语言目标跑一次 Agent Loop（前台同步，立即返回结果）。

    mode='dry_run'（默认，安全演练不真动电脑）或 'real'（真执行，受护栏约束）。
    返回 {success, goal, steps, reason, history[, template_name]}。
    template_market + template_name 同时给出时，成功路径会被固化进模板市场（F040）。
    on_step / confirmation 为 F042 钩子（实时直播 / 人工确认），默认不启用。
    """
    if not goal or not goal.strip():
        return {"success": False, "reason": "goal 不能为空", "steps": 0, "history": []}

    result = _run_loop(
        goal, mode,
        max_steps=max_steps, decider=decider, healer=healer,
        blocking_history=blocking_history, template_market=template_market,
        template_name=template_name, planner=planner, guardrails=guardrails,
        on_step=on_step, confirmation=confirmation,
    )

    out = {
        "success": result.success,
        "goal": result.goal,
        "steps": result.steps,
        "reason": result.reason,
        "history": result.history,
    }
    # 若成功且固化了模板，回带模板名便于外部 AI 复用
    if result.success and template_market is not None and template_name:
        out["template_name"] = template_name
    return out


# ---------------------------------------------------------------------------
# 核心能力 2：observe_state —— 取当前屏幕观测
# ---------------------------------------------------------------------------
def observe_state(mode: str = "dry_run") -> Dict[str, Any]:
    """取当前屏幕观测：截图 base64 + UIA 无障碍树（若有）。

    无显示/无依赖时字段为 None（不抛异常），外部 AI 可据此决策下一步动作。
    """
    config = Config.from_env()
    observer = Observer(screen_mask_sensitive=config.screen_mask_sensitive)
    screenshot_b64 = None
    try:
        screenshot_b64 = observer.screenshot()
    except Exception:
        screenshot_b64 = None
    uia_tree = None
    if hasattr(observer, "get_tree"):
        try:
            uia_tree = observer.get_tree()
        except Exception:
            uia_tree = None
    return {
        "screenshot_b64": screenshot_b64,
        "uia_tree": uia_tree,
        "mode": mode,
    }


# ---------------------------------------------------------------------------
# 核心能力 3：act —— 执行单个原子动作（带护栏）
# ---------------------------------------------------------------------------
def act(
    action_type: str,
    params: Optional[Dict[str, Any]] = None,
    mode: str = "dry_run",
) -> Dict[str, Any]:
    """执行单个原子动作，返回执行结果（带护栏校验）。

    非法动作 / 被 BLOCK·CONFIRM 拦截的动作返回 success=False 且 blocked=True，
    不真正执行。mode='dry_run'（默认演练）或 'real'。
    """
    if not action_type:
        return {"success": False, "reason": "action_type 不能为空"}
    engine, observer, guardrails, emergency = _make_engine(mode)
    action_raw = {"type": action_type, "params": params or {}}
    try:
        action = validate_action(action_raw)
    except Exception as e:
        return {"success": False, "reason": f"动作非法：{e}"}

    gr = guardrails.check(action)
    if gr.decision in (BLOCK, CONFIRM):
        return {
            "success": False,
            "reason": f"护栏拦截：{gr.reason}",
            "blocked": True,
        }

    wf = AgentLoop._single_step_workflow(action)
    res = engine.dry_run(wf) if mode != "real" else engine.execute(wf)
    return {
        "success": res.success,
        "node_logs": [
            {"node_id": n.node_id, "node_type": n.node_type,
             "status": n.status, "error": n.error}
            for n in res.node_logs
        ],
    }


# ---------------------------------------------------------------------------
# F042 人机协作（后端半）：确认中枢 + 后台受控运行
# ---------------------------------------------------------------------------
class ConfirmationHub:
    """人工确认中枢：把护栏判 CONFIRM 的高危动作转成可外部决议的待确认项。

    闭环内（后台线程）调用 request() 登记待确认并阻塞等待；外部 AI / 前端通过
    resolve(cid, approve) 异步决议。纯内存、线程安全，不依赖前端即可验证。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: Dict[str, Dict[str, Any]] = {}
        self._counter = 0

    def request(self, action: Any, obs: Any) -> str:
        """登记一条待确认，返回确认 id（闭环内调用，随后阻塞在 wait）。"""
        with self._lock:
            self._counter += 1
            cid = f"cfm_{self._counter}"
            self._items[cid] = {
                "event": threading.Event(),
                "action": action.to_dict() if hasattr(action, "to_dict") else action,
                "resolved": False,
                "approve": False,
            }
        return cid

    def resolve(self, cid: str, approve: bool) -> bool:
        """外部决议：approve=True 批准 / False 拒绝。返回是否成功决议。"""
        with self._lock:
            item = self._items.get(cid)
            if item is None or item["resolved"]:
                return False
            item["resolved"] = True
            item["approve"] = approve
            item["event"].set()
        return True

    def wait(self, cid: str, timeout: float = 300.0) -> bool:
        """闭环内阻塞等待决议，返回是否批准。"""
        item = self._items.get(cid)
        if item is None:
            return False
        item["event"].wait(timeout)
        return item["approve"]

    def pending(self) -> List[Dict[str, Any]]:
        """列出未决议的确认项（供外部轮询）。"""
        with self._lock:
            return [
                {"id": cid, "action": it["action"], "resolved": it["resolved"]}
                for cid, it in self._items.items() if not it["resolved"]
            ]

    def callback(self) -> ConfirmationFn:
        """生成一个绑定本 hub 的 confirmation 回调，直接喂给 AgentLoop。"""
        def _cb(action: Any, obs: Any) -> bool:
            cid = self.request(action, obs)
            return self.wait(cid)
        return _cb


@dataclass
class SupervisedRunStatus:
    run_id: str
    goal: str
    status: str = "running"          # running|completed|failed|aborted
    steps: int = 0
    reason: str = ""
    confirmation_id: Optional[str] = None
    history: List[Dict[str, Any]] = field(default_factory=list)


class SupervisedAgentRun:
    """后台受控运行：在独立线程跑 Agent Loop，支持实时观测 + 人工确认（F042 后端半）。

    与 agent_run 共享 _run_loop（引擎装配/执行语义完全一致），仅改为后台执行并
    通过 on_step 回流状态、通过 confirmation 钩子接入 ConfirmationHub。
    """

    def __init__(
        self, run_id: str, goal: str, mode: str,
        hub: ConfirmationHub,
        *,
        max_steps: int = 30,
        decider: Optional[DeciderFn] = None,
        healer: Optional[HealerFn] = None,
        blocking_history: Optional[Any] = None,
        template_market: Optional[Any] = None,
        template_name: Optional[str] = None,
        planner: Optional[Planner] = None,
        guardrails: Optional[Guardrails] = None,
    ):
        self.run_id = run_id
        self.goal = goal
        self.mode = mode
        self.hub = hub
        self._opts = dict(
            max_steps=max_steps, decider=decider, healer=healer,
            blocking_history=blocking_history, template_market=template_market,
            template_name=template_name, planner=planner, guardrails=guardrails,
        )
        self.status = SupervisedRunStatus(run_id, goal)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._confirmation_id: Optional[str] = None

    def start(self) -> None:
        self._thread.start()

    def _on_step(self, obs: Any, record: Dict[str, Any]) -> None:
        self.status.steps = record.get("step", self.status.steps)
        if record.get("phase") == "observe":
            return
        self.status.history.append(record)
        # 若记录显示正在等待人工确认（由 confirmation 钩子登记的 cid），回填
        if self._confirmation_id and self.status.confirmation_id is None:
            self.status.confirmation_id = self._confirmation_id

    def _run(self) -> None:
        # confirmation 钩子：在闭环内登记待确认并阻塞等待外部决议，回填 cid
        def confirmation(action: Any, obs: Any) -> bool:
            cid = self.hub.request(action, obs)
            self._confirmation_id = cid
            return self.hub.wait(cid)

        result = _run_loop(
            self.goal, self.mode,
            on_step=self._on_step,
            confirmation=confirmation,
            **self._opts,
        )
        self.status.confirmation_id = self._confirmation_id
        if result.success:
            self.status.status = "completed"
        elif "拒绝" in (result.reason or "") or "人工拒绝" in (result.reason or ""):
            self.status.status = "aborted"
        else:
            self.status.status = "failed"
        self.status.reason = result.reason
        self.status.steps = result.steps
        self.status.history = result.history

    def join(self, timeout: Optional[float] = None) -> None:
        self._thread.join(timeout)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.status.run_id,
            "goal": self.status.goal,
            "status": self.status.status,
            "steps": self.status.steps,
            "reason": self.status.reason,
            "confirmation_id": self.status.confirmation_id,
            "history": self.status.history,
        }


def supervised_agent_run(
    goal: str,
    mode: str = "dry_run",
    hub: Optional[ConfirmationHub] = None,
    **kwargs,
) -> SupervisedAgentRun:
    """创建并启动一个后台受控运行，返回 SupervisedAgentRun（网关据此登记 + 轮询）。"""
    hub = hub or ConfirmationHub()
    rid = uuid.uuid4().hex[:12]
    run = SupervisedAgentRun(rid, goal, mode, hub, **kwargs)
    run.start()
    return run
