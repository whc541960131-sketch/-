#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 版影刀 · L5 跨 AI 触发网关

扩展 soara-l5bridge，新增工作流引擎 API，让外部 AI 工具（trae / 网页AI / MCP客户端等）
能通过 HTTP REST API 或 MCP stdio 调用我们的工作流编译器 + 执行引擎。

一键编译+执行：
  POST /l5/ai-run  {"query":"打开记事本输入hello并截图"} -> {workflow, execution}

用法：
  # 启动网关（HTTP + MCP 双模）
  #   HTTP  监听 --port（默认 8792）
  #   MCP   通过 streamable-http 监听独立端口 8794（http://127.0.0.1:8794/mcp），与 HTTP 不冲突
  python -m ai_shadowbot.l5_gateway --mode both --port 8792

  # 外部 AI 调用（HTTP）
  curl -X POST http://127.0.0.1:8792/l5/ai-run \
    -H 'content-type: application/json' \
    -d '{"query": "打开记事本输入hello并截图"}'
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import datetime
import uuid
import base64
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field
from pydantic import BaseModel
# 模块级导入 WebSocket：因本模块启用了 `from __future__ import annotations`，
# 处理函数签名里的 `ws: WebSocket` 注解会被当作字符串。FastAPI 在解析时会
# 到模块全局命名空间里求值该字符串，故必须在此（而非 build_app 内部）导入，
# 否则会被误判为 query 参数。
from fastapi import WebSocket  # noqa: E402  (置于 future-annotations 模块全局，供 WS 路由注解求值)

# ----------------------------------------------------------------------------
# 工作流引擎导入
# ----------------------------------------------------------------------------
_PROJECT_ROOT = Path(__file__).resolve().parent.parent  # ai_shadowbot/.. -> 自动系统
sys.path.insert(0, str(_PROJECT_ROOT))

from ai_shadowbot.config import Config
from ai_shadowbot.compiler import WorkflowCompiler, CompileResult
from ai_shadowbot.engine import Engine, ExecutionResult
from ai_shadowbot.guardrails import Guardrails, EmergencyStop
from ai_shadowbot.executor import Executor
from ai_shadowbot.observer import Observer
# F041: Agent Loop / 自愈 / 模板市场 对外接口
from ai_shadowbot.l5_agent_bridge import (
    agent_run as _agent_run,
    observe_state as _observe_state,
    act as _act,
    get_template_market,
    get_blocking_history,
    ConfirmationHub,
    SupervisedAgentRun,
    supervised_agent_run as _supervised_agent_run,
)
from ai_shadowbot.debug_session import (
    DebugSessionManager,
    DebugSession,
)
from ai_shadowbot.dispatch_center import DispatchCenter, WorkerAgent
from ai_shadowbot.flow_recorder import RecorderManager, RecorderError  # F045

# F042: 人机协作（后端半）单例
_CONFIRM_HUB = ConfirmationHub()
_SUPERVISED_RUNS: Dict[str, SupervisedAgentRun] = {}

# F034: 调试器（后端半）单例
_DEBUG_SESSIONS = DebugSessionManager()

# F044: 多机调度中心（后端半）单例 + 可注入的本地 worker 执行器
_DISPATCH_CENTER = DispatchCenter()
_LOCAL_WORKER_EXECUTOR = None  # 默认 None -> 使用 run_workflow；测试可 monkeypatch 为 fake

# F045: 录制器（后端半）单例
_RECORDER_MANAGER = RecorderManager()

# GW3.2: 全局热键触发器（后端半）单例（惰性创建，复用 canvas_api）
_HOTKEY_TRIGGER: Optional[Any] = None


def _get_hotkey_trigger():
    """惰性构造全局热键触发器单例。"""
    global _HOTKEY_TRIGGER
    if _HOTKEY_TRIGGER is None:
        from ai_shadowbot.scheduler import HotkeyTrigger
        _HOTKEY_TRIGGER = HotkeyTrigger(_canvas_api)
    return _HOTKEY_TRIGGER


# GW3.3: Webhook 触发器（后端半）单例
_WEBHOOK_TRIGGER: Optional[Any] = None


def _get_webhook_trigger():
    """惰性构造 Webhook 触发器单例。"""
    global _WEBHOOK_TRIGGER
    if _WEBHOOK_TRIGGER is None:
        from ai_shadowbot.scheduler import WebhookTrigger
        _WEBHOOK_TRIGGER = WebhookTrigger(_canvas_api)
    return _WEBHOOK_TRIGGER

# F034: 调试引擎工厂（测试可 monkeypatch 为 FakeExecutor 引擎）
def _make_debug_engine(workflow_json: Dict[str, Any], mode: str):
    """构造一个用于调试执行的工作流引擎（复用 run_workflow 的构造方式）。"""
    from ai_shadowbot.workflow import Workflow, WorkflowSchema
    from ai_shadowbot.config import Config
    from ai_shadowbot.guardrails import Guardrails, EmergencyStop
    from ai_shadowbot.observer import Observer
    from ai_shadowbot.executor import Executor
    from ai_shadowbot.engine import Engine
    from ai_shadowbot.browser_worker import BrowserWorker

    if hasattr(Workflow, "from_dict"):
        wf = Workflow.from_dict(workflow_json)
    else:
        wf = Workflow(
            id=workflow_json.get("id", "wf_debug"),
            name=workflow_json.get("name", "debug"),
            nodes=[Node(**n) for n in workflow_json.get("nodes", [])],
        )
    # 校验通过才构造引擎（与 run_workflow 一致）
    errors = WorkflowSchema.validate(wf)
    if errors:
        raise ValueError(f"DAG 校验失败: {errors}")

    config = Config.from_env()
    guardrails = Guardrails(config=config, strategy="single")
    emergency = EmergencyStop()
    observer = Observer(screen_mask_sensitive=config.screen_mask_sensitive)
    executor = Executor(
        dry_run=(mode != "real"),
        guardrails=guardrails,
        emergency_stop=emergency,
        observer=observer,
    )
    browser_worker = BrowserWorker(auto_start=False)
    return Engine(executor=executor, guardrails=guardrails, browser_worker=browser_worker)

# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
PORT = int(os.environ.get("L5BRIDGE_PORT", "8792"))
# both 模式下 MCP 使用的独立端口（streamable-http），与 HTTP 的 --port 分离，避免二次 bind 冲突
MCP_PORT = int(os.environ.get("L5BRIDGE_MCP_PORT", "8794"))
TOKEN = os.environ.get("L5BRIDGE_TOKEN", "")


# ---------------------------------------------------------------------------
# GW4.3 运行日志滚动治理（data/logs/，RotatingFileHandler 5MB x 5）
# ---------------------------------------------------------------------------

def _setup_logging():
    """配置根 logger：stdout + data/logs/shadowbot.log（按大小滚动）。

    maxBytes=5MB，backupCount=5（最多保留 6 个文件）。失败静默降级 stdout。
    """
    import logging
    from logging.handlers import RotatingFileHandler

    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "..", "data", "logs")
    log_dir = os.path.normpath(log_dir)
    os.makedirs(log_dir, exist_ok=True)

    root = logging.getLogger()
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return  # 已配置

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s"
    )
    # 文件 handler（滚动）
    try:
        fh = RotatingFileHandler(
            os.path.join(log_dir, "shadowbot.log"),
            maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8",
        )
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception:  # noqa: BLE001
        pass
    # stdout handler
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(sh)
    root.setLevel(logging.INFO)


_setup_logging()

# 使用模块级 logger（供端点/调度共用）
_logger = logging.getLogger("ai_shadowbot.l5_gateway")

_runs: dict = {}
_lock = threading.Lock()


# ----------------------------------------------------------------------------
# 运行实例
# ----------------------------------------------------------------------------
class L5Run:
    def __init__(self, run_id: str, query: str, mode: str = "dry_run"):
        self.run_id = run_id
        self.query = query
        self.mode = mode
        self.status = "pending"
        self.result: Optional[Dict[str, Any]] = None
        self.error: Optional[str] = None
        self.started_at = datetime.datetime.now().isoformat(timespec="seconds")

    def start(self):
        """执行一次 ai-run（编译 + 执行）。"""
        self.status = "compiling"
        try:
            config = Config.from_env()
            guardrails = Guardrails(config=config, strategy="single")
            emergency = EmergencyStop()
            emergency.arm_hotkey()
            observer = Observer(screen_mask_sensitive=config.screen_mask_sensitive)
            executor = Executor(
                dry_run=(self.mode != "real"),
                guardrails=guardrails,
                emergency_stop=emergency,
                observer=observer,
            )
            compiler = WorkflowCompiler(config)

            # F015.3: 创建 BrowserWorker（auto_start=False，L5 网关不自动拉起 bridge）
            from ai_shadowbot.browser_worker import BrowserWorker
            browser_worker = BrowserWorker(auto_start=False)

            engine = Engine(
                executor=executor,
                guardrails=guardrails,
                emergency_stop=emergency,
                browser_worker=browser_worker,
            )

            # Step 1: 编译
            compile_result = compiler.compile(self.query)
            if not compile_result.success:
                self.status = "compile_failed"
                self.error = compile_result.reason
                return

            workflow = compile_result.workflow
            self.status = "compiled"

            # Step 2: 执行
            if self.mode == "compile_only":
                self.status = "completed"
                self.result = {"workflow": workflow.to_dict() if hasattr(workflow, 'to_dict') else str(workflow)}
                return

            self.status = "executing"
            exec_result = engine.execute(workflow)
            self.status = "completed"
            self.result = {
                "workflow": workflow.to_dict() if hasattr(workflow, 'to_dict') else str(workflow),
                "execution": {
                    "success": exec_result.success,
                    "final_state": exec_result.final_state,
                    "total_duration": exec_result.total_duration,
                    "node_count": len(exec_result.node_logs),
                    "node_logs": [
                        {"node_id": n.node_id, "node_type": n.node_type,
                         "status": n.status, "error": n.error,
                         "duration": round((n.finished_at or 0) - (n.started_at or 0), 2)}
                        for n in exec_result.node_logs
                    ],
                }
            }

        except Exception as e:
            self.status = "failed"
            self.error = str(e)
            import traceback
            self._traceback = traceback.format_exc()

    def snapshot(self) -> dict:
        return {
            "run_id": self.run_id,
            "query": self.query,
            "mode": self.mode,
            "status": self.status,
            "error": self.error,
            "result": self.result,
            "started_at": self.started_at,
        }


