"""执行引擎（F006 §3）—— 解释执行 DAG 节点图。

设计要点（§3.1-3.6）：
  - 核心 API：execute(workflow) / dry_run(workflow) → ExecutionResult
  - 状态机：PENDING → RUNNING → (SUCCESS|FAILED|SKIPPED|ABORTED|DEGRADED)
  - 迭代式栈遍历 DAG（防递归爆栈），不递归
  - 每个 atomic 节点执行前过 guardrails.check()（§6 硬要求）
  - Lazy import pyautogui（仅 executor._dispatch_real 内）
  - Guardrails 实例不可为 None（§6.2 铁律 5）
"""
from __future__ import annotations

import copy
import dataclasses
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ai_shadowbot.workflow import (
    ErrorStrategy,
    ErrorStrategyType,
    Node,
    NodeType,
    Variable,
    Workflow,
    WorkflowSchema,
    WorkflowValidationError,
)
from ai_shadowbot.actions import Action
from ai_shadowbot.gui_worker import GUI_ACTIONS
from ai_shadowbot.office_worker import OFFICE_ACTIONS
from ai_shadowbot.ocr_worker import OCR_ACTIONS, OCRWorker  # F037
from ai_shadowbot.database_worker import DB_ACTIONS  # F038
from ai_shadowbot.ftp_worker import FTP_ACTIONS  # F039
from ai_shadowbot.ssh_worker import SSH_ACTIONS  # F039
from ai_shadowbot.adb_worker import ADB_ACTIONS  # F040
from ai_shadowbot.rdp_worker import RDP_ACTIONS  # F041
from ai_shadowbot.locate_worker import LOCATE_ACTIONS  # GW1.3 AI 定位
from ai_shadowbot.data_worker import DATA_ACTIONS  # GW5 数据与时间工具
from ai_shadowbot.scrape_worker import SCRAPE_ACTIONS  # GW6.1 数据抓取
from ai_shadowbot.ai_worker import AI_ACTIONS  # GW6.2 AI 大模型节点
from ai_shadowbot.executor import ExecResult, Executor
from ai_shadowbot.guardrails import ALLOW, BLOCK, CONFIRM, Guardrails, EmergencyStop
from ai_shadowbot.variables import VariableScope, resolve_params, resolve_template
from ai_shadowbot.errors import ErrorHandler, ErrorAction, HandleResult
from ai_shadowbot.self_heal import BlockingHistory  # GW1.2 自愈


# ---------------------------------------------------------------------------
# 节点执行结果
# ---------------------------------------------------------------------------

@dataclass
class NodeExecResult:
    node_id: str
    node_type: str
    status: str  # PENDING|RUNNING|SUCCESS|FAILED|SKIPPED|ABORTED|DEGRADED
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    action_result: Optional[ExecResult] = None
    output: Any = None  # F031: 节点产出数据，供下游 {{nodes.<id>.output}} 引用
    variables_snapshot: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------------------
# 执行结果
# ---------------------------------------------------------------------------

@dataclass
class ExecutionResult:
    success: bool
    node_logs: List[NodeExecResult]
    final_state: str  # SUCCESS|FAILED|ABORTED|DEGRADED
    final_variables: Dict[str, Any]
    started_at: float
    finished_at: float
    total_duration: float


# ---------------------------------------------------------------------------
# 条件表达式解析
# ---------------------------------------------------------------------------

# 比较运算符
_COMP_OPS = [
    ("==", lambda a, b: a == b),
    ("!=", lambda a, b: a != b),
    (">=", lambda a, b: a >= b),
    ("<=", lambda a, b: a <= b),
    (">", lambda a, b: a > b),
    ("<", lambda a, b: a < b),
]


def _eval_expression(expression: str, scope: VariableScope, node_outputs: Optional[Dict[str, Any]] = None) -> bool:
    """评估条件表达式，支持 == > < >= <= != 比较和 and/or/not 逻辑。

    例如：
        '{{variables.count}} > 5'
        '{{variables.status}} == "success"'
        '{{nodes.n1.output}} == "ok"'   # F031: 节点输出引用
    """
    # 替换变量引用（含节点输出引用）
    resolved = resolve_template(expression, scope, node_outputs)

    # 处理 not X / X and Y / X or Y
    # 简化处理：按 and/or/not 分割
    expr = resolved.strip()

    # 检查 not 前缀
    if expr.startswith("not "):
        inner = _eval_simple(expr[4:].strip())
        return not inner

    # 检查 and/or
    if " and " in expr:
        parts = expr.split(" and ")
        return all(_eval_simple(p.strip()) for p in parts)
    if " or " in expr:
        parts = expr.split(" or ")
        return any(_eval_simple(p.strip()) for p in parts)

    return _eval_simple(expr)


def _eval_simple(expr: str) -> bool:
    """评估单一条件（无逻辑运算符）。"""
    expr = expr.strip()

    # 布尔字面量
    if expr == "true" or expr == "True":
        return True
    if expr == "false" or expr == "False":
        return False

    # 未定义变量标记
    if expr.startswith("{{undefined:"):
        return False

    # 比较运算
    for op_str, op_fn in _COMP_OPS:
        if op_str in expr:
            parts = expr.split(op_str, 1)
            if len(parts) == 2:
                left = _parse_value(parts[0].strip())
                right = _parse_value(parts[1].strip())
                try:
                    return op_fn(left, right)
                except (TypeError, ValueError):
                    return False

    # 单独的值（truthy 检查）
    val = _parse_value(expr)
    return bool(val)


