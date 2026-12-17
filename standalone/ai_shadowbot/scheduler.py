"""定时调度器（Phase 3 / F009）—— 后台线程驱动，支持 cron/interval 触发。

架构：
  Scheduler 后台线程定时检查数据库中的触发器记录，到期时调用
  CanvasAPI.execute_workflow() 执行关联工作流（仍过 guardrails.check()）。

设计文档：docs/phase3-design.md §2
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 简化 cron 解析器（零外部依赖）
# ---------------------------------------------------------------------------

def _parse_cron_minute(expr: str) -> List[int]:
    """解析 cron 表达式的前 5 位（仅分钟级，格式 */5 * * * * 或 * 或 N,M 或 N-M）。

    Args:
        expr: 标准 cron 表达式 "分 时 日 月 周"

    Returns:
        匹配的分钟列表 [0, 5, 10, ...]
    """
    parts = expr.strip().split()
    minute_part = parts[0] if parts else "*"

    if minute_part == "*":
        return list(range(60))

    # */N
    if minute_part.startswith("*/"):
        try:
            step = int(minute_part[2:])
            return list(range(0, 60, step))
        except ValueError:
            return list(range(60))

    # N-M
    if "-" in minute_part:
        try:
            parts_range = minute_part.split("-")
            start = int(parts_range[0])
            end = int(parts_range[1])
            return list(range(start, min(end + 1, 60)))
        except ValueError:
            return list(range(60))

    # N,M,...
    if "," in minute_part:
        try:
            return [int(x) for x in minute_part.split(",") if 0 <= int(x) < 60]
        except ValueError:
            return list(range(60))

    # 单个数字
    try:
        val = int(minute_part)
        return [val] if 0 <= val < 60 else list(range(60))
    except ValueError:
        return list(range(60))


def _should_run_at(cron_expr: str, now: datetime) -> bool:
    """检查当前分钟是否匹配 cron 表达式。

    Args:
        cron_expr: cron 表达式 "分 时 日 月 周"
        now: 当前时间

    Returns:
        是否应该执行
    """
    minutes = _parse_cron_minute(cron_expr)
    return now.minute in minutes


def _compute_next_run(cron_expr: str, from_time: Optional[datetime] = None) -> Optional[str]:
    """计算下一次执行时间。

    Args:
        cron_expr: cron 表达式
        from_time: 起始时间（默认当前时间）

    Returns:
        ISO 格式时间字符串，或 None（无法计算）
    """
    now = from_time or datetime.now()
    for offset in range(60):
        check_time = now + timedelta(minutes=offset)
        if _should_run_at(cron_expr, check_time):
            return check_time.isoformat(timespec="seconds")
    return None


# ---------------------------------------------------------------------------
# Scheduler 类
# ---------------------------------------------------------------------------

class Scheduler:
    """后台调度器 —— 从数据库加载触发器，按 cron/interval 定时执行工作流。

    用法:
        scheduler = Scheduler(canvas_api)
        scheduler.start()
        # ... 运行中 ...
        scheduler.stop()
    """

    def __init__(self, canvas_api: "CanvasAPI", check_interval: int = 30):
        self.canvas_api = canvas_api
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.RLock()
        self._active_triggers: Dict[str, Dict[str, Any]] = {}
        self._check_interval = check_interval  # 检查间隔（秒）
        # GW3.1: 文件触发器快照（trigger_id -> {path: (mtime, size)}）
        self._fs_snapshots: Dict[str, Dict[str, tuple]] = {}

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self):
        """启动调度器后台线程。"""
        if self._running:
            logger.warning("[scheduler] 调度器已在运行")
            return
        self._running = True
        self._load_active_triggers()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="scheduler")
        self._thread.start()
        logger.info(f"[scheduler] 调度器已启动 | 活动触发器: {len(self._active_triggers)}")

    def stop(self):
        """停止调度器。"""
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        logger.info("[scheduler] 调度器已停止")

    def status(self) -> Dict[str, Any]:
        """获取调度器状态。"""
        with self._lock:
            return {
                "running": self._running,
                "active_triggers": len(self._active_triggers),
                "triggers": [
                    {
                        "id": tid,
                        "workflow_id": t.get("workflow_id", ""),
                        "type": t.get("type", ""),
                        "enabled": t.get("enabled", False),
                        "next_run": t.get("next_run"),
                    }
                    for tid, t in self._active_triggers.items()
                ],
            }

    # ------------------------------------------------------------------
    # 触发器管理
    # ------------------------------------------------------------------

    def add_trigger(self, trigger_data: Dict[str, Any]) -> str:
        """添加一个触发器（写入 DB 并激活）。"""
        tid = self.canvas_api.create_trigger(trigger_data)
        # 计算下次执行时间
        self._update_next_run(tid)
        # 重新加载活动触发器
        self._load_active_triggers()
        return tid

    def remove_trigger(self, trigger_id: str) -> bool:
        """删除触发器。"""
        ok = self.canvas_api.delete_trigger(trigger_id)
        if ok:
            with self._lock:
                self._active_triggers.pop(trigger_id, None)
        return ok

    def toggle_trigger(self, trigger_id: str) -> Optional[bool]:
        """切换触发器启用/禁用状态。"""
        new_state = self.canvas_api.toggle_trigger(trigger_id)
        if new_state is not None:
            self._load_active_triggers()
        return new_state

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _load_active_triggers(self):
        """从数据库加载已启用的触发器。"""
        with self._lock:
            triggers = self.canvas_api.list_triggers()
            self._active_triggers = {}
            for t in triggers:
                if t.get("enabled"):
                    tid = t["id"]
                    self._active_triggers[tid] = dict(t)
                    # 确保 next_run 存在
                    if not t.get("next_run"):
                        self._update_next_run(tid)

    def _update_next_run(self, trigger_id: str):
        """计算并更新触发器的下次执行时间（仅当当前无 next_run 时）。"""
        with self._lock:
            t = self._active_triggers.get(trigger_id)
            if t is None:
                return
            # 如果已有 next_run 且不为空，保留
            if t.get("next_run"):
                return
            typ = t.get("type", "")
            config = t.get("config", {})
            if isinstance(config, str):
                try:
                    config = json.loads(config)
                except (json.JSONDecodeError, TypeError):
                    config = {}
            next_run = None
            if typ == "cron":
                cron_expr = config.get("cron", "")
                if cron_expr:
                    next_run = _compute_next_run(cron_expr)
            elif typ == "interval":
                seconds = int(config.get("seconds", 300))
                next_run = (datetime.now() + timedelta(seconds=seconds)).isoformat(timespec="seconds")
            if next_run:
                t["next_run"] = next_run
                self.canvas_api.update_trigger(trigger_id, {"next_run": next_run})

    # ------------------------------------------------------------------
    # GW3.1: 文件系统触发器（config: path/pattern/action）
    # ------------------------------------------------------------------

    def _check_fs_trigger(self, tid: str, t: Dict[str, Any]) -> bool:
        """检查文件系统触发器：目录快照 diff，发生变化即触发。

        config:
          path: 监听目录（必填）
          pattern: 文件名通配（如 "*.csv"，可选，默认 *）
          action: "created" | "modified" | "deleted"（可选，默认 created）
          events: 需要捕获的事件子集（可选 list）

        返回 True 表示应触发。首次轮询仅建快照不触发。
        """
        try:
            config = t.get("config", {})
            if isinstance(config, str):
                config = json.loads(config)
        except (json.JSONDecodeError, TypeError):
            config = {}
        path = str(config.get("path", "")).strip()
        if not path or not os.path.isdir(path):
            return False
        pattern = str(config.get("pattern", "*"))
        action = str(config.get("action", "created"))

        snap = self._fs_snapshot(path, pattern)
        prev = self._fs_snapshots.get(tid)
        self._fs_snapshots[tid] = snap

        if prev is None:
            return False  # 首次建快照

        # 变化检测
        created = [p for p in snap if p not in prev]
        deleted = [p for p in prev if p not in snap]
        modified = [
            p for p in snap
            if p in prev and prev[p] != snap[p]
        ]
        if action == "created" and created:
            return True
        if action == "modified" and modified:
            return True
        if action == "deleted" and deleted:
            return True
        # 任意变化（action 为空或 any）
        if action in ("any", "") and (created or modified or deleted):
            return True
        return False

    def _fs_snapshot(self, path: str, pattern: str) -> Dict[str, tuple]:
        """采集目录快照：{相对路径: (mtime_ns, size)}。"""
        snap: Dict[str, tuple] = {}
        try:
            for root, _dirs, files in os.walk(path):
                for fname in files:
                    if pattern != "*" and not fnmatch.fnmatch(fname, pattern):
                        continue
                    full = os.path.join(root, fname)
                    try:
                        st = os.stat(full)
                        rel = os.path.relpath(full, path)
                        snap[rel] = (st.st_mtime_ns, st.st_size)
                    except OSError:
                        continue
        except OSError:
            pass
        return snap

    def _run_loop(self):
        """调度器主循环——每 30 秒检查一次。"""
        while self._running:
            try:
                self._check_triggers()
            except Exception as e:
                logger.error(f"[scheduler] 检查异常: {e}")
            time.sleep(self._check_interval)

    def _check_triggers(self):
        """检查并触发到期的定时任务。"""
        now = datetime.now()
        now_iso = now.isoformat(timespec="seconds")

        with self._lock:
            triggered_ids = []
            for tid, t in list(self._active_triggers.items()):
                if t.get("type") == "file":
                    # GW3.1: 文件触发器——比对目录快照
                    if self._check_fs_trigger(tid, t):
                        triggered_ids.append(tid)
                    continue
                next_run = t.get("next_run")
                if next_run and next_run <= now_iso:
                    triggered_ids.append(tid)

        for tid in triggered_ids:
            with self._lock:
                t = self._active_triggers.get(tid)
                if t is None:
                    continue
                workflow_id = t.get("workflow_id", "")
                typ = t.get("type", "")
                config = t.get("config", {})
                if isinstance(config, str):
                    try:
                        config = json.loads(config)
                    except (json.JSONDecodeError, TypeError):
                        config = {}
            if not workflow_id:
                continue

            logger.info(f"[scheduler] 触发工作流 {workflow_id} (触发器 {tid})")
            try:
                self._execute_workflow(workflow_id)
                # 更新 last_run
                self.canvas_api.update_trigger(tid, {
                    "last_run": now_iso,
                })
                # 清除 next_run 以便重新计算下次执行时间
                with self._lock:
                    if tid in self._active_triggers:
                        del self._active_triggers[tid]["next_run"]
                self._update_next_run(tid)
            except Exception as e:
                logger.error(f"[scheduler] 执行失败: {e}")

    def _execute_workflow(self, workflow_id: str):
        """触发工作流执行（通过 Engine，仍过 guardrails.check()）。

        Args:
            workflow_id: 工作流 ID
        """
        # 复用 canvas_api 的 execute_workflow 方法（已集成 guardrails）
        result = self.canvas_api.execute_workflow(workflow_id, mode="real")
        if result is None:
            logger.warning(f"[scheduler] 工作流 {workflow_id} 不存在")
        elif "error" in result:
            logger.error(f"[scheduler] 工作流 {workflow_id} 执行错误: {result['error']}")
        else:
            logger.info(f"[scheduler] 工作流 {workflow_id} 执行完成: run_id={result.get('run_id')}")


# ---------------------------------------------------------------------------
# GW3.3 Webhook 触发器（WebhookTrigger）
# ---------------------------------------------------------------------------

class WebhookTrigger:
    """Webhook 触发器：注册时生成随机 token，外部 POST 该 token 即触发 workflow。

    - token 随机生成（secrets.token_urlsafe）
    - 幂等：同一 token 重复注册复用
    - token 过期：注册时记录 expires_at（默认 24h），过期后触发拒绝
    - 配置存于 DB triggers 表（type=webhook, config={"token":..., "expires_at":...}）
    """

    TOKEN_TTL_HOURS = 24

    def __init__(self, canvas_api: "CanvasAPI"):
        self.canvas_api = canvas_api
        self._lock = threading.RLock()
        self._registry: Dict[str, Dict[str, Any]] = {}  # token -> {workflow_id, expires_at}

    # ------------------------------------------------------------------
    # 注册
    # ------------------------------------------------------------------

    def register(self, workflow_id: str, ttl_hours: int = TOKEN_TTL_HOURS) -> Dict[str, Any]:
        """为工作流注册 webhook，返回 token 与过期时间。

        幂等：若该 workflow 已有有效 webhook，复用 token。
        """
        import secrets
        with self._lock:
            # 幂等：查已有有效 webhook
            for token, info in list(self._registry.items()):
                if info["workflow_id"] == workflow_id and self._is_valid(token):
                    return {"ok": True, "token": token, "workflow_id": workflow_id,
                            "expires_at": info["expires_at"], "note": "已存在，复用"}

            token = secrets.token_urlsafe(16)
            expires_at = (
                datetime.now() + timedelta(hours=ttl_hours)
            ).isoformat(timespec="seconds")
            self._registry[token] = {
                "workflow_id": workflow_id,
                "expires_at": expires_at,
            }
            # 落库（便于持久化/查询）
            try:
                existing = self.canvas_api.list_triggers(workflow_id)
                if not any(t.get("type") == "webhook" for t in existing):
                    self.canvas_api.create_trigger({
                        "workflow_id": workflow_id,
                        "type": "webhook",
                        "config": {"token": token, "expires_at": expires_at},
                        "enabled": True,
                    })
                else:
                    # 更新既有 webhook 触发器 config
                    for t in existing:
                        if t.get("type") == "webhook":
                            self.canvas_api.update_trigger(
                                t["id"], {"config": {"token": token, "expires_at": expires_at}}
                            )
                            break
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[webhook] 落库失败（不影响内存注册）: {e}")
            return {"ok": True, "token": token, "workflow_id": workflow_id,
                    "expires_at": expires_at}

    # ------------------------------------------------------------------
    # 触发
    # ------------------------------------------------------------------

    def trigger(self, token: str) -> Dict[str, Any]:
        """外部 POST 调用：校验 token 后执行绑定 workflow。

        返回 {"ok": True, "run_id": ...}；token 无效/过期返回错误 dict。
        """
        with self._lock:
            info = self._registry.get(token)
            if info is None:
                # 尝试从 DB 加载（进程重启后恢复）
                self._load_from_db(token)
                info = self._registry.get(token)
            if info is None:
                return {"ok": False, "error": "无效的 token"}
            if not self._is_valid(token):
                return {"ok": False, "error": "token 已过期"}
            workflow_id = info["workflow_id"]

        try:
            result = self.canvas_api.execute_workflow(workflow_id, mode="real")
        except Exception as e:  # noqa: BLE001
            logger.error(f"[webhook] 执行失败: {e}")
            return {"ok": False, "error": f"执行失败: {e}"}
        if result is None:
            return {"ok": False, "error": "工作流不存在"}
        if "error" in result:
            return {"ok": False, "error": result["error"]}
        return {"ok": True, "run_id": result.get("run_id"),
                "workflow_id": workflow_id}

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _is_valid(self, token: str) -> bool:
        info = self._registry.get(token)
        if info is None:
            return False
        expires_at = info.get("expires_at")
        if not expires_at:
            return True
        try:
            exp = datetime.fromisoformat(expires_at)
        except ValueError:
            return True
        return datetime.now() < exp

    def _load_from_db(self, token: str):
        """进程重启后从 DB 恢复 token → workflow 映射。"""
        try:
            for t in self.canvas_api.list_triggers():
                if t.get("type") != "webhook":
                    continue
                cfg = t.get("config", {})
                if isinstance(cfg, str):
                    try:
                        cfg = json.loads(cfg)
                    except (json.JSONDecodeError, TypeError):
                        cfg = {}
                if cfg.get("token") == token:
                    self._registry[token] = {
                        "workflow_id": t["workflow_id"],
                        "expires_at": cfg.get("expires_at", ""),
                    }
                    return
        except Exception:  # noqa: BLE001
            pass

    def revoke(self, token: str) -> bool:
        """撤销 webhook token（内存 + DB 记录一并清除）。"""
        with self._lock:
            existed = token in self._registry
            self._registry.pop(token, None)
            # 删除 DB 中对应的 webhook 触发器记录，防止进程重启后从 DB 恢复
            try:
                for t in self.canvas_api.list_triggers():
                    if t.get("type") != "webhook":
                        continue
                    cfg = t.get("config", {})
                    if isinstance(cfg, str):
                        try:
                            cfg = json.loads(cfg)
                        except (json.JSONDecodeError, TypeError):
                            cfg = {}
                    if cfg.get("token") == token:
                        self.canvas_api.delete_trigger(t["id"])
                        existed = True
            except Exception:  # noqa: BLE001
                pass
            return existed


# ---------------------------------------------------------------------------
# GW3.2 全局热键触发器（HotkeyTrigger）
# ---------------------------------------------------------------------------

class HotkeyTrigger:
    """注册全局热键，按下时触发指定 workflow 执行。

    用法:
        ht = HotkeyTrigger(canvas_api)
        ht.register("ctrl+shift+a", workflow_id)
        ht.unregister("ctrl+shift+a")

    Windows 下依赖 `keyboard` 库（lazy import）；未安装时 register 返回清晰错误。
    """

    def __init__(self, canvas_api: "CanvasAPI"):
        self.canvas_api = canvas_api
        self._lock = threading.RLock()
        self._handlers: Dict[str, Any] = {}  # hotkey -> hook 对象
        self._keyboard = None

    def _load_keyboard(self):
        """lazy import keyboard；缺失抛清晰 RuntimeError。"""
        if self._keyboard is not None:
            return self._keyboard
        try:
            import keyboard  # type: ignore
        except ImportError:
            raise RuntimeError(
                "未安装 keyboard 库：请执行 pip install keyboard 以启用全局热键触发器"
            )
        self._keyboard = keyboard
        return keyboard

    def register(self, hotkey: str, workflow_id: str) -> Dict[str, Any]:
        """注册全局热键。

        Args:
            hotkey: 组合键，如 "ctrl+shift+a"
            workflow_id: 按下时执行的工作流

        Returns:
            {"ok": True, "hotkey": ..., "workflow_id": ...}

        Raises:
            RuntimeError: keyboard 未安装或热键非法
        """
        hotkey = hotkey.strip().lower()
        if not hotkey:
            raise ValueError("热键不能为空")
        with self._lock:
            if hotkey in self._handlers:
                return {"ok": True, "hotkey": hotkey, "workflow_id": workflow_id,
                        "note": "已存在，复用"}
            kb = self._load_keyboard()

            def _on_hotkey(workflow_id: str = workflow_id):
                try:
                    logger.info(f"[hotkey] 热键 {hotkey} 触发工作流 {workflow_id}")
                    self.canvas_api.execute_workflow(workflow_id, mode="real")
                except Exception as e:  # noqa: BLE001
                    logger.error(f"[hotkey] 执行失败: {e}")

            hook = kb.add_hotkey(hotkey, _on_hotkey)
            self._handlers[hotkey] = hook
            return {"ok": True, "hotkey": hotkey, "workflow_id": workflow_id}

    def unregister(self, hotkey: str) -> bool:
        """注销全局热键。"""
        hotkey = hotkey.strip().lower()
        with self._lock:
            hook = self._handlers.pop(hotkey, None)
            if hook is None:
                return False
            try:
                if self._keyboard is not None:
                    self._keyboard.remove_hotkey(hook)
            except Exception:  # noqa: BLE001
                pass
            return True

    def list_registered(self) -> List[str]:
        """列出已注册的热键。"""
        with self._lock:
            return list(self._handlers.keys())

    def close(self):
        """注销全部热键。"""
        with self._lock:
            for hotkey in list(self._handlers.keys()):
                self.unregister(hotkey)
