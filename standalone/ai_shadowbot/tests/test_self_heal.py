"""F039 测试：自愈执行（AgentLoop 失败自愈 + BlockingHistory 记录）。

验证：
- 自愈成功：healer 给出修正动作 → 该步 HEALED → 闭环继续达成
- 自愈不可用（healer=None）：执行失败直接终止
- healer 返回 None：终止并把失败模式写入 BlockingHistory
- 修正后仍失败：耗尽重试额度后终止并记录
- max_retries=0：不自愈，直接终止
- BlockingHistory 持久化（临时文件 round-trip）+ lookup 命中
- 既有 8 项 agent_loop 测试不受影响（healer 默认关闭）
"""
import tempfile

from ai_shadowbot.guardrails import Guardrails, EmergencyStop
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.agent_loop import AgentLoop, Observation
from ai_shadowbot.actions import Action
from ai_shadowbot.self_heal import BlockingHistory, BlockingRecord


# --- 复用的最小脚手架 ----------------------------------------------------
class _MockObserver:
    def __init__(self, tree=None):
        self.tree = tree if tree is not None else [{"role": "window", "name": "计算器"}]

    def get_tree(self):
        return self.tree

    def get_screenshot(self):
        return "shot_b64"


def _engine(strategy="skip"):
    g = Guardrails(strategy=strategy)
    e = Executor(guardrails=g, dry_run=True)
    return Engine(executor=e, guardrails=g, dry_run=True)


def _scripted_decider(actions, done_result="达成"):
    queue = list(actions)
    def decider(goal, obs, history):
        if queue:
            return {"action": queue.pop(0)}
        return {"done": True, "result": done_result}
    return decider


_BROKEN = {"type": "ui_click_element", "params": {"selector": {"window": "不存在", "name": "x"}}}
_FIXED = {"type": "ui_click_element", "params": {"selector": {"window": "计算器", "name": "1"}}}


def _healer_return(action_dict):
    """返回一个恒定返回 action_dict 的 healer。"""
    def healer(failed_action, error, obs):
        return Action(type=action_dict["type"], params=action_dict.get("params", {}))
    return healer


def _healer_none():
    return lambda failed_action, error, obs: None


# --- 1. 自愈成功：修正坏选择器 → 闭环达成 --------------------------------
def test_self_heal_success():
    eng = _engine()
    # decider：先给坏选择器（执行失败），下一步将被 healer 修正，随后 done
    actions = [_BROKEN]
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider(actions),
        healer=_healer_return(_FIXED), max_retries=2, max_steps=10,
    )
    res = loop.run("点按钮")
    assert res.success is True
    assert any(h["status"] == "HEALED" for h in res.history), res.history
    assert res.steps >= 2


# --- 2. healer=None：执行失败直接终止（不改变既有行为）-------------------
def test_self_heal_no_healer_terminal():
    eng = _engine()
    loop = AgentLoop(eng, _MockObserver(), _scripted_decider([_BROKEN]), max_steps=5)
    res = loop.run("点不到")
    assert res.success is False
    assert "执行失败" in res.reason
    assert not any(h.get("status") == "HEALED" for h in res.history)


# --- 3. healer 返回 None → 终止并写入 BlockingHistory -------------------
def test_self_heal_none_records_blocking():
    eng = _engine()
    bh = BlockingHistory()
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider([_BROKEN]),
        healer=_healer_none(), blocking_history=bh, max_retries=2, max_steps=5,
    )
    res = loop.run("点不到")
    assert res.success is False
    recs = bh.all_records()
    assert len(recs) == 1
    assert recs[0].action_type == "ui_click_element"
    assert recs[0].hits == 1


# --- 4. 修正后仍失败 → 耗尽重试后终止并记录 -----------------------------
def test_self_heal_fix_also_fails():
    eng = _engine()
    bh = BlockingHistory()
    # healer 总是返回另一个坏选择器 → 永远失败
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider([_BROKEN]),
        healer=_healer_return(_BROKEN), blocking_history=bh, max_retries=2, max_steps=5,
    )
    res = loop.run("点不到")
    assert res.success is False
    assert len(bh.all_records()) == 1
    assert bh.all_records()[0].hits >= 1


# --- 5. max_retries=0 → 不自愈，直接终止 --------------------------------
def test_self_heal_zero_retries():
    eng = _engine()
    bh = BlockingHistory()
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider([_BROKEN]),
        healer=_healer_return(_FIXED), blocking_history=bh, max_retries=0, max_steps=5,
    )
    res = loop.run("点不到")
    assert res.success is False
    assert not any(h.get("status") == "HEALED" for h in res.history)
    assert len(bh.all_records()) == 1


# --- 6. 修正动作被护栏拦截 → 自愈失败并终止 ------------------------------
def test_self_heal_fix_blocked():
    eng = _engine(strategy="skip")
    bh = BlockingHistory()
    # healer 返回危险动作 fs_delete → skip 策略下走 CONFIRM → 自愈失败
    danger = {"type": "fs_delete", "params": {"path": "C:/x.txt"}}
    loop = AgentLoop(
        eng, _MockObserver(), _scripted_decider([_BROKEN]),
        healer=_healer_return(danger), blocking_history=bh, max_retries=2, max_steps=5,
    )
    res = loop.run("删文件")
    assert res.success is False
    assert len(bh.all_records()) == 1


# --- 7. BlockingHistory 持久化 round-trip + lookup ----------------------
def test_blocking_history_persist_and_lookup():
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    path = tmp.name
    tmp.close()
    bh1 = BlockingHistory(path=path)
    rec = bh1.record_failure(
        Action(type="ui_click_element", params={"selector": {"window": "计算器", "name": "x"}}),
        '元素未找到: "计算器"',
    )
    assert rec.hits == 1
    # 再记一次同类 → 命中累加
    bh1.record_failure(
        Action(type="ui_click_element", params={"selector": {"window": "计算器", "name": "y"}}),
        '元素未找到: "计算器"',
    )
    assert rec.hits == 2

    # 重新加载
    bh2 = BlockingHistory(path=path)
    found = bh2.lookup("ui_click_element", '元素未找到: "计算器"')
    assert found is not None
    assert found.hits == 2
    assert found.action_type == "ui_click_element"


# --- 8. 错误签名归一化：不同数字/路径归为同一条 -------------------------
def test_blocking_history_normalize():
    bh = BlockingHistory()
    bh.record_failure(Action(type="x", params={}), "元素 123 未找到 at C:/a/b.txt")
    bh.record_failure(Action(type="x", params={}), "元素 999 未找到 at C:/c/d.txt")
    assert len(bh.all_records()) == 1  # 归一化后同一条
    assert bh.all_records()[0].hits == 2
