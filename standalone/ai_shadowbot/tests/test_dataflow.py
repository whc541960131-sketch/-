"""F031 数据流升级 —— 单元测试。

可独立运行：python tests/test_dataflow.py
也可被 pytest 收集：pytest tests/test_dataflow.py

覆盖：
  1. 变量系统新增 datatable 类型（声明/默认/类型检查/模板渲染）
  2. 节点输出注册表：上游节点 data 写入 self._node_outputs
  3. 下游原子节点通过 {{nodes.<id>.output}} 引用上游输出
  4. 条件节点表达式支持 {{nodes.<id>.output}} 引用
"""
from __future__ import annotations

import json

from ai_shadowbot.workflow import (
    Node,
    NodeType,
    Variable,
    VariableType,
    Workflow,
)
from ai_shadowbot.engine import Engine
from ai_shadowbot.executor import ExecResult, Executor, Action
from ai_shadowbot.guardrails import ALLOW, Guardrails
from ai_shadowbot.variables import VariableScope, resolve_params, resolve_template


# ---------------------------------------------------------------------------
# 测试夹具：可注入结构化输出的 FakeExecutor
# ---------------------------------------------------------------------------

class FakeExecutor(Executor):
    """测试用执行器：按 data_fn 返回结构化输出，绕过真实系统调用。"""

    def __init__(self, guardrails: Guardrails, data_fn):
        super().__init__(guardrails=guardrails, dry_run=True)
        self._data_fn = data_fn
        self.captured: list = []

    def execute(self, action: Action, dry_run=None) -> ExecResult:
        data = self._data_fn(action)
        self.captured.append((action.type, dict(action.params)))
        return ExecResult(action=action, performed=True, data=data, summary="ok")


def _make_engine(data_fn) -> tuple:
    guardrails = Guardrails(strategy="single")  # 无 config → 无 LLM 分类器
    executor = FakeExecutor(guardrails, data_fn)
    engine = Engine(executor=executor, guardrails=guardrails, emergency_stop=None)
    return engine, executor


# ---------------------------------------------------------------------------
# 1. datatable 变量类型
# ---------------------------------------------------------------------------

def test_datatable_variable():
    v = Variable.from_dict({"type": "datatable", "default": []})
    assert v.type == VariableType.datatable_type

    scope = VariableScope(declarations={"tbl": v})
    assert scope.get("tbl") == []  # 默认空行列表

    # 类型检查：行列表（list of dict）应被接受
    scope.set("tbl", [{"name": "a", "age": 1}, {"name": "b", "age": 2}])
    assert scope.get("tbl") == [{"name": "a", "age": 1}, {"name": "b", "age": 2}]

    # 模板渲染：非标量按 JSON 输出
    rendered = resolve_template("{{variables.tbl}}", scope)
    assert rendered == json.dumps(
        [{"name": "a", "age": 1}, {"name": "b", "age": 2}], ensure_ascii=False
    )

    # 序列化往返
    d = v.to_dict()
    assert d["type"] == "datatable"
    v2 = Variable.from_dict(d)
    assert v2.type == VariableType.datatable_type


# ---------------------------------------------------------------------------
# 2. 下游原子节点引用上游 {{nodes.<id>.output}}
# ---------------------------------------------------------------------------

def _build_chain_workflow() -> Workflow:
    return Workflow(
        id="wf_test",
        name="数据流链",
        nodes=[
            Node(id="n1", type=NodeType.start, label="开始", next="n2"),
            Node(
                id="n2", type=NodeType.atomic, label="打开应用",
                params={"atomic_action": "open_app", "name": "notepad"}, next="n3",
            ),
            Node(
                id="n3", type=NodeType.atomic, label="输入文本",
                params={
                    "atomic_action": "type_text",
                    # F031: 引用上游 n2 的输出
                    "text": "{{nodes.n2.output}}",
                }, next="n4",
            ),
            Node(id="n4", type=NodeType.end, label="结束"),
        ],
    )


def test_node_output_dataflow():
    def data_fn(action: Action):
        # 模拟 open_app 返回结构化数据
        return {"node": action.type, "echo": action.params.get("name")}

    engine, executor = _make_engine(data_fn)
    wf = _build_chain_workflow()
    result = engine.dry_run(wf)

    # 运行成功
    assert result.success, f"执行失败: {[(l.node_id, l.status, l.error) for l in result.node_logs]}"

    # n2 的输出被注册为结构化数据
    assert engine._node_outputs["n2"] == {"node": "open_app", "echo": "notepad"}

    # n3 解析时引用了 n2 的输出（JSON 字符串）
    n3_params = dict(executor.captured[1][1])  # 第二个被捕获的是 n3
    assert n3_params["text"] == json.dumps(
        {"node": "open_app", "echo": "notepad"}, ensure_ascii=False
    ), f"n3 解析错误: {n3_params['text']}"


# ---------------------------------------------------------------------------
# 3. 条件节点表达式支持 {{nodes.<id>.output}}
# ---------------------------------------------------------------------------

def _build_condition_workflow() -> Workflow:
    return Workflow(
        id="wf_cond",
        name="条件数据流",
        nodes=[
            Node(id="n1", type=NodeType.start, label="开始", next="n2"),
            Node(
                id="n2", type=NodeType.atomic, label="取数",
                params={"atomic_action": "open_app", "name": "x"}, next="n3",
            ),
            Node(
                id="n3", type=NodeType.condition, label="判断",
                params={"expression": "{{nodes.n2.output}} > 5"},
                branches=[
                    {"next": "n4", "condition": "true"},
                    {"next": "n5", "condition": "false"},
                ],
            ),
            Node(id="n4", type=NodeType.atomic, label="真分支",
                  params={"atomic_action": "open_app", "name": "true_branch"}, next="n6"),
            Node(id="n5", type=NodeType.atomic, label="假分支",
                  params={"atomic_action": "open_app", "name": "false_branch"}, next="n6"),
            Node(id="n6", type=NodeType.end, label="结束"),
        ],
    )


def test_condition_node_output():
    def data_fn(action: Action):
        # open_app 返回标量 10，便于条件比较
        # 注意：engine 构建 Action 时已将 atomic_action 提升为 action.type，
        # 故此处按 action.type 判断
        return 10 if action.type == "open_app" else {}

    engine, _ = _make_engine(data_fn)
    wf = _build_condition_workflow()
    result = engine.dry_run(wf)

    assert result.success, f"执行失败: {[(l.node_id, l.status, l.error) for l in result.node_logs]}"
    executed_ids = {log.node_id for log in result.node_logs}
    # 10 > 5 为真，应走 n4 而非 n5
    assert "n4" in executed_ids, "真分支未被命中"
    assert "n5" not in executed_ids, "假分支不应被命中"


if __name__ == "__main__":
    test_datatable_variable()
    print("✓ test_datatable_variable")
    test_node_output_dataflow()
    print("✓ test_node_output_dataflow")
    test_condition_node_output()
    print("✓ test_condition_node_output")
    print("\n全部 F031 数据流测试通过 ✅")