def _parse_value(s: str) -> Any:
    """解析字面量值：数字、布尔、字符串、None。"""
    s = s.strip()
    if not s:
        return None
    # 布尔
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    if s.lower() == "none" or s.lower() == "null":
        return None
    # 数字
    try:
        if "." in s:
            return float(s)
        return int(s)
    except ValueError:
        pass
    # 字符串（去引号）
    if (s.startswith('"') and s.endswith('"')) or \
       (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    return s


# ---------------------------------------------------------------------------
# 执行引擎
# ---------------------------------------------------------------------------

class Engine:
    """工作流执行引擎 —— 解释执行 DAG 节点图。

    Executor 和 Guardrails 不可为 None（§6.2 铁律 5）。
    """

    def __init__(
        self,
        executor: Executor,
        guardrails: Guardrails,
        dry_run: bool = True,
        emergency_stop: Optional[EmergencyStop] = None,
        browser_worker: Optional[Any] = None,
        workflow_registry: Optional[Dict[str, "Workflow"]] = None,
        debugger: Optional[Any] = None,  # F034: 调试器钩子（默认 None，零侵入）
        stability: Optional[Any] = None,  # F046: 稳定性钩子（看门狗/恢复/内存，默认 None）
        ocr_worker: Optional[Any] = None,  # F037: 本地 OCR worker（默认 None）
        self_heal: Optional[Any] = None,  # GW1.2: 自愈历史（BlockingHistory，默认惰性建内存实例）
    ):
        if guardrails is None:
            raise ValueError("引擎必须接收 Guardrails 实例（不可为 None，§6.2 铁律 5）")
        self.executor = executor
        self.guardrails = guardrails
        self._dry_run = dry_run
        self.emergency_stop = emergency_stop
        self._browser_worker = browser_worker
        self._error_handler = ErrorHandler()
        self._node_map: Dict[str, Node] = {}
        self._node_outputs: Dict[str, Any] = {}  # F031: 节点输出注册表
        self._workflow: Optional[Workflow] = None
        # F033: 子流程注册表（id -> Workflow），由 register_workflow 注入
        self._workflow_registry: Dict[str, Workflow] = dict(workflow_registry or {})
        self._subflow_depth: int = 0  # F033: 嵌套深度计数，防无限递归
        # F034: 调试器（鸭子类型：需实现 before_node/after_node）
        self._debugger = debugger
        # F046: 稳定性钩子（鸭子类型：before_node/after_node，含 node_outputs）
        self._stability = stability
        # F037: OCR worker（默认 lazy init；可注入 mock）
        self._ocr_worker = ocr_worker
        # GW1.2: 自愈历史（注入实例；缺省时内存实例，不落盘、不共享）
        self._self_heal: BlockingHistory = self_heal or BlockingHistory()

    def execute(self, workflow: Workflow) -> ExecutionResult:
        """执行完整工作流（真实模式）。"""
        return self._run(workflow, dry_run=False)

    # ------------------------------------------------------------------
    # F033: 子流程注册表
    # ------------------------------------------------------------------
    def register_workflow(self, wf: Workflow) -> None:
        """把一个工作流注册进子流程目录（供 subflow 节点引用）。"""
        self._workflow_registry[wf.id] = wf

    MAX_SUBFLOW_DEPTH = 10  # F033: 子流程嵌套深度硬上限，防无限递归

    def dry_run(self, workflow: Workflow) -> ExecutionResult:
        """dry_run 模式执行工作流（安全演练）。"""
        return self._run(workflow, dry_run=True)

    # ------------------------------------------------------------------
    # 内部执行框架
    # ------------------------------------------------------------------

    def _run(self, workflow: Workflow, dry_run: bool) -> ExecutionResult:
        """统一的执行入口（dry_run / execute 共享同一套状态机代码）。"""
        started_at = time.time()
        self._workflow = workflow
        self._node_map = {n.id: n for n in workflow.nodes}
        self._node_outputs = {}  # F031: 每次运行重置节点输出注册表
        self._error_handler.reset_all()

        # 1. DAG 校验
        try:
            WorkflowSchema.validate(workflow)
        except WorkflowValidationError as e:
            return ExecutionResult(
                success=False,
                node_logs=[],
                final_state="FAILED",
                final_variables={},
                started_at=started_at,
                finished_at=time.time(),
                total_duration=0.0,
            )

        # 2. 初始化变量系统
        declarations = workflow.variables or {}
        scope = VariableScope(
            declarations=declarations,
            workflow_id=workflow.id,
        )

        # 3. 查找 start 节点
        start_nodes = [n for n in workflow.nodes if n.type == NodeType.start]
        if not start_nodes:
            return ExecutionResult(
                success=False, node_logs=[], final_state="FAILED",
                final_variables={}, started_at=started_at,
                finished_at=time.time(), total_duration=0.0,
            )
        start_node = start_nodes[0]

        # 4. 遍历 DAG
        logs = self._traverse(start_node.id, dry_run, scope)

        finished_at = time.time()
        total_duration = finished_at - started_at

        # 确定最终状态
        final_state = self._determine_final_state(logs)

        return ExecutionResult(
            success=final_state == "SUCCESS",
            node_logs=logs,
            final_state=final_state,
            final_variables=scope.snapshot(),
            started_at=started_at,
            finished_at=finished_at,
            total_duration=total_duration,
        )

    # ------------------------------------------------------------------
    # DAG 遍历（迭代式栈，非递归）
    # ------------------------------------------------------------------

    def _traverse(
        self,
        start_node_id: str,
        dry_run: bool,
        scope: VariableScope,
    ) -> List[NodeExecResult]:
        """迭代式栈遍历 DAG（§3.5），防递归爆栈。"""
        stack: List[Tuple[str, int]] = [(start_node_id, 0)]
        visited: set = set()
        logs: List[NodeExecResult] = []
        abort_flag = False

        while stack:
            if self._check_emergency_stop():
                # 紧急停止
                current_id = stack[-1][0]
                logs.append(NodeExecResult(
                    node_id=current_id,
                    node_type="unknown",
                    status="ABORTED",
                    error="紧急停止",
                ))
                break

            node_id, depth = stack.pop()

            if node_id in visited:
                continue  # 防环路（兜底）
            visited.add(node_id)

            node = self._node_map.get(node_id)
            if node is None:
                logs.append(NodeExecResult(
                    node_id=node_id,
                    node_type="unknown",
                    status="FAILED",
                    error=f"节点 '{node_id}' 不存在",
                ))
                break

            # 更新工作流 step
            scope.update_builtin("workflow.step", len(logs) + 1)

            # 调试钩子（F034）：执行前暂停点；返回 "abort" 则中止本节点并中断遍历
            if self._debugger is not None:
                dbg_cmd = self._debugger.before_node(node, scope, logs)
                if dbg_cmd == "abort":
                    logs.append(NodeExecResult(
                        node_id=node.id,
                        node_type=str(node.type.value),
                        status="ABORTED",
                        error="调试器中止",
                    ))
                    break

            # 稳定性钩子（F046）：看门狗 poke + stall 中断 + 内存控制
            if self._stability is not None:
                stab_cmd = self._stability.before_node(node, scope, logs)
                if stab_cmd == "abort":
                    logs.append(NodeExecResult(
                        node_id=node.id,
                        node_type=str(node.type.value),
                        status="ABORTED",
                        error="稳定性看门狗中止（stalled）",
                    ))
                    break

            # 执行节点（F031: _execute_node 内部已注册节点输出到 self._node_outputs）
            result = self._execute_node(node, dry_run, scope)
            logs.append(result)

            # 调试钩子（F034）：执行后记录步日志/状态变更
            if self._debugger is not None:
                self._debugger.after_node(node, result, scope, logs)

            # 稳定性钩子（F046）：SUCCESS 节点落检查点（异常恢复）
            if self._stability is not None:
                self._stability.after_node(
                    node, result, scope, logs, self._node_outputs,
                )

            # 中止传播
            if result.status in ("FAILED", "ABORTED"):
                abort_flag = True
                break

            # 解析后继节点
            next_ids = self._resolve_next(node, result, scope)

            # 逆序入栈保持顺序（迭代式栈的正确入栈顺序）
            for nid in reversed(next_ids):
                # 环路检测：如果已经在 visited 中，不再入栈
                if nid not in visited:
                    # 重新加入栈
                    stack.append((nid, depth + 1))

        return logs

    def _resolve_next(
        self,
        node: Node,
        result: NodeExecResult,
        scope: VariableScope,
    ) -> List[str]:
        """解析节点的后继节点 ID。"""
        if result.status in ("FAILED", "ABORTED", "SKIPPED"):
            # 被跳过的节点看看有没有 next
            if node.next and result.status == "SKIPPED":
                return [node.next]
            return []

        if node.type == NodeType.condition:
            return self._resolve_condition_branch(node, scope)
        elif node.type == NodeType.loop:
            # loop 节点的后继由 continue_on 决定（循环结束后）
            if node.continue_on:
                return [node.continue_on]
            # 如果没有 continue_on，回环到自身（继续循环）
            return [node.id]
        elif node.type == NodeType.end:
            return []
        else:
            # atomic, wait, start：取 next
            if node.next:
                return [node.next]
            return []

    def _resolve_condition_branch(
        self,
        node: Node,
        scope: VariableScope,
    ) -> List[str]:
        """解析 condition 节点的分支选择。"""
        expression = node.params.get("expression", "")
        if not expression:
            # 无表达式时走第一个分支
            if node.branches:
                nid = node.branches[0].get("next", "")
                return [nid] if nid else []
            return []

        try:
            result = _eval_expression(expression, scope, self._node_outputs)
        except Exception:
            result = False

        # 匹配分支：真则匹配 true/yes 分支，假则匹配 false/no/else 分支
        for branch in node.branches:
            cond = branch.get("condition", "").lower()
            branch_result = _eval_expression(
                branch.get("condition", ""), scope, self._node_outputs
            ) if branch.get("condition") else False

            # 简化分支匹配：condition 为空或为 true/yes 当条件为真时走
            if not branch.get("condition"):
                # 默认分支（else）
                nid = branch.get("next", "")
                return [nid] if nid else []

        # 精确匹配：condition 是表达式本身
        best_next = None
        for branch in node.branches:
            bc = branch.get("condition", "").strip()
            if bc in ("true", "yes", "是"):
                if result:
                    best_next = branch.get("next", "")
            elif bc in ("false", "no", "否", "else"):
                if not result:
                    best_next = branch.get("next", "")

        if best_next:
            return [best_next]

        # 回退：走第一个分支
        if node.branches:
            nid = node.branches[0].get("next", "")
            return [nid] if nid else []
        return []

    # ------------------------------------------------------------------
    # 节点执行
    # ------------------------------------------------------------------

    def _execute_node(
        self,
        node: Node,
        dry_run: bool,
        scope: VariableScope,
    ) -> NodeExecResult:
        """执行单个节点（包装层）：执行并注册其输出到节点输出表。

        F031: 任何经此执行的节点（含 loop 子节点）都会写入 self._node_outputs，
        供下游 {{nodes.<id>.output}} 引用。

        GW1.2 自愈：atomic 节点真实模式失败且该错误模式首次出现时，自动重试 1 次；
        重试仍失败则标记「自愈重试 1 次」并按现有语义终止。dry_run 不重试。
        """
        result = self._dispatch_execute(node, dry_run, scope)

        # GW1.2 自愈重试（真实模式 + atomic + FAILED + 非护栏拦截）
        if (
            not dry_run
            and node.type == NodeType.atomic
            and result.status == "FAILED"
            and not (result.error or "").startswith("护栏拦截")
            and not (result.error or "").startswith("危险动作需确认")
        ):
            action_type = str(node.params.get("atomic_action", ""))
            err = result.error or ""
            if action_type and err and self._self_heal.lookup(action_type, err) is None:
                # 首次出现 → 记录失败模式并自动重试 1 次
                self._self_heal.record_failure(
                    Action(type=action_type, params=dict(node.params)), err,
                )
                retried = self._dispatch_execute(node, dry_run, scope)
                if retried.status != "SUCCESS":
                    # 重试仍失败 → 标记「自愈重试 1 次」
                    retried.error = f"{retried.error or ''}（自愈重试 1 次）"
                result = retried

        self._node_outputs[node.id] = result.output
        return result

    def _dispatch_execute(
        self,
        node: Node,
        dry_run: bool,
        scope: VariableScope,
    ) -> NodeExecResult:
        """执行单个节点（实际分派），返回执行结果。"""
        started_at = time.time()

        if node.type == NodeType.start:
            result = NodeExecResult(
                node_id=node.id, node_type="start", status="SUCCESS",
                started_at=started_at, finished_at=time.time(),
                variables_snapshot=scope.snapshot(),
            )
            return result

        elif node.type == NodeType.end:
            result = NodeExecResult(
                node_id=node.id, node_type="end", status="SUCCESS",
                started_at=started_at, finished_at=time.time(),
                variables_snapshot=scope.snapshot(),
            )
            return result

        elif node.type == NodeType.atomic:
            return self._execute_atomic(node, dry_run, scope, started_at)

        elif node.type == NodeType.wait:
            return self._execute_wait(node, dry_run, scope, started_at)

        elif node.type == NodeType.condition:
            return self._execute_condition(node, scope, started_at)

        elif node.type == NodeType.loop:
            return self._execute_loop(node, dry_run, scope, started_at)

        else:
            return NodeExecResult(
                node_id=node.id, node_type=str(node.type.value),
                status="FAILED",
                error=f"未知节点类型：{node.type}",
                started_at=started_at, finished_at=time.time(),
            )

    def _execute_atomic(
        self,
        node: Node,
        dry_run: bool,
        scope: VariableScope,
        started_at: float,
    ) -> NodeExecResult:
        """执行 atomic 节点（§3.3 + §6 安全检查）。"""
        # 1. 解析变量引用（F031: 同时解析上游节点输出 {{nodes.<id>.output}}）
        resolved_params = resolve_params(node.params, scope, self._node_outputs)

        # 2. 构建 Action
        action_type = resolved_params.get("atomic_action", "")
        if not action_type:
            return NodeExecResult(
                node_id=node.id, node_type="atomic",
                status="FAILED",
                error="atomic 节点缺少 atomic_action 参数",
                started_at=started_at, finished_at=time.time(),
            )

        action_params = {
            k: v for k, v in resolved_params.items()
            if k != "atomic_action"
        }
        action = Action(type=action_type, params=action_params)

        # 3. 过 guardrails.check()（§6 硬要求：每个 atomic 节点必须检查）
        guard_result = self.guardrails.check(action)
        if guard_result.decision == BLOCK:
            return NodeExecResult(
                node_id=node.id, node_type="atomic",
                status="FAILED",
                error=f"护栏拦截：{guard_result.reason}",
                started_at=started_at, finished_at=time.time(),
            )
        if guard_result.decision == CONFIRM:
            # deny-unconfirmed 不削弱：CONFIRM 动作仍需用户确认
            if not self.executor.auto_confirm:
                return NodeExecResult(
                    node_id=node.id, node_type="atomic",
                    status="FAILED",
                    error=f"危险动作需确认：{guard_result.reason}",
                    started_at=started_at, finished_at=time.time(),
                )

        # 4. 子流程节点（F033）：引用另一工作流，参数映射传入/传出
        if action_type == "subflow":
            return self._execute_subflow(
                node, action, action_params, dry_run, started_at, scope,
            )

        # 4. 浏览器动作走 browser_worker（F015.3 引擎集成）
        # 注意：browser_dom_ 必须先于 browser_ 判定（否则会被 browser_ 前缀吞掉）
        if action_type.startswith("browser_dom_"):
            exec_result = self._execute_browser_dom_action(
                action_type, resolved_params, dry_run,
            )
        elif action_type.startswith("browser_"):
            exec_result = self._execute_browser_action(
                action_type, resolved_params, dry_run,
            )
        # 4b. Excel 动作走 excel_worker（F016）
        elif action_type.startswith("excel_"):
            exec_result = self._execute_excel_action(
                action_type, resolved_params, dry_run,
            )
        # 4c. HTTP 动作走 http_worker（F017）
        elif action_type.startswith("http_"):
            exec_result = self._execute_http_action(
                action_type, resolved_params, dry_run,
            )
        # 4d. 文件系统动作走 filesystem_worker（F019）
        elif action_type.startswith("fs_"):
            exec_result = self._execute_filesystem_action(
                action_type, resolved_params, dry_run,
            )
        # 4e. 元素级 UI 动作走 _execute_ui_action（F027，消费 F025/F026）
        elif action_type.startswith("ui_"):
            exec_result = self._execute_ui_action(
                action_type, resolved_params, dry_run,
            )
        # 4f. GUI 辅助节点（剪贴板/对话框/通知，F032）
        elif action_type in GUI_ACTIONS:
            exec_result = self._execute_gui_action(
                action_type, resolved_params, dry_run,
            )
        # 4g. 办公节点包（Word/PDF/邮件，F036）
        elif action_type in OFFICE_ACTIONS:
            exec_result = self._execute_office_action(
                action_type, resolved_params, dry_run,
            )
        # 4h. 本地 OCR（F037）—— lazy import RapidOCR
        elif action_type in OCR_ACTIONS:
            exec_result = self._execute_ocr_action(
                action_type, resolved_params, dry_run,
            )
        # 4i. 数据库（F038）
        elif action_type in DB_ACTIONS:
            exec_result = self._execute_db_action(
                action_type, resolved_params, dry_run,
            )
        # 4j. FTP / SFTP（F039）
        elif action_type in FTP_ACTIONS:
            exec_result = self._execute_ftp_action(
                action_type, resolved_params, dry_run,
            )
        # 4k. SSH（F039）
        elif action_type in SSH_ACTIONS:
            exec_result = self._execute_ssh_action(
                action_type, resolved_params, dry_run,
            )
        # 4l. 手机自动化 ADB（F040）
        elif action_type in ADB_ACTIONS:
            exec_result = self._execute_adb_action(
                action_type, resolved_params, dry_run,
            )
        # 4m. 远程桌面 RDP（F041，高风险，引擎前经 guardrails 确认）
        elif action_type in RDP_ACTIONS:
            exec_result = self._execute_rdp_action(
                action_type, resolved_params, dry_run,
            )
        # 4n. AI 智能元素定位（GW1.3）
        elif action_type in LOCATE_ACTIONS:
            exec_result = self._execute_locate_action(
                action_type, resolved_params, dry_run,
            )
        # 4o. 数据与时间工具（GW5）—— get_time/get_date/is_workday
        elif action_type in DATA_ACTIONS:
            exec_result = self._execute_data_action(
                action_type, resolved_params, dry_run,
            )
        # 4p. 数据抓取（GW6.1）—— web_scrape
        elif action_type in SCRAPE_ACTIONS:
            exec_result = self._execute_scrape_action(
                action_type, resolved_params, dry_run,
            )
        # 4q. AI 大语言模型（GW6.2）—— ai_call
        elif action_type in AI_ACTIONS:
            exec_result = self._execute_ai_action(
                action_type, resolved_params, dry_run,
            )
        else:
            # 委托 Executor 执行
            try:
                exec_result = self.executor.execute(action, dry_run=dry_run)
            except Exception as e:
                return self._handle_node_error(
                    node, scope, str(e), started_at
                )

        # 5. 处理输出变量（F031: 优先写入结构化 data，否则写摘要）
        if node.output_variable and exec_result.performed:
            try:
                if exec_result.data is not None:
                    scope.set(node.output_variable, exec_result.data)
                else:
                    scope.set(node.output_variable, {
                        "success": exec_result.performed,
                        "summary": exec_result.summary,
                        "error": exec_result.error,
                    })
            except TypeError:
                pass

        # 6. 处理执行错误
        if exec_result.error:
            return self._handle_node_error(
                node, scope, exec_result.error, started_at,
                action_result=exec_result,
            )

        # dry_run 模式下 performed=False 是预期行为，不算失败；
        # blocked（护栏拦截/依赖不可用/选择器无法锚定/越界）一律视为失败
        is_error = (exec_result.error is not None
                    or exec_result.reason in ("执行出错",)
                    or exec_result.blocked)
        status = "SUCCESS" if not is_error else "FAILED"
        # F031: 节点输出 = worker 结构化数据；无则退化为 {performed, summary}
        node_output: Any = exec_result.data
        if node_output is None:
            node_output = {
                "performed": exec_result.performed,
                "summary": exec_result.summary,
            }
        return NodeExecResult(
            node_id=node.id, node_type="atomic",
            status=status,
            started_at=started_at, finished_at=time.time(),
            action_result=exec_result,
            output=node_output,
            variables_snapshot=scope.snapshot(),
        )

    def _execute_browser_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行浏览器动作（F015.3）—— lazy import browser_worker。

        Args:
            action_type: 以 browser_ 开头的动作类型
            resolved_params: 解析后的参数字典
            dry_run: 是否为演练模式

        Returns:
            ExecResult 兼容对象
        """
        from ai_shadowbot.executor import ExecResult

        # dry_run 模式下不连 bridge，返回描述性结果
        if dry_run:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason="dry_run 模式未真实执行浏览器动作",
                summary=f"[dry_run] 将执行浏览器动作 {action_type}",
            )

        # 真实模式：lazy import browser_worker 并执行
        try:
            from ai_shadowbot.browser_worker import BrowserWorker
        except ImportError as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"browser_worker 不可用：{e}",
                error=str(e),
                summary=f"[错误] browser_worker 导入失败 —— {e}",
            )

        # 使用 engine 已构造的 browser_worker 或临时创建
        bw = self._browser_worker
        if bw is None:
            bw = BrowserWorker(auto_start=False)

        # 动作映射
        _MAP = {
            "browser_navigate": lambda: bw.navigate(
                resolved_params.get("url", "https://example.com")
            ),
            "browser_click": lambda: bw.click(
                x=int(resolved_params.get("x", 0)),
                y=int(resolved_params.get("y", 0)),
            ),
            "browser_type": lambda: bw.type_text(
                text=str(resolved_params.get("text", "")),
            ),
            "browser_screenshot": lambda: bw.screenshot(),
            "browser_wait": lambda: bw.wait(
                seconds=float(resolved_params.get("seconds", 1)),
            ),
            "browser_scroll": lambda: bw.scroll(
                dx=int(resolved_params.get("dx", 0)),
                dy=int(resolved_params.get("dy", 0)),
            ),
            "browser_extract_text": lambda: bw.extract_text(
                selector=str(resolved_params.get("selector", "")),
            ),
        }

        handler = _MAP.get(action_type)
        if handler is None:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"未知浏览器动作：{action_type}",
                summary=f"[错误] 未知浏览器动作 {action_type}",
            )

        try:
            result = handler()
            if result.get("success"):
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=True,
                    blocked=False,
                    summary=f"[执行] 浏览器动作 {action_type} 完成",
                    data=result,  # F031: 捕获 worker 返回数据（如截图路径、文本）
                )
            else:
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=False,
                    blocked=False,
                    reason=f"浏览器动作执行失败",
                    error=result.get("error", "未知错误"),
                    summary=f"[错误] {action_type} —— {result.get('error', '未知错误')}",
                )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason=f"执行出错：{e}",
                error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

    def _execute_excel_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行 Excel/CSV 动作（F016）—— lazy import excel_worker。

        Args:
            action_type: excel_read / excel_write
            resolved_params: 解析后的参数字典
            dry_run: 是否为演练模式

        Returns:
            ExecResult 兼容对象
        """
        from ai_shadowbot.executor import ExecResult

        # dry_run 模式下不真读写文件
        if dry_run:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason="dry_run 模式未真实执行 Excel/CSV 动作",
                summary=f"[dry_run] 将执行 Excel/CSV 动作 {action_type}",
            )

        try:
            from ai_shadowbot.excel_worker import ExcelWorker
            worker = ExcelWorker()
        except ImportError as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"excel_worker 不可用：{e}",
                error=str(e),
                summary=f"[错误] excel_worker 导入失败 —— {e}",
            )

        _path = resolved_params.get("path", "")
        _ext = os.path.splitext(_path)[1].lower()
        _is_excel = _ext in (".xlsx", ".xls", ".xlsm")

        def _read() -> dict:
            if _is_excel:
                return worker.read_excel(path=_path, sheet=resolved_params.get("sheet", ""))
            return worker.read_csv(
                path=_path,
                delimiter=resolved_params.get("delimiter", ","),
                has_header=resolved_params.get("has_header", True),
            )

        def _write() -> dict:
            if _is_excel:
                return worker.write_excel(
                    path=_path,
                    headers=resolved_params.get("headers", []),
                    rows=resolved_params.get("rows", []),
                    sheet=resolved_params.get("sheet", "Sheet1"),
                )
            return worker.write_csv(
                path=_path,
                headers=resolved_params.get("headers", []),
                rows=resolved_params.get("rows", []),
            )

        _MAP = {
            "excel_read": _read,
            "excel_write": _write,
        }

        handler = _MAP.get(action_type)
        if handler is None:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"未知 Excel 动作：{action_type}",
                summary=f"[错误] 未知 Excel 动作 {action_type}",
            )

        try:
            result = handler()
            if result.get("success"):
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=True,
                    blocked=False,
                    summary=f"[执行] Excel 动作 {action_type} 完成",
                    data=result,  # F031: 捕获 Excel 返回数据（headers/rows 等）
                )
            else:
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=False,
                    blocked=False,
                    reason="Excel 动作执行失败",
                    error=result.get("error", "未知错误"),
                    summary=f"[错误] {action_type} —— {result.get('error', '未知错误')}",
                )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason=f"执行出错：{e}",
                error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

    def _execute_http_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行 HTTP 动作（F017）—— lazy import http_worker。

        Args:
            action_type: http_request / http_get / http_post / http_put / http_delete
            resolved_params: 解析后的参数字典
            dry_run: 是否为演练模式

        Returns:
            ExecResult 兼容对象
        """
        from ai_shadowbot.executor import ExecResult

        # dry_run 模式下不真发 HTTP 请求
        if dry_run:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason="dry_run 模式未真实执行 HTTP 请求",
                summary=f"[dry_run] 将执行 HTTP 动作 {action_type}",
            )

        try:
            from ai_shadowbot.http_worker import HttpWorker
            worker = HttpWorker()
        except ImportError as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"http_worker 不可用：{e}",
                error=str(e),
                summary=f"[错误] http_worker 导入失败 —— {e}",
            )

        url = resolved_params.get("url", "")
        headers = resolved_params.get("headers", None)
        body = resolved_params.get("body", None)
        method = resolved_params.get("method", "GET")
        timeout = int(resolved_params.get("timeout", 30))

        _MAP = {
            "http_request": lambda: worker.request(
                method=method,
                url=url,
                headers=headers,
                body=body,
                timeout=timeout,
            ),
            "http_get": lambda: worker.get(url=url, headers=headers),
            "http_post": lambda: worker.post(
                url=url, body=body, headers=headers,
            ),
            "http_put": lambda: worker.put(
                url=url, body=body, headers=headers,
            ),
            "http_delete": lambda: worker.delete(url=url, headers=headers),
        }

        handler = _MAP.get(action_type)
        if handler is None:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"未知 HTTP 动作：{action_type}",
                summary=f"[错误] 未知 HTTP 动作 {action_type}",
            )

        try:
            result = handler()
            if result.get("success"):
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=True,
                    blocked=False,
                    summary=f"[执行] HTTP 动作 {action_type} 完成",
                    data=result,  # F031: 捕获 HTTP 响应数据（status/body 等）
                )
            else:
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=False,
                    blocked=False,
                    reason="HTTP 请求失败",
                    error=result.get("error", "未知错误"),
                    summary=f"[错误] {action_type} —— {result.get('error', '未知错误')}",
                )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason=f"执行出错：{e}",
                error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

    def _execute_browser_dom_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行 DOM 级浏览器动作（F035）—— 委托 browser_dom_worker（Playwright 通道）。

        dry_run 返回确定性 mock，绝不启动浏览器 / import playwright；
        真实模式由 worker lazy import playwright（沙箱无浏览器将清晰 blocked）。
        """
        from ai_shadowbot.browser_dom_worker import BrowserDomWorker
        return BrowserDomWorker().execute(action_type, resolved_params, dry_run)

    def _execute_filesystem_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行文件系统动作（F019）—— lazy import filesystem_worker。

        Args:
            action_type: fs_read / fs_write / fs_delete / fs_list / fs_exists / ...
            resolved_params: 解析后的参数字典
            dry_run: 是否为演练模式

        Returns:
            ExecResult 兼容对象
        """
        from ai_shadowbot.executor import ExecResult

        # dry_run 模式下不真操作文件
        if dry_run:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason="dry_run 模式未真实执行文件系统动作",
                summary=f"[dry_run] 将执行文件系统动作 {action_type}",
            )

        try:
            from ai_shadowbot.filesystem_worker import FilesystemWorker
            worker = FilesystemWorker()
        except ImportError as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"filesystem_worker 不可用：{e}",
                error=str(e),
                summary=f"[错误] filesystem_worker 导入失败 —— {e}",
            )

        path = resolved_params.get("path", "")
        content = resolved_params.get("content", "")
        encoding = resolved_params.get("encoding", "utf-8")

        _MAP = {
            "fs_read": lambda: worker.read_file(path=path, encoding=encoding),
            "fs_write": lambda: worker.write_file(
                path=path, content=content, encoding=encoding,
            ),
            "fs_append": lambda: worker.append_file(
                path=path, content=content,
            ),
            "fs_copy": lambda: worker.copy_file(
                src=resolved_params.get("src", ""),
                dst=resolved_params.get("dst", ""),
            ),
            "fs_move": lambda: worker.move_file(
                src=resolved_params.get("src", ""),
                dst=resolved_params.get("dst", ""),
            ),
            "fs_delete": lambda: worker.delete_file(path=path),
            "fs_list": lambda: worker.list_dir(path=path),
            "fs_mkdir": lambda: worker.mkdir(path=path),
            "fs_exists": lambda: worker.exists(path=path),
            "fs_info": lambda: worker.get_info(path=path),
        }

        handler = _MAP.get(action_type)
        if handler is None:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=True,
                reason=f"未知文件系统动作：{action_type}",
                summary=f"[错误] 未知文件系统动作 {action_type}",
            )

        try:
            result = handler()
            if result.get("success"):
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=True,
                    blocked=False,
                    summary=f"[执行] 文件系统动作 {action_type} 完成",
                    data=result,  # F031: 捕获 FS 返回数据（文件内容/列表等）
                )
            else:
                return ExecResult(
                    action=Action(type=action_type, params=resolved_params),
                    performed=False,
                    blocked=False,
                    reason="文件系统动作执行失败",
                    error=result.get("error", "未知错误"),
                    summary=f"[错误] {action_type} —— {result.get('error', '未知错误')}",
                )
        except Exception as e:
            return ExecResult(
                action=Action(type=action_type, params=resolved_params),
                performed=False,
                blocked=False,
                reason=f"执行出错：{e}",
                error=str(e),
                summary=f"[错误] {action_type} —— {e}",
            )

    def _execute_ui_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行元素级 UI 动作（F027）—— 委托 ui_worker（与 browser/excel/http/fs 同构）。

        四类动作：ui_click_element / ui_set_text / ui_get_text / ui_wait_element。
        真实操作经 ui_worker.lazy import pyautogui；dry_run 用 F025 mock 树。
        engine.py 本身绝不 import pyautogui（§6.2 铁律 2，仅 worker 内 lazy import）。
        """
        from ai_shadowbot.ui_worker import UIWorker
        return UIWorker().execute(action_type, resolved_params, dry_run)

    def _execute_gui_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行 GUI 辅助节点（F032）—— 委托 gui_worker（剪贴板/对话框/通知）。

        dry_run 返回确定性 mock，绝不 import 桌面/Tk/剪贴板库；真实模式由 worker lazy import。
        """
        from ai_shadowbot.gui_worker import GUIWorker
        return GUIWorker().execute(action_type, resolved_params, dry_run)

    def _execute_office_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行办公节点（F036）—— 委托 office_worker（Word/PDF/邮件）。

        dry_run 返回确定性 mock，绝不 import python-docx/pypdf/连接邮件服务器；
        真实模式由 worker lazy import。
        """
        from ai_shadowbot.office_worker import OfficeWorker
        return OfficeWorker().execute(action_type, resolved_params, dry_run)

    def _execute_ocr_action(
        self,
        action_type: str,
        resolved_params: dict,
        dry_run: bool,
    ) -> Any:
        """执行本地 OCR 动作（F037）—— 委托 OCRWorker（RapidOCR 通道）。

        dry_run 返回确定性 mock，绝不 import RapidOCR/opencv；
        真实模式由 worker lazy import。
        """
        if self._ocr_worker is not None:
            return self._ocr_worker.execute(action_type, resolved_params, dry_run)
        return OCRWorker().execute(action_type, resolved_params, dry_run)

    def _execute_db_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行数据库动作（F038）—— 委托 database_worker。

        dry_run 返回确定性 mock；真实模式 lazy import 驱动（mysql/postgres）。
        """
        from ai_shadowbot.database_worker import DatabaseWorker
        return DatabaseWorker().execute(action_type, resolved_params, dry_run)

    def _execute_ftp_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行 FTP / SFTP 动作（F039）—— 委托 ftp_worker。"""
        from ai_shadowbot.ftp_worker import FTPWorker
        return FTPWorker().execute(action_type, resolved_params, dry_run)

    def _execute_ssh_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行 SSH 动作（F039）—— 委托 ssh_worker。

        注意：ssh_run 属高风险，执行前经 guardrails 二次确认。
        """
        from ai_shadowbot.ssh_worker import SSHWorker
        return SSHWorker().execute(action_type, resolved_params, dry_run)

    def _execute_adb_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行手机自动化 ADB 动作（F040）—— 委托 adb_worker。"""
        from ai_shadowbot.adb_worker import ADBWorker
        worker = ADBWorker()
        if action_type == "adb_collect_market":
            return worker.execute(
                action_type, resolved_params, dry_run, self._check_emergency_stop,
                self.emergency_stop.report_progress if self.emergency_stop else None,
            )
        return worker.execute(action_type, resolved_params, dry_run)

    def _execute_rdp_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行远程桌面 RDP 动作（F041）—— 委托 rdp_worker。

        注意：rdp_connect 高风险，执行前经 guardrails 二次确认（mstsc.exe 已纳入 RISKY_APP_PATTERNS）。
        """
        from ai_shadowbot.rdp_worker import RDPWorker
        return RDPWorker().execute(action_type, resolved_params, dry_run)

    def _execute_data_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行数据与时间工具动作（GW5）—— 委托 data_worker。

        get_time/get_date/is_workday 为纯标准库实现；
        dry_run 返回确定性 mock，真实模式直接执行。
        """
        from ai_shadowbot.data_worker import DataWorker
        return DataWorker().execute(action_type, resolved_params, dry_run)

    def _execute_scrape_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行数据抓取动作（GW6.1）—— 委托 scrape_worker。

        web_scrape 复用 Playwright 通道抓取网页表格/列表为结构化数据；
        dry_run 返回确定性 mock，真实模式缺 playwright 时清晰 blocked。
        """
        from ai_shadowbot.scrape_worker import ScrapeWorker
        return ScrapeWorker().execute(action_type, resolved_params, dry_run)

    def _execute_ai_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行 AI 大语言模型动作（GW6.2）—— 委托 ai_worker。

        ai_call 复用 planner 的 LLM 客户端抽象；dry_run 返回确定性 mock，
        真实模式无 API key / mock 配置时清晰 blocked。
        """
        from ai_shadowbot.ai_worker import AIActionWorker
        return AIActionWorker().execute(action_type, resolved_params, dry_run)

    def _execute_locate_action(
        self, action_type: str, resolved_params: dict, dry_run: bool
    ) -> Any:
        """执行 AI 智能元素定位（GW1.3）—— 委托 locate_worker。"""
        from ai_shadowbot.locate_worker import LocateWorker
        return LocateWorker().execute(action_type, resolved_params, dry_run)


    def _execute_subflow(
        self,
        node: Node,
        action: Action,
        action_params: dict,
        dry_run: bool,
        started_at: float,
        scope: VariableScope,
    ) -> NodeExecResult:
        """执行子流程节点（F033）：引用另一工作流，参数映射传入/传出。

        流程：
          1. 取 workflow_id，从注册表解析子工作流（未注册即清晰 FAILED）
          2. 解析 inputs 映射（父 scope + 父 _node_outputs → 子 Variable）
          3. 以合并变量构造子工作流副本，递归执行（复用 self._run）
          4. 映射 outputs 回父 _node_outputs，供下游 {{nodes.<id>.output}} 引用
          5. 嵌套深度硬上限 MAX_SUBFLOW_DEPTH，防无限递归
        """
        workflow_id = action_params.get("workflow_id")
        # 深度保护
        self._subflow_depth += 1
        try:
            if self._subflow_depth > self.MAX_SUBFLOW_DEPTH:
                return NodeExecResult(
                    node_id=node.id, node_type="atomic", status="FAILED",
                    error=f"子流程嵌套深度超过上限 {self.MAX_SUBFLOW_DEPTH}",
                    started_at=started_at, finished_at=time.time(),
                )

            sub_wf = self._workflow_registry.get(workflow_id)
            if sub_wf is None:
                return NodeExecResult(
                    node_id=node.id, node_type="atomic", status="FAILED",
                    error=f"子流程 '{workflow_id}' 未注册（先用 engine.register_workflow 注入）",
                    started_at=started_at, finished_at=time.time(),
                )

            # 2. 解析 inputs：父变量名/模板 → 子变量实际值
            mapped: Dict[str, Variable] = {}
            inputs = action_params.get("inputs") or {}
            for sub_var, raw in inputs.items():
                if isinstance(raw, str):
                    val = resolve_template(raw, scope, self._node_outputs)
                else:
                    val = raw
                mapped[sub_var] = Variable(default=val)

            # 3. 构造子工作流副本（合并传入变量），递归执行
            sub_wf_copy = dataclasses.replace(
                sub_wf, variables={**sub_wf.variables, **mapped}
            )
            saved_outputs = self._node_outputs
            saved_node_map = self._node_map
            try:
                sub_result = self._run(sub_wf_copy, dry_run)
            finally:
                # 还原父级执行上下文（_run 会重置这些）
                self._node_outputs = saved_outputs
                self._node_map = saved_node_map

            if not sub_result.success:
                return NodeExecResult(
                    node_id=node.id, node_type="atomic", status="FAILED",
                    error=f"子流程 '{workflow_id}' 执行失败",
                    started_at=started_at, finished_at=time.time(),
                )

            # 4. 映射 outputs：子变量名 → 父键
            out_map: Dict[str, Any] = {}
            outputs = action_params.get("outputs") or {}
            for parent_key, sub_var in outputs.items():
                out_map[parent_key] = sub_result.final_variables.get(sub_var)

            # 注册到父 _node_outputs，下游可用 {{nodes.<id>.output}} 引用
            self._node_outputs[node.id] = out_map
            return NodeExecResult(
                node_id=node.id, node_type="atomic", status="SUCCESS",
                output=out_map,
                started_at=started_at, finished_at=time.time(),
                action_result=ExecResult(
                    action=action, performed=True, blocked=False,
                    summary=f"[执行] 子流程 {workflow_id} 完成，导出 {len(out_map)} 个变量",
                    data=out_map,
                ),
            )
        finally:
            self._subflow_depth -= 1

    def _execute_wait(
        self,
        node: Node,
        dry_run: bool,
        scope: VariableScope,
        started_at: float,
    ) -> NodeExecResult:
        """执行 wait 节点。"""
        resolved = resolve_params(node.params, scope)
        seconds_str = resolved.get("seconds", "1")
        try:
            seconds = float(seconds_str)
        except (ValueError, TypeError):
            seconds = 1.0

        # 安全检查
        action = Action(type="wait", params={"seconds": seconds})
        guard_result = self.guardrails.check(action)
        if guard_result.decision == BLOCK:
            return NodeExecResult(
                node_id=node.id, node_type="wait",
                status="FAILED",
                error=f"护栏拦截：{guard_result.reason}",
                started_at=started_at, finished_at=time.time(),
            )

        if not dry_run:
            # 可中断睡眠：分段 sleep 并周期性检查紧急停止（F046 看门狗可借此打断长等待）
            remaining = seconds
            while remaining > 0:
                if self._check_emergency_stop():
                    return NodeExecResult(
                        node_id=node.id, node_type="wait",
                        status="ABORTED",
                        error="紧急停止",
                        started_at=started_at, finished_at=time.time(),
                    )
                step = min(0.05, remaining)
                time.sleep(step)
                remaining -= step

        finished_at = time.time()
        return NodeExecResult(
            node_id=node.id, node_type="wait",
            status="SUCCESS",
            started_at=started_at, finished_at=finished_at,
            variables_snapshot=scope.snapshot(),
        )

    def _execute_condition(
        self,
        node: Node,
        scope: VariableScope,
        started_at: float,
    ) -> NodeExecResult:
        """执行 condition 节点 — 表达式评估由 _resolve_next 完成。"""
        # condition 节点的核心逻辑在 _resolve_next 中完成分支选择
        # 此处仅记录执行状态
        expression = node.params.get("expression", "")
        try:
            result = _eval_expression(expression, scope, self._node_outputs)
        except Exception:
            result = False

        return NodeExecResult(
            node_id=node.id, node_type="condition",
            status="SUCCESS",
            started_at=started_at, finished_at=time.time(),
            variables_snapshot=scope.snapshot(),
        )

    def _execute_loop(
        self,
        node: Node,
        dry_run: bool,
        scope: VariableScope,
        started_at: float,
    ) -> NodeExecResult:
        """执行 loop 节点（while/for/for_each），max_iterations 硬上限 1000。"""
        resolved = resolve_params(node.params, scope)
        loop_type = resolved.get("loop_type", "while")
        max_iterations = min(
            int(resolved.get("max_iterations", 100)),
            1000,
        )

        if not node.children:
            return NodeExecResult(
                node_id=node.id, node_type="loop",
                status="FAILED",
                error="loop 节点没有子节点",
                started_at=started_at, finished_at=time.time(),
            )

        iteration = 0

        if loop_type == "while":
            condition = resolved.get("condition", "")
            while iteration < max_iterations:
                if self._check_emergency_stop():
                    break
                try:
                    should_continue = _eval_expression(condition, scope, self._node_outputs)
                except Exception:
                    should_continue = False
                if not should_continue:
                    break

                for child_id in node.children:
                    child_result = self._execute_node(
                        self._node_map.get(child_id), dry_run, scope,
                    )
                    if child_result.status in ("FAILED", "ABORTED"):
                        # 传播给 loop 节点
                        return NodeExecResult(
                            node_id=node.id, node_type="loop",
                            status=child_result.status,
                            error=child_result.error,
                            started_at=started_at, finished_at=time.time(),
                        )
                iteration += 1

        elif loop_type == "for":
            count_str = resolved.get("count", "1")
            try:
                count = min(int(count_str), max_iterations)
            except (ValueError, TypeError):
                count = 1
            count = min(count, max_iterations)

            for _ in range(count):
                if self._check_emergency_stop():
                    break
                for child_id in node.children:
                    child_node = self._node_map.get(child_id)
                    if child_node:
                        child_result = self._execute_node(
                            child_node, dry_run, scope,
                        )
                        if child_result.status in ("FAILED", "ABORTED"):
                            return NodeExecResult(
                                node_id=node.id, node_type="loop",
                                status=child_result.status,
                                error=child_result.error,
                                started_at=started_at, finished_at=time.time(),
                            )

        elif loop_type == "for_each":
            iterable_ref = resolved.get("iterable", "")
            item_var = resolved.get("item_var", "item")
            items = scope.get(
                iterable_ref.replace("{{variables.", "").replace("}}", ""),
                [],
            )
            if not isinstance(items, list):
                items = []

            for item in items[:max_iterations]:
                if self._check_emergency_stop():
                    break
                scope.set_local(item_var, item)
                for child_id in node.children:
                    child_node = self._node_map.get(child_id)
                    if child_node:
                        child_result = self._execute_node(
                            child_node, dry_run, scope,
                        )
                        if child_result.status in ("FAILED", "ABORTED"):
                            return NodeExecResult(
                                node_id=node.id, node_type="loop",
                                status=child_result.status,
                                error=child_result.error,
                                started_at=started_at, finished_at=time.time(),
                            )

        return NodeExecResult(
            node_id=node.id, node_type="loop",
            status="SUCCESS",
            started_at=started_at, finished_at=time.time(),
            variables_snapshot=scope.snapshot(),
        )

    # ------------------------------------------------------------------
    # 错误处理
    # ------------------------------------------------------------------

    def _handle_node_error(
        self,
        node: Node,
        scope: VariableScope,
        error: str,
        started_at: float,
        action_result: Optional[ExecResult] = None,
    ) -> NodeExecResult:
        """处理节点执行错误，应用错误策略。"""
        # 确定错误策略
        strategy = node.error_strategy
        if strategy is None and self._workflow is not None:
            strategy = self._workflow.error_strategy
        if strategy is None:
            strategy = ErrorStrategy(type=ErrorStrategyType.abort_type)

        handle_result = self._error_handler.handle(
            node.id, error, strategy,
        )

        if handle_result.action == ErrorAction.retry:
            # 重试：等待退避时间
            if handle_result.delay > 0 and not self._dry_run:
                time.sleep(handle_result.delay)
            # 注意：重试由上层调用方（_traverse）再次入栈实现
            # 这里返回 RUNNING 状态让遍历器重新处理
            return NodeExecResult(
                node_id=node.id, node_type=str(node.type.value),
                status="RUNNING",
                error=handle_result.message,
                started_at=started_at, finished_at=time.time(),
                action_result=action_result,
            )

        return NodeExecResult(
            node_id=node.id, node_type=str(node.type.value),
            status=handle_result.node_status,
            error=handle_result.message,
            started_at=started_at, finished_at=time.time(),
            action_result=action_result,
            variables_snapshot=scope.snapshot(),
        )

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _check_emergency_stop(self) -> bool:
        """检查紧急停止标志。"""
        if self.emergency_stop is not None:
            return self.emergency_stop.is_stopped()
        return False

    @staticmethod
    def _determine_final_state(logs: List[NodeExecResult]) -> str:
        """根据节点日志确定最终执行状态。"""
        if not logs:
            return "FAILED"

        # 如果有 ABORTED 节点 → ABORTED
        if any(log.status == "ABORTED" for log in logs):
            return "ABORTED"
        # 如果有 FAILED → FAILED
        if any(log.status == "FAILED" for log in logs):
            return "FAILED"
        # 如果有 DEGRADED → DEGRADED（部分成功）
        if any(log.status == "DEGRADED" for log in logs):
            return "DEGRADED"
        # 所有节点成功
        return "SUCCESS"
