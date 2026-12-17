"""F033 测试：子流程节点（subflow）。

验证：
- 父工作流通过 subflow 节点调用已注册子工作流，子流程被执行
- inputs 映射：父变量/模板 → 子变量（通过 outputs 回传验证注入生效）
- outputs 映射：子变量 → 父 _node_outputs，下游 {{nodes.<id>.output}} 可引用
- 未知 workflow_id → 清晰 FAILED
- 嵌套深度超过硬上限 → 清晰 FAILED（防无限递归）
"""
from ai_shadowbot.guardrails import Guardrails
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.workflow import Workflow, Node, NodeType, Variable
from ai_shadowbot.actions import ALLOWED_ACTION_TYPES


def _make_engine(registry=None):
    g = Guardrails(strategy="skip")
    e = Executor(guardrails=g, dry_run=True)
    return Engine(executor=e, guardrails=g, dry_run=True, workflow_registry=registry)


def _child_wf(greeting_default="hi"):
    """子流程：声明 greeting 变量（由父 inputs 注入），节点仅透传 start→end。"""
    return Workflow(
        id="child", name="child",
        nodes=[
            Node(id="cstart", type=NodeType.start, next="cend"),
            Node(id="cend", type=NodeType.end),
        ],
        variables={"greeting": Variable(default=greeting_default)},
    )


def _parent_wf(child_id, inputs=None, outputs=None):
    params = {"atomic_action": "subflow", "workflow_id": child_id}
    if inputs is not None:
        params["inputs"] = inputs
    if outputs is not None:
        params["outputs"] = outputs
    return Workflow(
        id="parent", name="parent",
        nodes=[
            Node(id="pstart", type=NodeType.start, next="sf"),
            Node(id="sf", type=NodeType.atomic, next="pend", params=params),
            Node(id="pend", type=NodeType.end),
        ],
        variables={},
    )


def _sf_output(res, nid="sf"):
    return [n for n in res.node_logs if n.node_id == nid][0].action_result.data


# --- 1. 类型入白名单 ----------------------------------------------------
def test_subflow_in_allowlist():
    assert "subflow" in ALLOWED_ACTION_TYPES


# --- 2. 子流程被执行（基本调用）----------------------------------------
def test_subflow_executes_child():
    child = _child_wf()
    eng = _make_engine(registry={"child": child})
    res = eng.dry_run(_parent_wf("child"))
    node = [n for n in res.node_logs if n.node_id == "sf"][0]
    assert node.status == "SUCCESS"
    # 未指定 outputs → 导出空字典
    assert node.action_result.data == {}


# --- 3. inputs 映射：父传入覆盖子默认（经 outputs 回传验证）-----------
def test_subflow_input_mapping():
    child = _child_wf()
    eng = _make_engine(registry={"child": child})
    # 父通过 inputs 把 greeting 设为 "hello from parent"，并导出回父
    res = eng.dry_run(_parent_wf(
        "child", inputs={"greeting": "hello from parent"}, outputs={"echo": "greeting"}))
    node = [n for n in res.node_logs if n.node_id == "sf"][0]
    assert node.status == "SUCCESS"
    assert node.action_result.data == {"echo": "hello from parent"}


# --- 4. inputs 支持模板引用父变量 -------------------------------------
def test_subflow_input_template():
    child = _child_wf()
    parent = _parent_wf("child", inputs={"greeting": "{{variables.name}}"},
                        outputs={"echo": "greeting"})
    parent.variables = {"name": Variable(default="Bob")}
    eng = _make_engine(registry={"child": child})
    res = eng.dry_run(parent)
    node = [n for n in res.node_logs if n.node_id == "sf"][0]
    assert node.status == "SUCCESS"
    assert node.action_result.data == {"echo": "Bob"}


# --- 5. 子流程完整执行，outputs 映射到父 _node_outputs ----------------
def test_subflow_output_registered():
    child = _child_wf(greeting_default="world")
    eng = _make_engine(registry={"child": child})
    res = eng.dry_run(_parent_wf("child", outputs={"g": "greeting"}))
    # 父 _node_outputs[sf] 应含映射后的导出（下游 {{nodes.sf.output}} 可引用）
    assert eng._node_outputs.get("sf") == {"g": "world"}


# --- 6. 未知 workflow_id → 清晰 FAILED ---------------------------------
def test_subflow_unknown_id():
    eng = _make_engine(registry={})
    res = eng.dry_run(_parent_wf("nope"))
    node = [n for n in res.node_logs if n.node_id == "sf"][0]
    assert node.status == "FAILED"
    assert "nope" in node.error


# --- 7. 嵌套深度超限 → 清晰 FAILED（防无限递归）------------------------
def test_subflow_depth_limit():
    # 子流程自己调用自己 → 无限递归，应在深度上限处终止
    child = Workflow(
        id="rec", name="rec",
        nodes=[
            Node(id="rs", type=NodeType.start, next="rn"),
            Node(id="rn", type=NodeType.atomic, next="re",
                  params={"atomic_action": "subflow", "workflow_id": "rec"}),
            Node(id="re", type=NodeType.end),
        ],
        variables={},
    )
    eng = _make_engine(registry={"rec": child})
    res = eng.dry_run(_parent_wf("rec"))
    node = [n for n in res.node_logs if n.node_id == "sf"][0]
    # 深度保护保证递归在硬上限处终止（不无限递归/栈溢出），父节点报 FAILED
    assert node.status == "FAILED"
    assert "深度" in node.error or "上限" in node.error or "执行失败" in node.error


# --- 8. 缺 workflow_id 被 guardrails 更早 BLOCK -------------------------
def test_subflow_missing_id():
    eng = _make_engine(registry={})
    res = eng.dry_run(_parent_wf(""))  # workflow_id 空串 → 未注册分支
    node = [n for n in res.node_logs if n.node_id == "sf"][0]
    assert node.status == "FAILED"
    assert "未注册" in node.error


# --- 9. register_workflow 方法可用 -------------------------------------
def test_register_workflow_method():
    child = _child_wf()
    eng = _make_engine()
    eng.register_workflow(child)
    assert "child" in eng._workflow_registry