# ----------------------------------------------------------------------------
# 核心逻辑
# ----------------------------------------------------------------------------
def compile_workflow(query: str) -> Dict[str, Any]:
    """编译自然语言需求为工作流 DAG。"""
    try:
        config = Config.from_env()
        compiler = WorkflowCompiler(config)
        result = compiler.compile(query)
        if result.success:
            wf = result.workflow
            return {
                "success": True,
                "workflow": wf.to_dict() if hasattr(wf, 'to_dict') else str(wf),
                "reason": result.reason,
            }
        return {"success": False, "reason": result.reason}
    except Exception as e:
        return {"success": False, "reason": str(e)}


def run_workflow(workflow_json: Dict[str, Any], mode: str = "dry_run") -> Dict[str, Any]:
    """执行一个工作流 DAG。"""
    try:
        from ai_shadowbot.workflow import Workflow, WorkflowSchema
        if hasattr(Workflow, 'from_dict'):
            wf = Workflow.from_dict(workflow_json)
        else:
            # 手动构建
            wf = Workflow(
                id=workflow_json.get("id", "wf_manual"),
                name=workflow_json.get("name", "manual"),
                nodes=[Node(**n) for n in workflow_json.get("nodes", [])],
                triggers=[Trigger(**t) for t in workflow_json.get("triggers", [])],
                variables={k: Variable(**v) for k, v in workflow_json.get("variables", {}).items()},
                error_strategy=ErrorStrategy(**workflow_json["error_strategy"]) if "error_strategy" in workflow_json else None,
            )
        errors = WorkflowSchema.validate(wf)
        if errors:
            return {"success": False, "reason": f"DAG 校验失败: {errors}"}

        config = Config.from_env()
        guardrails = Guardrails(config=config, strategy="single")
        emergency = EmergencyStop()
        observer = Observer(screen_mask_sensitive=config.screen_mask_sensitive)
        executor = Executor(
            dry_run=(mode != "real"),
            guardrails=guardrails,
            emergency_stop=emergency,
            observer=observer,
        )

        # F015.3: 创建 BrowserWorker（auto_start=False，L5 网关不自动拉起 bridge）
        from ai_shadowbot.browser_worker import BrowserWorker
        browser_worker = BrowserWorker(auto_start=False)

        engine = Engine(
            executor=executor,
            guardrails=guardrails,
            browser_worker=browser_worker,
        )

        exec_result = engine.execute(wf)
        return {
            "success": exec_result.success,
            "final_state": exec_result.final_state,
            "total_duration": exec_result.total_duration,
            "node_count": len(exec_result.node_logs),
            "node_logs": [
                {"node_id": n.node_id, "node_type": n.node_type,
                 "status": n.status, "error": n.error,
                 "duration": round((n.finished_at or 0) - (n.started_at or 0), 2)}
                for n in exec_result.node_logs
            ],
        }
    except Exception as e:
        import traceback
        return {"success": False, "reason": str(e), "traceback": traceback.format_exc()}


def ai_run(query: str, mode: str = "dry_run") -> Dict[str, Any]:
    """一键编译+执行（外部 AI 最常用的入口）。"""
    rid = uuid.uuid4().hex[:12]
    run = L5Run(rid, query, mode)
    with _lock:
        _runs[rid] = run
    run.start()
    return run.snapshot()


# ----------------------------------------------------------------------------
# API 数据模型（必须在模块级别以被 Pydantic 解析）
# ----------------------------------------------------------------------------
class CompileReq(BaseModel):
    query: str

class RunWorkflowReq(BaseModel):
    workflow: Dict[str, Any]
    mode: str = "dry_run"

class AiRunReq(BaseModel):
    query: str
    mode: str = "dry_run"

# F041: Agent Loop 接口
class AgentRunReq(BaseModel):
    goal: str
    mode: str = "dry_run"
    max_steps: int = 30
    save_template: bool = False
    template_name: Optional[str] = None
    supervised: bool = False           # F042: 后台受控运行（支持人工确认）

class ActReq(BaseModel):
    action_type: str
    params: Dict[str, Any] = {}
    mode: str = "dry_run"

# F043: 流程打包/导入导出（.sbot 单文件）
class BundleExportReq(BaseModel):
    workflow_ids: List[str]
    include_templates: bool = True
    template_names: Optional[List[str]] = None   # 为 None 时打全部模板
    name: Optional[str] = None

class BundleImportReq(BaseModel):
    bundle: str                      # .sbot 字节的 base64
    overwrite: bool = False


# F034: 调试器（后端半）
class DebugStartReq(BaseModel):
    workflow_json: Dict[str, Any]
    mode: str = "dry_run"            # dry_run | real
    start_paused: bool = True        # True=首节点即暂停，等待 step/resume
    # GW2.1: 断点集合（节点 id）+ 单步模式
    breakpoints: List[str] = field(default_factory=list)
    step_mode: bool = False          # True=每个节点后自动暂停


# GW2.1: 引擎执行控制（断点/单步）
class EngineRunReq(BaseModel):
    workflow_json: Dict[str, Any]
    mode: str = "dry_run"
    breakpoints: List[str] = field(default_factory=list)
    step_mode: bool = False


# F044: 多机调度中心（后端半）
class DispatchRegisterReq(BaseModel):
    worker_id: str
    name: str = ""
    capabilities: List[str] = []
    address: str = "local"
    mode: str = "dry_run"            # 该 worker 的执行策略（安全演练/真实）；真实多机中由 worker 自身决定

class DispatchHeartbeatReq(BaseModel):
    worker_id: str

class DispatchUnregisterReq(BaseModel):
    worker_id: str

class DispatchSubmitReq(BaseModel):
    workflow: Dict[str, Any]
    required_capabilities: List[str] = []


# F045: 录制器（后端半）
class RecorderStartReq(BaseModel):
    name: str = ""
    idle_threshold: float = 3.0        # 空闲多少秒折算为 wait 节点

class RecorderEventsReq(BaseModel):
    events: List[Dict[str, Any]]

class RecorderStopReq(BaseModel):
    name: str = ""                     # 停止时可改名
    save: bool = False                 # True=转换后直接存入画布


# ----------------------------------------------------------------------------
# Canvas API 实例（F008 可视化画布）
# ----------------------------------------------------------------------------
from ai_shadowbot.canvas_api import CanvasAPI, flow_to_workflow, workflow_to_flow
from ai_shadowbot.flow_packager import export_bundle, import_bundle  # F043
from ai_shadowbot.scheduler import Scheduler

_canvas_api = CanvasAPI()
_canvas_runs: Dict[str, EmergencyStop] = {}
_canvas_run_devices: Dict[str, str] = {}
_canvas_runs_lock = threading.Lock()
_storage_cleanups: set[str] = set()
_scheduler = Scheduler(_canvas_api)

# 画布 API 静态文件目录
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DIST_DIR = Path(__file__).resolve().parent / "frontend" / "dist"


