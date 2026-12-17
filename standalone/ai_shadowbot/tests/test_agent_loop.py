"""F038 测试：Agent Loop 引擎（目标驱动自主操控闭环）。

验证：
- 正常闭环：decider 给出若干动作后 done → success，history 完整
- 超步数：decider 永不给 done → 在 max_steps 终止，success=False
- 护栏拦截：危险动作被 BLOCK → 终止
- 动作非法：validate_action 失败 → 终止
- 紧急停止：is_stopped() → 立即终止
- 执行失败：动作在引擎执行失败 → 终止
- 观测含 UIA 树；decider 收到 Observation + history
"""
from ai_shadowbot.guardrails import Guardrails, EmergencyStop
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.agent_loop import AgentLoop, Observation


class _MockObserver:
    def __init__(self, tree=None):
        self.tree = tree if tree is not None else [{"role": "window", "name": "计算器"}]
        self.shots = 0

    def get_tree(self):
        return self.tree

    def get_screenshot(self):
        self.shots += 1
        return f"shot_{self.shots}_b64"


def _engine(strategy="skip"):
    g = Guardrails(strategy=strategy)
    e = Executor(guardrails=g, dry_run=True)
    return Engine(executor=e, guardrails=g, dry_run=True)


def _scripted_decider(actions, done_result="达成"):
    """返回一个 decider：依次给出 actions，最后 done。"""
    queue = list(actions)
    def decider(goal, obs, history):
        if queue:
            return {"action": queue.pop(0)}
        return {"done": True, "result": done_result}
    return decider


# --- 1. 正常闭环 -------------------------------------------------------
def test_agent_loop_happy_path():
    eng = _engine()
    obs = _MockObserver()
    actions = [
        {"type": "ui_click_element", "params": {"selector": {"window": "计算器", "name": "1"}}},
        {"type": "clipboard_read", "params": {}},
    ]
    loop = AgentLoop(eng, obs, _scripted_decider(actions), max_steps=10)
    res = loop.run("测试目标")
    assert res.success is True
    assert res.steps == 3  # 2 动作 + 1 done
    assert len(res.history) == 2
    assert all(h["status"] == "SUCCESS" for h in res.history)


# --- 2. 超步数终止 -----------------------------------------------------
def test_agent_loop_max_steps():
    eng = _engine()
    obs = _MockObserver()
    # decider 永远不给 done
    def forever(goal, obs, history):
        return {"action": {"type": "clipboard_read", "params": {}}}
    loop = AgentLoop(eng, obs, forever, max_steps=5)
    res = loop.run("永不达成")
    assert res.success is False
    assert res.steps == 5
    assert "最大步数" in res.reason


# --- 3. 护栏拦截/确认危险动作 ----------------------------------------
def test_agent_loop_guardrail_block():
    eng = _engine(strategy="skip")
    obs = _MockObserver()
    # fs_delete 在 skip 策略下走 CONFIRM（危险动作），自主模式应终止于"需人工确认"
    actions = [{"type": "fs_delete", "params": {"path": "C:/x.txt"}}]
    loop = AgentLoop(eng, obs, _scripted_decider(actions), max_steps=5)
    res = loop.run("删文件")
    assert res.success is False
    assert "人工确认" in res.reason or "护栏" in res.reason


# --- 4. 动作非法终止 ---------------------------------------------------
def test_agent_loop_invalid_action():
    eng = _engine()
    obs = _MockObserver()
    def bad_decider(goal, obs, history):
        return {"action": {"type": "not_a_real_action", "params": {}}}
    loop = AgentLoop(eng, obs, bad_decider, max_steps=5)
    res = loop.run("非法")
    assert res.success is False
    assert "动作非法" in res.reason


# --- 5. 紧急停止 -------------------------------------------------------
def test_agent_loop_emergency_stop():
    eng = _engine()
    obs = _MockObserver()
    estop = EmergencyStop()
    estop.trigger()
    loop = AgentLoop(eng, obs, _scripted_decider([{"type": "clipboard_read", "params": {}}]),
                     emergency_stop=estop, max_steps=5)
    res = loop.run("紧急")
    assert res.success is False
    assert "紧急停止" in res.reason
    assert res.steps == 0


# --- 6. 执行失败终止 ---------------------------------------------------
def test_agent_loop_exec_failure():
    eng = _engine()
    obs = _MockObserver()
    # 找不到的元素选择器 → 引擎 dry_run 失败 → 终止
    actions = [{"type": "ui_click_element", "params": {"selector": {"window": "不存在", "name": "x"}}}]
    loop = AgentLoop(eng, obs, _scripted_decider(actions), max_steps=5)
    res = loop.run("点不到")
    assert res.success is False
    assert "执行失败" in res.reason


# --- 7. 观测含 UIA 树，decider 收到 Observation ----------------------
def test_agent_loop_observation_passed():
    eng = _engine()
    obs = _MockObserver(tree=[{"role": "button", "name": "确定"}])
    first_obs = {}
    def cap_decider(goal, observation, history):
        if "obs" not in first_obs:  # 仅捕获第一步的观测
            first_obs["obs"] = observation
        if history:
            return {"done": True, "result": "ok"}
        return {"action": {"type": "clipboard_read", "params": {}}}
    loop = AgentLoop(eng, obs, cap_decider, max_steps=5)
    loop.run("目标")
    o = first_obs["obs"]
    assert isinstance(o, Observation)
    assert o.uia_tree == [{"role": "button", "name": "确定"}]
    assert o.screenshot.startswith("shot_")
    assert o.history == []  # 第一步历史为空


# --- 8. 单步工作流复用引擎（sanity）---------------------------------
def test_agent_loop_uses_engine():
    eng = _engine()
    obs = _MockObserver()
    seen = []
    def track_decider(goal, observation, history):
        seen.append(observation.step)
        if len(seen) >= 3:
            return {"done": True, "result": "done"}
        return {"action": {"type": "clipboard_read", "params": {}}}
    loop = AgentLoop(eng, obs, track_decider, max_steps=10)
    res = loop.run("x")
    assert res.success is True
    assert seen == [1, 2, 3]