# ----------------------------------------------------------------------------
# HTTP REST API (FastAPI)
# ----------------------------------------------------------------------------
def build_app():
    from fastapi import FastAPI, HTTPException, Header, Body, Query, WebSocket
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(title="AI 影刀 · L5 Gateway", version="2.0.0")

    def _auth(authorization: str = Header(None)):
        if TOKEN and authorization != f"Bearer {TOKEN}":
            raise HTTPException(status_code=401, detail="unauthorized")

    @app.get("/health")
    def health():
        return {"ok": True, "mode": "http", "port": PORT, "service": "ai-shadowbot-workflow"}

    # GW4.2: 版本端点（唯一版本源 project-spec.json meta.version）
    @app.get("/api/version")
    def version():
        from ai_shadowbot import get_version
        return {"version": get_version(), "name": "ai-shadowbot"}

    # GW4.3: 运行日志查询（最近 200 行）
    @app.get("/api/logs")
    def logs(limit: int = Query(200), authorization: str = Header(None)):
        """返回最近 limit 行运行日志（默认 200，上限 1000）。"""
        _auth(authorization)
        limit = min(max(int(limit), 1), 1000)
        log_path = os.path.normpath(os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..", "data", "logs", "shadowbot.log",
        ))
        lines: List[str] = []
        try:
            if os.path.exists(log_path):
                with open(log_path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
        except OSError:
            lines = []
        return {"log_path": log_path, "lines": lines[-limit:]}

    # ---- 画布 API 端点（F008） ----

    # 根路径 → 返回画布页面
    @app.get("/properties", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/dashboard", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/scheduler", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/logs", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/editor/templates", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/templates", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/variables", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/live", response_class=HTMLResponse, include_in_schema=False)
    @app.get("/", response_class=HTMLResponse)
    def canvas_root():
        # 唯一权威画布：frontend/dist（Vue3 + Vue Flow）。旧 React Flow 单文件回退已清理。
        dist_index = _DIST_DIR / "index.html"
        if dist_index.exists():
            # no-cache：避免浏览器缓存旧构建（每次 npm run build 资源哈希会变）
            return HTMLResponse(
                dist_index.read_text(encoding="utf-8"),
                headers={"Cache-Control": "no-cache"},
            )
        return HTMLResponse("<h1>AI 影刀 · 工作流画布</h1><p>前端未构建，请先 npm run build</p>")

    @app.get("/workbench-background.png", include_in_schema=False)
    def collection_background():
        return FileResponse(Path(__file__).with_name("workbench-background.png"))

    @app.get("/workbench", response_class=HTMLResponse, include_in_schema=False)
    def collection_workbench(brand: str = "爱马仕", embedded: bool = False, data: bool = False):
        from html import escape
        from urllib.parse import quote
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT
        from ai_shadowbot.archive_photos import photo_label

        origin_labels = brand == "带有产地标的"
        if brand not in BRAND_LABELS and not origin_labels:
            raise HTTPException(status_code=404)
        group = WORKBENCH_ROOT / "箱包" / brand
        prefix = "/workbench/images/" + quote(brand) + "/"
        viewer_query = "?preview=true&embedded=true" if embedded else "?preview=true"
        cards = []
        products = []
        folders = (folder for source in BRAND_LABELS for folder in (group / source).glob("*")) if origin_labels else group.glob("*")
        for folder in sorted(folders, key=lambda path: path.name, reverse=True):
            if folder.name.startswith(".") or not folder.is_dir() or (origin_labels and not (folder / "product.json").is_file()):
                continue
            images = sorted(f for f in folder.rglob("*")
                            if f.is_file() and f.name != "01-商品信息.png"
                            and f.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"})
            if not images:
                continue
            try:
                fields = json.loads((folder / "product.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                fields = {}
            order = {name: index for index, name in enumerate(fields.get("photo_order") or [])}
            def image_order(photo):
                label = photo_label(folder, photo)
                section, _, name = label.partition("/")
                return section, order.get(name, len(order)) if section == "03-图文" else 0, label

            images.sort(key=image_order)
            links = []
            files = []
            for photo in images:
                url = prefix + quote(photo.relative_to(group).as_posix())
                relative = photo_label(folder, photo)
                files.append({"url": url, "label": relative})
                label = escape(relative)
                links.append(f'<a href="{url}{viewer_query}">{label}</a>')
            cover_photo = next((photo for photo in images if photo_label(folder, photo).startswith("03-图文/")), images[0])
            cover = prefix + quote(cover_photo.relative_to(group).as_posix())
            title = escape(fields.get("title") or folder.name.partition(" ")[2] or folder.name)
            store = escape(fields.get("store") or "店铺未记录")
            price = fields.get("price")
            products.append({
                "id": folder.name, "title": fields.get("title") or folder.name.partition(" ")[2] or folder.name,
                "store": fields.get("store") or "", "price": price, "cover": cover, "images": files,
                "transmitted": (folder / "luxlist-receipt.json").is_file(),
            })
            price_text = f"¥{escape(str(price))}" if price else "价格未记录"
            cards.append(f'<article><div class="card-meta"><span title="{store}">{store}</span>'
                         f'<strong>{price_text}</strong></div><h3 title="{title}">{title}</h3>' 
                         f'<a href="{cover}{viewer_query}"><img loading="lazy" src="{cover}" alt="商品封面"></a>'
                         f'<details><summary>查看全部图片（{len(images)}）</summary>'
                         f'<div class="links">{"".join(links)}</div></details></article>')
        if data and origin_labels:
            return JSONResponse({"products": products})
        if data:
            from ai_shadowbot.listing_workbench import ListingStore, pricing

            listings = ListingStore(WORKBENCH_ROOT).list(brand, [item["id"] for item in products])
            for item in products:
                item["listing"] = listings[item["id"]]
                item["costing"] = pricing(item["listing"], item["price"])
            return JSONResponse({"products": products})
        content = "".join(cards) or "<p>还没有完成的商品采集。</p>"
        embed_query = "embedded=true&" if embedded else ""
        body_class = "embedded" if embedded else ""
        back_link = '' if embedded else '<a href="/templates">返回控制台</a>'
        links = "".join(
            f'<a href="/workbench?{embed_query}brand={quote(option)}"'
            f'{" aria-current=page" if brand == option else ""}>{escape(option)}</a>'
            for option in BRAND_LABELS
        )
        return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="UTF-8">
        <meta name="viewport" content="width=device-width,initial-scale=1">
        <title>采集工作台</title><style>
        body{{min-height:100vh;box-sizing:border-box;background:linear-gradient(180deg,#0c14285c,#101424e8),url(/workbench-background.png) center/cover fixed;color:#f2f4fc;font:16px system-ui;margin:0;padding:clamp(16px,4vw,40px)}}
        main{{max-width:1080px;margin:auto}} header{{display:flex;justify-content:space-between;align-items:center}}
        body.embedded{{background:transparent;padding:clamp(14px,3vw,26px)}}
        h1{{margin:0;font-size:23px;letter-spacing:.04em}}
        h2{{font-size:14px;color:#d1e1ff;margin:16px 0}}
        main > p{{font:12px Consolas,monospace;color:#a9badb;margin:6px 0 16px}}
        nav{{display:flex;gap:8px}}
        nav a{{text-decoration:none;padding:5px 11px;border:1px solid #a8c7ff40;border-radius:7px;background:#172a50;color:#e5f1ff}}
        nav a[aria-current],nav a:hover{{border-color:#93caff;background:#294a7a}}
        article{{transition:transform .2s,box-shadow .2s}}article:hover{{transform:translateY(-3px);box-shadow:0 10px 28px #0008,0 0 18px #83baff40}}
        a{{color:#b9d7ff}} section{{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,190px),190px));align-items:start;gap:12px}}
        article{{min-width:0;border:1px solid #d4ddff40;border-radius:12px;padding:8px;overflow-wrap:anywhere;background:#11182cde;box-shadow:0 8px 24px #080d2480}}
        .card-meta{{display:flex;justify-content:space-between;align-items:center;gap:7px;margin-bottom:8px;font-size:11px;color:#c4cceb}}
        .card-meta span{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}} .card-meta strong{{white-space:nowrap;color:#ffda99;font-size:14px;letter-spacing:.02em}}
        article h3{{font-size:13px;line-height:1.35;margin:0 0 7px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}}
        article summary{{font-size:12px;margin-top:5px}}
        img{{display:block;width:100%;aspect-ratio:1;object-fit:contain;background:#222;border-radius:6px}}
        .links{{display:grid;gap:6px;margin-top:8px}} summary{{cursor:pointer}}
        </style><body class="{body_class}"><main><header><h1>采集工作台</h1>{back_link}</header>
        <p>D:/采集工作台</p><nav>{links}</nav><h2>箱包 / {escape(brand)}</h2><section id="products">{content}</section></main>
        <script>
        const products = document.querySelector('#products');
        async function refreshProducts() {{
          try {{
            const response = await fetch(location.href, {{cache: 'no-store'}});
            if (!response.ok) return;
            const latest = new DOMParser().parseFromString(await response.text(), 'text/html').querySelector('#products');
            if (!latest || latest.innerHTML === products.innerHTML) return;
            const expanded = new Set([...products.querySelectorAll('details[open]')]
              .map(detail => detail.closest('article').querySelector('img').getAttribute('src')));
            for (const detail of latest.querySelectorAll('details')) {{
              detail.open = expanded.has(detail.closest('article').querySelector('img').getAttribute('src'));
            }}
            products.replaceChildren(...latest.childNodes);
          }} catch {{
            // Keep the last results visible during a temporary disconnection.
          }}
        }}
        setInterval(refreshProducts, 4000);
        </script></html>""", headers={"Cache-Control": "no-store"})

    def listing_target(brand: str, product: str):
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT
        from ai_shadowbot.archive_photos import PHOTO_EXTENSIONS, PHOTO_SECTIONS, photo_label

        if brand not in BRAND_LABELS or not product or product.startswith(".") or any(c in product for c in "/\\:"):
            raise HTTPException(status_code=400, detail="商品路径无效")
        group = WORKBENCH_ROOT.resolve() / "箱包" / brand
        folder = group / product
        if folder.resolve() != folder or not folder.is_dir():
            raise HTTPException(status_code=404, detail="商品不存在")
        candidates = [*folder.iterdir(), *(photo for section in PHOTO_SECTIONS for photo in (folder / section).glob("*"))]
        photos = {}
        for photo in candidates:
            if photo.is_file() and photo.suffix.lower() in PHOTO_EXTENSIONS and photo.resolve() == photo:
                label = photo_label(folder, photo)
                if label.partition("/")[0] in PHOTO_SECTIONS:
                    photos[label] = photo
        try:
            metadata = json.loads((folder / "product.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            metadata = {}
        return folder, photos, metadata

    @app.post("/api/workbench/transmit/{brand}/{product}")
    def transmit_workbench_product(brand: str, product: str, body: Dict[str, Any] = Body(...)):
        from ai_shadowbot.miner_ingest import IngestError, upload

        folder, photos, metadata = listing_target(brand, product)
        try:
            return upload(folder, brand, metadata, photos, body.get("contact"))
        except IngestError as error:
            raise HTTPException(status_code=error.status, detail=str(error)) from None
        except OSError:
            raise HTTPException(status_code=409, detail="无法读取图片或保存回执，请检查商品目录后重试") from None

    @app.post("/api/workbench/listing/{brand}/{product}")
    def workbench_listing(brand: str, product: str, body: Dict[str, Any] = Body(...)):
        import csv
        import io
        import zipfile
        from ai_shadowbot.listing_workbench import ATTRIBUTES, FIELDS, STATUSES, ListingStore, review
        from ai_shadowbot.market_collector import WORKBENCH_ROOT

        _, photos, metadata = listing_target(brand, product)
        store = ListingStore(WORKBENCH_ROOT)
        listing = store.list(brand, [product])[product]
        draft = body.get("fields")
        mode = body.get("mode", "review")
        if not isinstance(draft, dict) or mode not in {"review", "save", "export"}:
            raise HTTPException(status_code=400, detail="审核请求无效")
        fields = {key: draft[key] for key in FIELDS if key in draft}
        order = fields.get("photo_order", [])
        if not isinstance(order, list) or len(order) > 100 or any(not isinstance(name, str) for name in order):
            raise HTTPException(status_code=400, detail="图片顺序无效")
        if any(not isinstance(value, (str, int, float, bool, type(None)))
               for key, value in fields.items() if key != "photo_order"):
            raise HTTPException(status_code=400, detail="字段格式无效")
        fields["photos_verified"] = draft.get("photos_verified") is True
        fields["status"] = fields.get("status") if fields.get("status") in STATUSES else "草稿"
        record = {**listing, **fields}
        report = review(brand, record, photos, metadata.get("price"), store.other_titles(brand, product))
        if mode == "review":
            return {"listing": record, "report": report}
        if mode == "export" and report["errors"]:
            raise HTTPException(status_code=422, detail=report["errors"])
        if body.get("revision") != listing["revision"]:
            raise HTTPException(status_code=409, detail="商品已被其他操作修改，请关闭后重新打开")
        if mode == "save":
            saved = store.save(brand, product, fields, listing["revision"])
            if saved is None:
                raise HTTPException(status_code=409, detail="商品已被修改，请重新打开")
            return {"listing": saved, "report": report}
        output = io.BytesIO()
        csv_buffer = io.StringIO(newline="")
        writer = csv.writer(csv_buffer)
        def cell(value):
            text = str(value if value is not None else "")
            return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text

        writer.writerow(["SKU", "Title", "Brand", *ATTRIBUTES, "Price USD", "Condition", "Account", "Batch", "Images"])
        names = [f"images/{i:02d}{photos[name].suffix}" for i, name in enumerate(order, 1)]
        writer.writerow([cell(value) for value in [record["sku"], record["title"], brand,
                         *(record.get(name) for name in ATTRIBUTES), int(float(record["price_usd"])),
                         record["condition"], record["account"], record["batch"], "|".join(names)]])
        try:
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.writestr("listing-review.csv", csv_buffer.getvalue().encode("utf-8-sig"))
                for name, filename in zip(order, names):
                    archive.write(photos[name], filename)
        except OSError:
            raise HTTPException(status_code=409, detail="图片文件发生变化，请重新预检")
        fields["status"] = "已导出"
        if store.save(brand, product, fields, listing["revision"]) is None:
            raise HTTPException(status_code=409, detail="商品已被修改，请重新打开")
        return Response(output.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{record["sku"]}-review.zip"'})

    @app.post("/api/workbench/delete-products")
    def delete_workbench_products(body: Dict[str, Any] = Body(...)):
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT

        brand, ids = body.get("brand"), body.get("ids")
        if (not isinstance(brand, str) or brand not in BRAND_LABELS
                or not isinstance(ids, list) or not ids or len(ids) > 50
                or any(not isinstance(item, str) for item in ids)):
            raise HTTPException(status_code=400, detail="请选择有效的商品")
        root = WORKBENCH_ROOT.resolve()
        group = root / "箱包" / brand
        if group.resolve() != group or group.is_junction():
            raise HTTPException(status_code=400, detail="商品组路径无效")
        targets = []
        for item in dict.fromkeys(ids):
            if not item or item.startswith(".") or any(c in item for c in "/\\:"):
                raise HTTPException(status_code=400, detail="商品文件夹无效")
            folder = group / item
            if folder.resolve() != folder or folder.is_junction() or not folder.is_dir():
                raise HTTPException(status_code=400, detail="商品文件夹不存在或路径无效")
            targets.append(folder)
        deleted, failed = [], []
        for folder in targets:
            try:
                trash = root / ".回收站" / brand
                trash.mkdir(parents=True, exist_ok=True)
                if trash.resolve() != trash or (trash / folder.name).exists():
                    raise OSError("回收站路径无效或已有同名商品")
                folder.rename(trash / folder.name)
                deleted.append(folder.name)
            except OSError:
                failed.append(folder.name)
        return {"deleted": deleted, "failed": failed}

    @app.get("/api/workbench/trash/{brand}")
    def workbench_trash(brand: str):
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT
        if brand not in BRAND_LABELS:
            raise HTTPException(status_code=404, detail="品牌不存在")
        trash = WORKBENCH_ROOT.resolve() / ".回收站" / brand
        if trash.resolve() != trash:
            raise HTTPException(status_code=400, detail="回收站路径无效")
        return {"items": sorted((item.name for item in trash.iterdir() if item.is_dir()), reverse=True)
                         if trash.is_dir() else []}

    @app.post("/api/workbench/restore-product")
    def restore_workbench_product(body: Dict[str, Any] = Body(...)):
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT
        brand, item = body.get("brand"), body.get("id")
        if (not isinstance(brand, str) or brand not in BRAND_LABELS or not isinstance(item, str)
                or not item or item.startswith(".") or any(c in item for c in "/\\:")):
            raise HTTPException(status_code=400, detail="商品路径无效")
        root = WORKBENCH_ROOT.resolve()
        source = root / ".回收站" / brand / item
        destination = root / "箱包" / brand / item
        if source.resolve() != source or destination.resolve() != destination or not source.is_dir():
            raise HTTPException(status_code=404, detail="回收站商品不存在")
        if destination.exists():
            raise HTTPException(status_code=409, detail="商品目录已存在")
        source.rename(destination)
        return {"success": True}

    @app.post("/api/workbench/trash-photo/{brand}")
    def trash_workbench_photo(brand: str, body: Dict[str, Any] = Body(...)):
        from ai_shadowbot.archive_photos import PHOTO_EXTENSIONS, PHOTO_SECTIONS
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT

        origin = brand == "带有产地标的"
        relative = body.get("relative")
        if (brand not in BRAND_LABELS and not origin) or not isinstance(relative, str):
            raise HTTPException(status_code=400, detail="图片路径无效")
        parts = relative.split("/")
        if any(not part or part.startswith(".") or any(c in part for c in (chr(92), ":", chr(0))) for part in parts):
            raise HTTPException(status_code=400, detail="图片路径无效")
        if origin and parts[0] not in BRAND_LABELS:
            raise HTTPException(status_code=400, detail="图片归类无效")
        item_path = parts[1:] if origin else parts
        if len(item_path) not in (2, 3) or (len(item_path) == 3 and item_path[1] not in PHOTO_SECTIONS):
            raise HTTPException(status_code=400, detail="图片路径无效")
        root = WORKBENCH_ROOT.resolve()
        photo = root / "箱包" / brand / Path(*parts)
        if photo.suffix.lower() not in PHOTO_EXTENSIONS or photo.resolve() != photo or not photo.is_file():
            raise HTTPException(status_code=404, detail="图片已移除或不存在")
        destination = root / ".回收站-图片" / uuid.uuid4().hex / brand / Path(*parts)
        if destination.resolve() != destination:
            raise HTTPException(status_code=409, detail="图片回收目录无效")
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            photo.rename(destination)
        except OSError:
            raise HTTPException(status_code=409, detail="图片暂时无法移动，请重试") from None
        return {"moved": True}

    @app.get("/workbench/images/{brand}/{relative:path}", include_in_schema=False)
    def collection_image(brand: str, relative: str, preview: bool = False, embedded: bool = False):
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT
        from ai_shadowbot.archive_photos import PHOTO_SECTIONS

        if brand not in BRAND_LABELS and brand != "带有产地标的":
            raise HTTPException(status_code=404)
        group = (WORKBENCH_ROOT / "箱包" / brand).resolve()
        photo = (group / relative).resolve()
        parts = Path(relative).parts
        if not photo.is_file() and len(parts) == 3 and parts[1] in PHOTO_SECTIONS:
            photo = (group / parts[0] / f"{parts[1]}-{parts[2]}").resolve()
        if (not photo.is_relative_to(group) or not photo.is_file()
                or photo.relative_to(group).parts[0].startswith(".")
                or photo.suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp"}):
            raise HTTPException(status_code=404)
        if preview:
            from html import escape
            from urllib.parse import quote

            source = "/workbench/images/" + quote(brand) + "/" + quote(photo.relative_to(group).as_posix())
            back = "/workbench?brand=" + quote(brand) + ("&amp;embedded=true" if embedded else "")
            title = escape(photo.relative_to(group).parts[0])
            return HTMLResponse(f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
            <meta name="viewport" content="width=device-width,initial-scale=1"><title>图片详情</title>
            <style>
            *{{box-sizing:border-box}}body{{margin:0;min-height:100vh;color:#f5f6fc;font:15px system-ui;
            background:linear-gradient(180deg,#0b142858,#0b1026db),url(/workbench-background.png) center/cover fixed}}
            header{{position:sticky;top:0;display:flex;align-items:center;gap:16px;padding:12px clamp(12px,4vw,48px);
            background:#10172bdf;border-bottom:1px solid #e0e6ff35;backdrop-filter:blur(14px);z-index:1}}
            header a{{color:#fff;text-decoration:none;border:1px solid #dbe5ff55;border-radius:9px;padding:8px 12px;flex:none}}
            h1{{font-size:14px;font-weight:500;margin:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
            figure{{margin:18px auto;padding:10px;width:fit-content;max-width:calc(100% - 24px);
            background:#141c34bc;border:1px solid #dbe5ff45;border-radius:14px;box-shadow:0 18px 50px #0407178f}}
            img{{display:block;max-width:100%;width:auto;height:auto;border-radius:6px}}
            </style><header><a href="{back}">← 返回工作台</a><h1>{title}</h1></header>
            <figure><img src="{source}" alt="采集图片"></figure></html>""")
        return FileResponse(photo)

    # 新版构建产物（Vue3+Vue Flow）：JS/CSS 资源
    if _DIST_DIR.exists():
        dist_assets = _DIST_DIR / "assets"
        if dist_assets.exists():
            app.mount("/assets", StaticFiles(directory=str(dist_assets)), name="dist-assets")

    # 静态文件服务（旧 React Flow 单文件回退 + 依赖）
    if _STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    # 列出工作流
    @app.get("/api/workflows")
    def list_workflows():
        return _canvas_api.list_workflows()

    # 创建工作流
    @app.post("/api/workflows")
    def create_workflow(body: Dict[str, Any] = Body(...)):
        wf_id = _canvas_api.create_workflow(body)
        return {"id": wf_id, "success": True}

    # 获取工作流详情
    @app.get("/api/workflows/{wf_id}")
    def get_workflow(wf_id: str):
        wf = _canvas_api.get_workflow(wf_id)
        if wf is None:
            raise HTTPException(status_code=404, detail="workflow not found")
        return wf

    # 更新工作流
    @app.put("/api/workflows/{wf_id}")
    def update_workflow(wf_id: str, body: Dict[str, Any] = Body(...)):
        ok = _canvas_api.update_workflow(wf_id, body)
        if not ok:
            raise HTTPException(status_code=404, detail="workflow not found")
        return {"success": True}

    # 删除工作流
    @app.delete("/api/workflows/{wf_id}")
    def delete_workflow(wf_id: str):
        ok = _canvas_api.delete_workflow(wf_id)
        if not ok:
            raise HTTPException(status_code=404, detail="workflow not found")
        return {"success": True}

    # 执行工作流
    @app.post("/api/workflows/{wf_id}/execute")
    def execute_workflow(
        wf_id: str, mode: str = Query("dry_run"), count: Optional[int] = Query(None, ge=0),
        resume_market: bool = False,
        today_only: bool = False,
    ):
        emergency = EmergencyStop()
        workflow = _canvas_api.get_workflow(wf_id)
        if workflow is None:
            raise HTTPException(status_code=404, detail="workflow not found")
        device = ""
        if mode == "real":
            flow = json.loads(workflow.get("flow_json") or "{}")
            device = next((str(params.get("device") or "").strip()
                           for node in flow.get("nodes", [])
                           for params in [node.get("data", {}).get("params", {})]
                           if params.get("atomic_action") == "adb_collect_market"), "")
        with _canvas_runs_lock:
            if device in _storage_cleanups:
                raise HTTPException(status_code=409, detail="这台手机正在清理采集图片")
            if device and device in _canvas_run_devices.values():
                raise HTTPException(status_code=409, detail="这台手机正在采集其他品牌")
            if wf_id in _canvas_runs:
                raise HTTPException(status_code=409, detail="该工作流正在运行")
            _canvas_runs[wf_id] = emergency
            if device:
                _canvas_run_devices[wf_id] = device
        try:
            result = _canvas_api.execute_workflow(wf_id, mode=mode, emergency=emergency, collection_count=count, resume_market=resume_market, today_only=today_only)
            if result is None:
                raise HTTPException(status_code=404, detail="workflow not found")
            return result
        finally:
            with _canvas_runs_lock:
                del _canvas_runs[wf_id]
                _canvas_run_devices.pop(wf_id, None)

    @app.get("/api/workbench/devices")
    def collection_devices():
        import shutil
        import subprocess
        from datetime import datetime as local_time
        from ai_shadowbot.market_collector import BRAND_LABELS, WORKBENCH_ROOT

        sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android/Sdk/platform-tools/adb.exe"
        adb = str(sdk) if sdk.is_file() else shutil.which("adb")
        if not adb:
            raise HTTPException(status_code=503, detail="ADB 不可用")
        try:
            result = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=4, check=True)
        except (OSError, subprocess.SubprocessError):
            raise HTTPException(status_code=503, detail="无法读取手机状态")
        online = [words[0] for line in result.stdout.splitlines()
                  if len(words := line.split()) >= 2 and words[1] == "device"]
        today = local_time.now().strftime("%Y%m%d-")
        count = sum(1 for brand in BRAND_LABELS for folder in
                    (WORKBENCH_ROOT / "箱包" / brand).glob(today + "*") if folder.is_dir())
        return {"online": online, "today": count}

    @app.get("/api/workbench/devices/{serial}/storage")
    def collection_storage(serial: str):
        import re
        import subprocess
        from ai_shadowbot.phone_storage import storage_bytes

        if not re.fullmatch(r"[a-zA-Z0-9._:-]{1,80}", serial):
            raise HTTPException(status_code=400, detail="设备序列号无效")
        try:
            return storage_bytes(serial)
        except (OSError, RuntimeError, ValueError, IndexError, subprocess.SubprocessError):
            raise HTTPException(status_code=503, detail="暂时无法读取手机存储") from None

    @app.post("/api/workbench/devices/{serial}/clean-archived")
    def clean_device_archive(serial: str):
        import re
        import subprocess
        from ai_shadowbot.market_collector import MarketCollector, WORKBENCH_ROOT
        from ai_shadowbot.phone_storage import clean_archived_photos

        if not re.fullmatch(r"[a-zA-Z0-9._:-]{1,80}", serial):
            raise HTTPException(status_code=400, detail="设备序列号无效")
        with _canvas_runs_lock:
            if serial in _canvas_run_devices.values() or serial in _storage_cleanups:
                raise HTTPException(status_code=409, detail="请等该设备采集或清理结束后再试")
            _storage_cleanups.add(serial)
        try:
            return clean_archived_photos(MarketCollector(serial, WORKBENCH_ROOT), WORKBENCH_ROOT)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            raise HTTPException(status_code=503, detail="清理中断，请检查手机连接后重试") from None
        finally:
            with _canvas_runs_lock:
                _storage_cleanups.discard(serial)

    @app.get("/api/workflow-runs/active")
    async def active_workflow_runs():
        with _canvas_runs_lock:
            return {
                "ids": list(_canvas_runs),
                "today_only_supported": True,
                "progress": {
                    wf_id: {"step": step, "completed": completed}
                    for wf_id, emergency in _canvas_runs.items()
                    for step, completed in [emergency.progress]
                },
            }

    @app.post("/api/workflows/{wf_id}/stop")
    async def stop_workflow(wf_id: str):
        with _canvas_runs_lock:
            emergency = _canvas_runs.get(wf_id)
            if emergency is not None:
                emergency.trigger()
        return {"stopping": emergency is not None}

    # 执行历史
    @app.get("/api/workflows/{wf_id}/runs")
    def get_execution_runs(wf_id: str):
        return _canvas_api.get_execution_runs(wf_id)

    # AI 编译 → Flow
    @app.post("/api/compile-to-flow")
    def compile_to_flow(body: Dict[str, Any] = Body(...)):
        query = body.get("query", "")
        return _canvas_api.compile_to_flow(query)

    # GW1.1 自然语言 → 画布流程可视化
    @app.post("/api/canvas/from-nl")
    def canvas_from_nl(body: Dict[str, Any] = Body(...)):
        goal = body.get("goal", "")
        return _canvas_api.from_nl_to_flow(goal)

    # GW1.4 执行后 AI 摘要
    @app.post("/api/canvas/execution-summary")
    def execution_summary(body: Dict[str, Any] = Body(...)):
        from ai_shadowbot.planner import execution_summary as _gen_summary
        workflow_id = body.get("workflow_id", "")
        execution_id = body.get("execution_id", "")
        detail = _canvas_api.get_execution_detail(execution_id) if execution_id else None
        node_logs = (detail or {}).get("node_logs", [])
        total_duration = (detail or {}).get("result", {}).get("total_duration")
        return _gen_summary(
            node_logs, workflow_id=workflow_id,
            execution_id=execution_id, total_duration=total_duration,
        )

    # 调色板
    @app.get("/api/palette")
    def get_palette():
        return _canvas_api.get_palette()

    # Flow 校验
    @app.post("/api/flow/validate")
    def validate_flow(body: Dict[str, Any] = Body(...)):
        return _canvas_api.validate_flow(body)

    # GW2.2: 执行中会话与实时变量（轮询）
    @app.get("/api/executions/live")
    def get_live_executions(authorization: str = Header(None)):
        """返回所有执行中/暂停中的会话及其实时变量。

        聚合：
          - F034 调试会话（_DEBUG_SESSIONS，含 variables）
          - L5 运行（_runs，status=executing）
        """
        _auth(authorization)
        sessions = []
        for did in _DEBUG_SESSIONS.list_ids():
            sess = _DEBUG_SESSIONS.get(did)
            if sess is None:
                continue
            st = sess.state()
            if st["status"] in ("completed", "aborted", "failed"):
                continue
            sessions.append({
                "kind": "debug", "id": did,
                "status": st["status"],
                "current_node_id": st.get("current_node_id"),
                "variables": st.get("variables", {}),
                "step_count": st.get("step_count", 0),
            })
        with _lock:
            runs = [
                {
                    "kind": "l5", "id": rid,
                    "status": r.status, "query": r.query[:80],
                    "variables": {},
                }
                for rid, r in list(_runs.items())
                if getattr(r, "status", "") == "executing"
            ]
        return {"executions": sessions + runs}

    # 执行进度（轮询）
    @app.get("/api/execution/{run_id}")
    def get_execution_progress(run_id: str):
        progress = _canvas_api.get_execution_progress(run_id)
        if progress is None:
            raise HTTPException(status_code=404, detail="run not found")
        return progress

    # ---- Phase 3: 调度器路由 ----

    # 列出触发器
    @app.get("/api/scheduler/triggers")
    def list_triggers(workflow_id: str = Query(None)):
        return _canvas_api.list_triggers(workflow_id)

    # 创建触发器
    @app.post("/api/scheduler/triggers")
    def create_trigger(body: Dict[str, Any] = Body(...)):
        tid = _scheduler.add_trigger(body)
        return {"id": tid, "success": True}

    # 更新触发器
    @app.put("/api/scheduler/triggers/{tid}")
    def update_trigger(tid: str, body: Dict[str, Any] = Body(...)):
        ok = _canvas_api.update_trigger(tid, body)
        if not ok:
            raise HTTPException(status_code=404, detail="trigger not found")
        _scheduler._load_active_triggers()
        return {"success": True}

    # GW3.2: 全局热键触发器（注册/注销）
    @app.post("/api/triggers/hotkey")
    def register_hotkey(body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """注册全局热键：{hotkey: "ctrl+shift+a", workflow_id: "wf_xxx"}"""
        _auth(authorization)
        hotkey = body.get("hotkey", "")
        workflow_id = body.get("workflow_id", "")
        if not hotkey or not workflow_id:
            raise HTTPException(status_code=400, detail="hotkey 与 workflow_id 必填")
        try:
            result = _get_hotkey_trigger().register(hotkey, workflow_id)
        except RuntimeError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return result

    @app.delete("/api/triggers/hotkey")
    def unregister_hotkey(body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """注销全局热键：{hotkey: "ctrl+shift+a"}"""
        _auth(authorization)
        hotkey = body.get("hotkey", "")
        ok = _get_hotkey_trigger().unregister(hotkey)
        return {"ok": ok}

    @app.get("/api/triggers/hotkey")
    def list_hotkeys(authorization: str = Header(None)):
        """列出已注册热键。"""
        _auth(authorization)
        return {"hotkeys": _get_hotkey_trigger().list_registered()}

    # GW3.3: Webhook 触发器（注册 + 触发）
    @app.post("/api/triggers/webhook/register")
    def register_webhook(body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """为工作流注册 webhook：{workflow_id} → {token, expires_at}"""
        _auth(authorization)
        workflow_id = body.get("workflow_id", "")
        if not workflow_id:
            raise HTTPException(status_code=400, detail="workflow_id 必填")
        ttl = int(body.get("ttl_hours", 24))
        return _get_webhook_trigger().register(workflow_id, ttl_hours=ttl)

    @app.post("/api/triggers/webhook/{token}")
    def fire_webhook(token: str, body: Dict[str, Any] = Body(default=None)):
        """外部 POST 触发：任意来源 POST 到该 token 即执行绑定 workflow。

        无需鉴权（token 即密钥），用于外部系统集成。
        """
        result = _get_webhook_trigger().trigger(token)
        if not result.get("ok"):
            raise HTTPException(status_code=403, detail=result.get("error", "拒绝触发"))
        return result

    @app.delete("/api/triggers/webhook/{token}")
    def revoke_webhook(token: str, authorization: str = Header(None)):
        """撤销 webhook token。"""
        _auth(authorization)
        ok = _get_webhook_trigger().revoke(token)
        return {"ok": ok}

    # 删除触发器
    @app.delete("/api/scheduler/triggers/{tid}")
    def delete_trigger(tid: str):
        ok = _scheduler.remove_trigger(tid)
        if not ok:
            raise HTTPException(status_code=404, detail="trigger not found")
        return {"success": True}

    # 切换触发器
    @app.post("/api/scheduler/triggers/{tid}/toggle")
    def toggle_trigger(tid: str):
        new_state = _scheduler.toggle_trigger(tid)
        if new_state is None:
            raise HTTPException(status_code=404, detail="trigger not found")
        return {"enabled": new_state, "success": True}

    # 调度器状态
    @app.get("/api/scheduler/status")
    def scheduler_status():
        return _scheduler.status()

    # ---- Phase 3: 日志路由 ----

    # 执行详情（含节点日志）
    @app.get("/api/execution/{run_id}/detail")
    def execution_detail(run_id: str):
        detail = _canvas_api.get_execution_detail(run_id)
        if detail is None:
            raise HTTPException(status_code=404, detail="run not found")
        return detail

    # 节点日志
    @app.get("/api/execution/{run_id}/nodes")
    def execution_nodes(run_id: str):
        return _canvas_api.get_node_logs(run_id)

    # 节点截图
    @app.get("/api/execution/{run_id}/screenshot/{node_id}")
    def execution_screenshot(run_id: str, node_id: str):
        b64 = _canvas_api.get_node_screenshot(run_id, node_id)
        if b64 is None:
            raise HTTPException(status_code=404, detail="screenshot not found")
        return {"screenshot_b64": b64}

    # 扩展执行历史（含 summary）
    @app.get("/api/workflows/{wf_id}/runs-extended")
    def get_runs_extended(wf_id: str, limit: int = Query(50)):
        return _canvas_api.get_execution_runs_extended(wf_id, limit)

    # ---- Phase 3: 模板路由 ----

    # 模板列表
    @app.get("/api/templates")
    def list_templates(
        category: str = Query(None),
        search: str = Query(None),
    ):
        return _canvas_api.list_templates(category, search)

    # 模板详情
    @app.get("/api/templates/{tid}")
    def get_template(tid: str):
        tmpl = _canvas_api.get_template(tid)
        if tmpl is None:
            raise HTTPException(status_code=404, detail="template not found")
        return tmpl

    # 从模板创建工作流
    @app.post("/api/workflows/from-template/{tid}")
    def create_from_template(tid: str, body: Dict[str, Any] = Body(...)):
        name = body.get("name")
        wf_id = _canvas_api.create_from_template(tid, name)
        if wf_id is None:
            raise HTTPException(status_code=404, detail="template not found")
        return {"id": wf_id, "success": True}

    # 当前工作流另存为模板
    @app.post("/api/workflows/{wf_id}/save-template")
    def save_as_template(wf_id: str, body: Dict[str, Any] = Body(...)):
        tid = _canvas_api.save_as_template(wf_id, body)
        if tid is None:
            raise HTTPException(status_code=404, detail="workflow not found")
        return {"id": tid, "success": True}

    # 增加模板使用计数
    @app.post("/api/templates/{tid}/usage")
    def increment_usage(tid: str):
        ok = _canvas_api.increment_template_usage(tid)
        if not ok:
            raise HTTPException(status_code=404, detail="template not found")
        return {"success": True}

    # ---- F021 导入/导出 ----
    @app.get("/api/workflows/{wf_id}/export")
    def export_workflow(wf_id: str):
        data = _canvas_api.export_workflow(wf_id)
        if data is None:
            raise HTTPException(status_code=404, detail="workflow not found")
        return data

    @app.post("/api/workflows/import")
    def import_workflow(body: Dict[str, Any] = Body(...)):
        wf_id = _canvas_api.import_workflow(body)
        if wf_id is None:
            raise HTTPException(status_code=400, detail="导入失败")
        return {"id": wf_id, "success": True}

    # ---- F043 流程打包/导入导出（.sbot 单文件） ----
    @app.post("/api/bundles/export")
    def export_bundle_endpoint(body: BundleExportReq = Body(...)):
        """把若干工作流 + 模板打包成 .sbot（ZIP）下载。"""
        blob = export_bundle(
            _canvas_api,
            body.workflow_ids,
            template_market=get_template_market(),
            include_templates=body.include_templates,
            template_names=body.template_names,
            name=body.name,
        )
        fname = f"{(body.name or 'shadowbot-bundle').replace(' ', '_')}.sbot"
        return Response(
            content=blob,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f"attachment; filename={fname}"},
        )

    @app.post("/api/bundles/import")
    def import_bundle_endpoint(body: BundleImportReq = Body(...)):
        """从 base64 编码的 .sbot 导入工作流 + 模板。"""
        try:
            raw = base64.b64decode(body.bundle)
        except Exception:
            raise HTTPException(status_code=400, detail="bundle 不是合法 base64")
        try:
            result = import_bundle(
                raw,
                canvas_api=_canvas_api,
                template_market=get_template_market(),
                overwrite=body.overwrite,
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"归档解析失败：{e}")
        return result.to_dict()

    # ------------------------------------------------------------------
    # F044: 多机调度中心（后端半）—— 注册表 + 心跳 + 派发
    # ------------------------------------------------------------------
    def _dispatch_worker_executor(mode: str):
        """构造 worker 的执行器：默认用 run_workflow（安全演练），测试可 monkeypatch
        _LOCAL_WORKER_EXECUTOR 为 fake。"""
        def _run(wf: Dict[str, Any]) -> Dict[str, Any]:
            fn = _LOCAL_WORKER_EXECUTOR or run_workflow
            return fn(wf, mode=mode)
        return _run

    @app.post("/api/dispatch/register")
    def dispatch_register(body: DispatchRegisterReq = Body(...), authorization: str = Header(None)):
        """一台工作机握手注册（或重连覆盖）。"""
        _auth(authorization)
        if not body.worker_id:
            raise HTTPException(status_code=400, detail="worker_id 不能为空")
        worker = WorkerAgent(
            id=body.worker_id,
            name=body.name or body.worker_id,
            capabilities=list(body.capabilities),
            address=body.address,
            executor_fn=_dispatch_worker_executor(body.mode),
        )
        _DISPATCH_CENTER.register(worker)
        return {"ok": True, "worker_id": body.worker_id, "status": "idle"}

    @app.post("/api/dispatch/heartbeat")
    def dispatch_heartbeat(body: DispatchHeartbeatReq = Body(...), authorization: str = Header(None)):
        """工作机心跳。"""
        _auth(authorization)
        ok = _DISPATCH_CENTER.heartbeat(body.worker_id)
        if not ok:
            raise HTTPException(status_code=404, detail="worker 不存在")
        return {"ok": True}

    @app.post("/api/dispatch/unregister")
    def dispatch_unregister(body: DispatchUnregisterReq = Body(...), authorization: str = Header(None)):
        """工作机注销。"""
        _auth(authorization)
        ok = _DISPATCH_CENTER.unregister(body.worker_id)
        return {"ok": ok}

    @app.get("/api/dispatch/workers")
    def dispatch_list_workers(authorization: str = Header(None)):
        """列出所有已注册工作机（状态/能力/心跳）。"""
        _auth(authorization)
        return {"workers": _DISPATCH_CENTER.list_workers()}

    @app.post("/api/dispatch/submit")
    def dispatch_submit(body: DispatchSubmitReq = Body(...), authorization: str = Header(None)):
        """提交工作流，调度中心自动挑 idle+online 的 worker 派发。"""
        _auth(authorization)
        if not body.workflow:
            raise HTTPException(status_code=400, detail="workflow 不能为空")
        job = _DISPATCH_CENTER.submit(body.workflow, required_capabilities=body.required_capabilities)
        if job.status == "no_worker":
            raise HTTPException(status_code=409, detail="当前无可用工作机")
        return job.to_dict()

    @app.get("/api/dispatch/jobs/{job_id}")
    def dispatch_get_job(job_id: str, authorization: str = Header(None)):
        """查询某次派发任务的状态/结果。"""
        _auth(authorization)
        job = _DISPATCH_CENTER.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        return job

    # ------------------------------------------------------------------
    # F045: 录制器（后端半）—— 事件序列 → 节点图
    # ------------------------------------------------------------------
    @app.post("/api/recorder/start")
    def recorder_start(body: RecorderStartReq = Body(...), authorization: str = Header(None)):
        """开启一个录制会话（服务端事件缓冲区）。"""
        _auth(authorization)
        try:
            sess = _RECORDER_MANAGER.start(name=body.name,
                                           idle_threshold=body.idle_threshold)
        except RecorderError as e:
            raise HTTPException(status_code=429, detail=str(e))
        return {"ok": True, "session_id": sess.id, "status": sess.status}

    @app.get("/api/recorder/sessions")
    def recorder_sessions(authorization: str = Header(None)):
        """列出所有录制会话。"""
        _auth(authorization)
        return {"sessions": _RECORDER_MANAGER.list()}

    @app.post("/api/recorder/{sid}/events")
    def recorder_push_events(sid: str, body: RecorderEventsReq = Body(...),
                             authorization: str = Header(None)):
        """向录制会话推送一批事件（前端/桌面录制端周期性调用）。"""
        _auth(authorization)
        sess = _RECORDER_MANAGER.get(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="录制会话不存在")
        try:
            accepted, overflow = sess.add_events(body.events)
        except RecorderError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True, "accepted": accepted, "overflow": overflow,
                "event_count": sess.snapshot()["event_count"]}

    @app.get("/api/recorder/{sid}")
    def recorder_get(sid: str, authorization: str = Header(None)):
        """查询录制会话状态。"""
        _auth(authorization)
        sess = _RECORDER_MANAGER.get(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="录制会话不存在")
        return sess.snapshot()

    @app.post("/api/recorder/{sid}/stop")
    def recorder_stop(sid: str, body: RecorderStopReq = Body(default=RecorderStopReq()),
                      authorization: str = Header(None)):
        """停止录制并转换为工作流 DAG；save=true 时直接存入画布。"""
        _auth(authorization)
        sess = _RECORDER_MANAGER.get(sid)
        if sess is None:
            raise HTTPException(status_code=404, detail="录制会话不存在")
        try:
            result = sess.stop(name=body.name)
        except Exception as e:
            raise HTTPException(status_code=422, detail=f"转换失败: {e}")
        wf_dict = result.workflow.to_dict()
        resp: Dict[str, Any] = {
            "ok": True,
            "workflow": wf_dict,
            "node_count": result.node_count,
            "accepted_events": result.accepted,
            "skipped_events": result.skipped,
        }
        if body.save:
            flow = workflow_to_flow(result.workflow)
            wf_id = _canvas_api.create_workflow({
                "name": result.workflow.name,
                "description": result.workflow.description,
                "compiled_from": "recorder",
                "flow": flow,
            })
            resp["saved_workflow_id"] = wf_id
        return resp

    @app.delete("/api/recorder/{sid}")
    def recorder_discard(sid: str, authorization: str = Header(None)):
        """丢弃录制会话（不生成工作流）。"""
        _auth(authorization)
        ok = _RECORDER_MANAGER.discard(sid)
        if not ok:
            raise HTTPException(status_code=404, detail="录制会话不存在")
        return {"ok": True}

    # ------------------------------------------------------------------
    # F034: 调试器（后端半）—— 受控执行会话
    # ------------------------------------------------------------------
    @app.post("/api/debug/start")
    def debug_start(body: DebugStartReq = Body(...), authorization: str = Header(None)):
        """启动一次受控调试会话（默认首节点暂停）。返回 debug_id 与初始状态。"""
        _auth(authorization)
        try:
            engine = _make_debug_engine(body.workflow_json, body.mode)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        from ai_shadowbot.workflow import Workflow, Node
        wf = Workflow.from_dict(body.workflow_json) if hasattr(Workflow, "from_dict") \
            else Workflow(id=body.workflow_json.get("id", "wf_debug"),
                          nodes=[Node(**n) for n in body.workflow_json.get("nodes", [])])
        debug_id = uuid.uuid4().hex[:12]
        sess = _DEBUG_SESSIONS.create(
            debug_id, wf, lambda: _make_debug_engine(body.workflow_json, body.mode),
            mode=body.mode, start_paused=body.start_paused,
            breakpoints=body.breakpoints, step_mode=body.step_mode,
        )
        sess.start()
        return {"debug_id": debug_id, "status": sess.state()["status"]}

    @app.get("/api/debug/{debug_id}")
    def debug_get(debug_id: str, authorization: str = Header(None)):
        _auth(authorization)
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="调试会话不存在")
        return sess.state()

    @app.post("/api/debug/{debug_id}/step")
    def debug_step(debug_id: str, authorization: str = Header(None)):
        _auth(authorization)
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="调试会话不存在")
        prev = sess.state()["step_count"]
        sess.step()
        # 等待引擎真正前进到下一暂停点（或结束）再返回状态，避免竞态
        if not sess.controller.is_finished():
            sess.wait_for_parked(timeout=5.0, min_step_count=prev + 1)
        return sess.state()

    @app.post("/api/debug/{debug_id}/resume")
    def debug_resume(debug_id: str, authorization: str = Header(None)):
        _auth(authorization)
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="调试会话不存在")
        sess.resume()
        if not sess.controller.is_finished():
            sess.wait_for_parked(timeout=10.0)
        return sess.state()

    @app.post("/api/debug/{debug_id}/pause")
    def debug_pause(debug_id: str, authorization: str = Header(None)):
        _auth(authorization)
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="调试会话不存在")
        sess.pause()
        return sess.state()

    @app.post("/api/debug/{debug_id}/abort")
    def debug_abort(debug_id: str, authorization: str = Header(None)):
        _auth(authorization)
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="调试会话不存在")
        sess.abort()
        if not sess.controller.is_finished():
            sess.wait_for_parked(timeout=5.0)
        return sess.state()

    # ------------------------------------------------------------------
    # GW2.1: 引擎断点/单步执行（对标影刀调试态）
    # ------------------------------------------------------------------
    @app.post("/api/engine/run")
    def engine_run(body: EngineRunReq = Body(...), authorization: str = Header(None)):
        """带断点/单步的受控执行：breakpoints 命中的节点自动暂停。

        返回 debug_id + 初始状态；暂停后前端轮询 GET /api/debug/{debug_id}，
        用 /api/engine/resume 继续。
        """
        _auth(authorization)
        from ai_shadowbot.workflow import Workflow
        try:
            engine = _make_debug_engine(body.workflow_json, body.mode)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        wf = Workflow.from_dict(body.workflow_json) if hasattr(Workflow, "from_dict") \
            else Workflow(id=body.workflow_json.get("id", "wf_run"),
                          nodes=[Node(**n) for n in body.workflow_json.get("nodes", [])])
        debug_id = uuid.uuid4().hex[:12]
        sess = _DEBUG_SESSIONS.create(
            debug_id, wf, lambda: _make_debug_engine(body.workflow_json, body.mode),
            mode=body.mode,
            start_paused=False,
            breakpoints=body.breakpoints,
            step_mode=body.step_mode,
        )
        sess.start()
        # 若首个节点即命中（断点/单步），等待停稳再返回
        sess.wait_for_parked(timeout=5.0)
        st = sess.state()
        st["debug_id"] = debug_id
        return st

    @app.post("/api/engine/resume")
    def engine_resume(body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """继续执行已暂停的受控会话（断点/单步模式下 resume）。"""
        _auth(authorization)
        debug_id = body.get("debug_id", "")
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="调试会话不存在")
        sess.resume()
        sess.wait_for_parked(timeout=10.0)
        return sess.state()

    @app.websocket("/api/debug/{debug_id}/ws")
    async def ws_debug(ws: WebSocket, debug_id: str):
        await ws.accept()
        sess = _DEBUG_SESSIONS.get(debug_id)
        if sess is None:
            await ws.send_json({"type": "error", "reason": "调试会话不存在"})
            await ws.close()
            return

        import asyncio
        loop = asyncio.get_event_loop()
        queue: "asyncio.Queue" = asyncio.Queue()

        def _on_state(state: Dict[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, state)
            except Exception:
                pass

        sess.controller.subscribe(_on_state)
        # 发送初始状态
        try:
            await ws.send_json({"type": "state", "state": sess.state()})
        except Exception:
            return

        terminal = ("completed", "aborted", "failed")

        async def _pump() -> None:
            while True:
                state = await queue.get()
                try:
                    await ws.send_json({"type": "state", "state": state})
                except Exception:
                    return
                if state.get("status") in terminal:
                    break

        async def _cmd() -> None:
            while True:
                try:
                    msg = await ws.receive_json()
                except Exception:
                    return
                cmd = (msg or {}).get("cmd")
                if cmd == "step":
                    sess.step()
                elif cmd == "resume":
                    sess.resume()
                elif cmd == "pause":
                    sess.pause()
                elif cmd == "abort":
                    sess.abort()
                # 其余指令忽略

        try:
            await asyncio.gather(_pump(), _cmd())
        except Exception:
            pass
        finally:
            try:
                await ws.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 启动调度器
    # ------------------------------------------------------------------
    _scheduler.start()

    # ---- 原有 L5 端点 ----

    @app.post("/l5/compile")
    def compile_endpoint(body: CompileReq = Body(...), authorization: str = Header(None)):
        _auth(authorization)
        return compile_workflow(body.query)

    @app.post("/l5/run-workflow")
    def run_workflow_endpoint(body: RunWorkflowReq = Body(...), authorization: str = Header(None)):
        _auth(authorization)
        return run_workflow(body.workflow, body.mode)

    @app.post("/l5/ai-run")
    def ai_run_endpoint(body: AiRunReq = Body(...), authorization: str = Header(None)):
        """一键 AI 运行：编译 + 执行，外部 AI 的单一入口。"""
        _auth(authorization)
        return ai_run(body.query, body.mode)

    @app.get("/l5/list")
    def lst(authorization: str = Header(None)):
        _auth(authorization)
        with _lock:
            return [r.snapshot() for r in _runs.values()]

    @app.get("/l5/{rid}/status")
    def status(rid: str, authorization: str = Header(None)):
        _auth(authorization)
        with _lock:
            run = _runs.get(rid)
        if not run:
            raise HTTPException(status_code=404, detail="run not found")
        return run.snapshot()

    # ---- Phase 3: L5 调度/日志/模板端点 ----

    @app.post("/l5/schedule")
    def l5_schedule(body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """外部 AI 设置定时触发。"""
        _auth(authorization)
        tid = _scheduler.add_trigger(body)
        return {"id": tid, "success": True, "status": _scheduler.status()}

    @app.get("/l5/logs/{workflow_id}")
    def l5_logs(workflow_id: str, limit: int = Query(10), authorization: str = Header(None)):
        """外部 AI 查询工作流执行日志。"""
        _auth(authorization)
        return _canvas_api.get_execution_runs_extended(workflow_id, limit)

    @app.get("/l5/templates")
    def l5_templates(category: str = Query(None), authorization: str = Header(None)):
        """外部 AI 查询模板列表。"""
        _auth(authorization)
        return _canvas_api.list_templates(category)

    @app.post("/l5/templates/{tid}/use")
    def l5_use_template(tid: str, body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """外部 AI 使用模板创建工作流。"""
        _auth(authorization)
        name = body.get("name")
        wf_id = _canvas_api.create_from_template(tid, name)
        if wf_id is None:
            raise HTTPException(status_code=404, detail="template not found")
        return {"id": wf_id, "success": True}

    # ---- F041: Agent Loop 接口（目标驱动自主操控 + 自愈 + 模板固化） ----

    @app.post("/l5/agent-run")
    def agent_run_endpoint(body: AgentRunReq = Body(...), authorization: str = Header(None)):
        """用自然语言目标驱动 Agent Loop（规划→逐步执行→自愈→固化模板）。
        save_template=True 时把成功路径沉淀为可复用模板；mode='dry_run'(默认安全)或'real'。
        supervised=True 时后台受控运行（支持人工确认），立即返回 run_id，再用
        /l5/runs/{id} 轮询状态、/l5/confirmations 处理待确认项。
        """
        _auth(authorization)
        if body.supervised:
            tm = get_template_market() if body.save_template else None
            name = body.template_name or (body.goal[:40] if body.save_template else None)
            run = _supervised_agent_run(
                body.goal, body.mode, _CONFIRM_HUB,
                max_steps=body.max_steps,
                template_market=tm, template_name=name,
            )
            with _lock:
                _SUPERVISED_RUNS[run.run_id] = run
            return {"run_id": run.run_id, "status": "running", "supervised": True}

        tm = get_template_market() if body.save_template else None
        name = body.template_name or (body.goal[:40] if body.save_template else None)
        return _agent_run(
            body.goal, body.mode,
            max_steps=body.max_steps,
            template_market=tm, template_name=name,
        )

    # ---- F042: 人机协作（后端半） ----

    @app.websocket("/l5/ws/agent-run")
    async def ws_agent_run(ws: WebSocket):
        """WebSocket 实时观测通道：客户端先发 {"goal": "...", "mode": "dry_run"}，
        服务端逐步推送 {"type":"step", ...}（每步观测+执行结果），结束推 {"type":"done", ...}。
        即"AI 操作实时直播到前端"的后端半。
        """
        await ws.accept()
        try:
            msg = await ws.receive_json()
        except Exception:
            await ws.send_json({"type": "error", "reason": "需要 JSON {goal, mode}"})
            await ws.close()
            return
        goal = (msg or {}).get("goal", "")
        mode = (msg or {}).get("mode", "dry_run")
        if not goal:
            await ws.send_json({"type": "error", "reason": "goal 不能为空"})
            await ws.close()
            return

        def _on_step(obs, record):
            steps.append(record)

        steps: list = []
        result = _agent_run(goal, mode, on_step=_on_step)
        for rec in steps:
            await ws.send_json({
                "type": "step",
                "step": rec.get("step"),
                "phase": rec.get("phase"),
                "action": rec.get("action"),
                "status": rec.get("status"),
            })
        await ws.send_json({
            "type": "done",
            "success": result["success"],
            "steps": result["steps"],
            "reason": result["reason"],
        })
        await ws.close()

    @app.get("/l5/runs/{run_id}")
    def get_run_status(run_id: str, authorization: str = Header(None)):
        """查询后台受控运行的状态（含历史与待确认 id）。"""
        _auth(authorization)
        run = _SUPERVISED_RUNS.get(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return run.to_dict()

    @app.get("/l5/confirmations")
    def list_confirmations(authorization: str = Header(None)):
        """列出待人工确认的高危动作。"""
        _auth(authorization)
        return _CONFIRM_HUB.pending()

    @app.post("/l5/confirmations/{cid}")
    def resolve_confirmation(cid: str, body: Dict[str, Any] = Body(...), authorization: str = Header(None)):
        """决议一条待确认：{"approve": true} 批准继续 / {"approve": false} 拒绝终止。"""
        _auth(authorization)
        approve = bool(body.get("approve", False))
        ok = _CONFIRM_HUB.resolve(cid, approve)
        if not ok:
            raise HTTPException(status_code=404, detail="确认项不存在或已决议")
        return {"id": cid, "approved": approve, "success": True}

    @app.get("/l5/observe")
    def observe_endpoint(mode: str = Query("dry_run"), authorization: str = Header(None)):
        """取当前屏幕观测（截图 base64 + UIA 树），供外部 AI 做下一步决策。"""
        _auth(authorization)
        return _observe_state(mode)

    @app.post("/l5/act")
    def act_endpoint(body: ActReq = Body(...), authorization: str = Header(None)):
        """执行单个原子动作（带护栏）。BLOCK/CONFIRM 动作被拦截并返回 blocked=True。"""
        _auth(authorization)
        return _act(body.action_type, body.params, body.mode)

    return app


# ----------------------------------------------------------------------------
# MCP server (stdio)
# ----------------------------------------------------------------------------
def build_mcp(port: Optional[int] = None):
    from mcp.server.fastmcp import FastMCP

    # port 为 None 时使用 FastMCP 默认端口（mcp 模式 stdio 不占端口）；
    # both 模式传入 MCP_PORT，使 MCP 在独立端口暴露（streamable-http）
    mcp_kwargs: Dict[str, Any] = {"name": "ai-shadowbot-l5"}
    if port is not None:
        mcp_kwargs["host"] = "127.0.0.1"
        mcp_kwargs["port"] = port
    mcp = FastMCP(**mcp_kwargs)

    @mcp.tool()
    def compile_workflow_tool(query: str) -> str:
        """编译自然语言需求为工作流 DAG（节点图），返回结构化工作流 JSON。"""
        return json.dumps(compile_workflow(query), ensure_ascii=False)

    @mcp.tool()
    def run_workflow_tool(workflow_json: str) -> str:
        """执行一个工作流 DAG（JSON 字符串），dry_run 模式下安全演练。"""
        try:
            wf = json.loads(workflow_json)
        except json.JSONDecodeError as e:
            return json.dumps({"success": False, "reason": f"JSON 解析失败: {e}"}, ensure_ascii=False)
        return json.dumps(run_workflow(wf), ensure_ascii=False)

    @mcp.tool()
    def ai_run_tool(query: str, mode: str = "dry_run") -> str:
        """【推荐】一键 AI 运行：用自然语言描述需求，自动编译工作流并执行。mode='dry_run'（默认安全演练，不真动电脑）或 'real'（真执行）。"""
        return json.dumps(ai_run(query, mode), ensure_ascii=False)

    @mcp.tool()
    def schedule_workflow(workflow_id: str, cron_expr: str) -> str:
        """为指定工作流设置定时触发。workflow_id：工作流ID，cron_expr：cron表达式(如 '*/5 * * * *' 每5分钟)。"""
        data = {
            "workflow_id": workflow_id,
            "type": "cron",
            "config": {"cron": cron_expr},
            "enabled": True,
        }
        tid = _scheduler.add_trigger(data)
        return json.dumps({"id": tid, "success": True, "status": _scheduler.status()}, ensure_ascii=False)

    @mcp.tool()
    def get_execution_logs(workflow_id: str, limit: int = 10) -> str:
        """查询工作流的执行日志。workflow_id：工作流ID，limit：返回条数（默认10）。"""
        logs = _canvas_api.get_execution_runs_extended(workflow_id, limit)
        return json.dumps(logs, ensure_ascii=False, default=str)

    @mcp.tool()
    def list_templates(category: str = "") -> str:
        """列出可用模板。category：分类筛选（办公/网页/系统等，空=全部）。"""
        cat = category if category else None
        templates = _canvas_api.list_templates(cat)
        return json.dumps(templates, ensure_ascii=False, default=str)

    @mcp.tool()
    def use_template(template_id: str, name: str = "") -> str:
        """使用模板创建新工作流。template_id：模板ID，name：可选的新工作流名称。"""
        wf_name = name if name else None
        wf_id = _canvas_api.create_from_template(template_id, wf_name)
        if wf_id is None:
            return json.dumps({"success": False, "reason": "template not found"}, ensure_ascii=False)
        return json.dumps({"id": wf_id, "success": True}, ensure_ascii=False)

    # ---- F041: Agent Loop 接口 ----

    @mcp.tool()
    def agent_run_tool(goal: str, mode: str = "dry_run", save_template: bool = False,
                       template_name: str = "") -> str:
        """【Agent Loop】用自然语言目标驱动 AI 自主操控闭环（规划→执行→自愈→固化模板）。
        mode='dry_run'(默认安全演练，不真动电脑) 或 'real'(真执行，受护栏约束)。
        save_template=True 时把成功路径沉淀为可复用模板；template_name 指定模板名。"""
        tm = get_template_market() if save_template else None
        name = template_name or (goal[:40] if save_template else None)
        return json.dumps(
            _agent_run(goal, mode, template_market=tm, template_name=name),
            ensure_ascii=False, default=str,
        )

    @mcp.tool()
    def observe_tool(mode: str = "dry_run") -> str:
        """获取当前屏幕观测（截图 base64 + UIA 无障碍树），供外部 AI 做下一步决策。"""
        return json.dumps(_observe_state(mode), ensure_ascii=False, default=str)

    @mcp.tool()
    def act_tool(action_type: str, params: Dict[str, Any] = {}, mode: str = "dry_run") -> str:
        """执行单个原子动作（带护栏）。action_type：动作类型；params：参数字典；
        mode='dry_run'(默认安全演练) 或 'real'。BLOCK/CONFIRM 动作被拦截并返回 blocked=True。"""
        return json.dumps(_act(action_type, params, mode), ensure_ascii=False, default=str)

    return mcp


# ----------------------------------------------------------------------------
# CLI 入口
# ----------------------------------------------------------------------------
def main():
    global PORT, TOKEN
    import argparse
    ap = argparse.ArgumentParser(description="AI 版影刀 · L5 跨 AI 触发网关")
    ap.add_argument("--mode", choices=["http", "mcp", "both"], default="http",
                    help="运行模式：http=仅HTTP API(--port)；mcp=仅MCP stdio；both=HTTP(--port) + MCP(streamable-http, 独立端口 8794)")
    ap.add_argument("--port", type=int, default=PORT, help="HTTP 端口（默认 8792）")
    ap.add_argument("--token", default=TOKEN, help="Bearer Token 鉴权")
    args = ap.parse_args()

    PORT = args.port
    TOKEN = args.token

    print(f"[l5] AI 版影刀 L5 网关启动 | mode={args.mode} port={PORT}", flush=True)

    if args.mode in ("http", "both"):
        import uvicorn
        app = build_app()
        if args.mode == "both":
            # HTTP 在后台线程（--port），MCP 在独立端口 MCP_PORT（8794）通过 streamable-http 暴露，
            # 两者端口分离，避免二次 bind 冲突；stdio 不占端口，故 both 模式改走网络传输供外部 AI 接入。
            t = threading.Thread(
                target=lambda: uvicorn.run(app, host="127.0.0.1", port=PORT,
                                           log_level="info"),
                daemon=True,
            )
            t.start()
            print(f"[l5] HTTP API 已启动 http://127.0.0.1:{PORT}  (后台线程)", flush=True)
            mcp = build_mcp(port=MCP_PORT)
            print(f"[l5] MCP server 已启动 http://127.0.0.1:{MCP_PORT}/mcp  (streamable-http)", flush=True)
            mcp.run(transport="streamable-http")
        else:
            uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")

    elif args.mode == "mcp":
        mcp = build_mcp()
        print("[l5] MCP stdio server 启动", flush=True)
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

