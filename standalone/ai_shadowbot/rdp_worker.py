"""远程桌面节点 worker（F041）：Windows RDP 连接（mstsc.exe）。

设计铁律（与 F016/F017/F019/F036 一致）：
- **dry_run**：返回确定性 mock 结果，绝不拉起 mstsc。
- **真实模式**：以 subprocess 拉起 mstsc.exe（Windows 环境）；
    免密凭据依赖系统已保存的 RDP 配置，不在脚本中落盘明文口令。

安全：rdp_connect 属高风险动作，引擎应在执行前经 guardrails 二次确认
（已在 guardrails 的 RISKY_APP_PATTERNS 注册 mstsc.exe 并对 rdp_connect
返回 CONFIRM）。
"""
from __future__ import annotations

import subprocess
from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult


# 本 worker 负责的动作集合（引擎据此路由）
RDP_ACTIONS = frozenset({
    "rdp_connect",
})


def _build_rdp_file(params: dict, path: str) -> None:
    """生成 .rdp 配置文件（不含明文凭据，凭据由系统凭据管理器提供）。"""
    lines = [
        f"full address:s:{params.get('host', '')}",
        f"username:s:{params.get('user', '')}",
        "prompt for credentials:i:1",
        "audiomode:i:0",
        "redirectprinters:i:0",
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


class RDPWorker:
    """执行 RDP 连接动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "rdp_connect":
            return self._do_connect(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 RDP 动作：{action_type}",
            summary=f"[错误] 未知 RDP 动作 {action_type}",
        )

    def _do_connect(self, params: dict, dry_run: bool) -> ExecResult:
        host = str(params.get("host", ""))
        if not host:
            return ExecResult(
                action=Action(type="rdp_connect", params=params),
                performed=False, blocked=True,
                reason="rdp_connect 缺少 host",
                summary="[错误] rdp_connect 缺少 host",
            )
        # Windows 平台才支持 mstsc.exe
        import sys
        if sys.platform != "win32":
            return ExecResult(
                action=Action(type="rdp_connect", params=params),
                performed=False, blocked=True,
                reason=f"当前平台 {sys.platform} 不支持 mstsc.exe",
                summary=f"[blocked] 平台不支持 RDP",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="rdp_connect", params=params),
                performed=False,
                data={"mock": True, "host": host},
                summary=f"[dry_run] 将连接远程桌面 {host}（mstsc.exe）",
            )
        try:
            import tempfile, os
            rdp = os.path.join(tempfile.gettempdir(), f"shadowbot_{abs(hash(host))}.rdp")
            _build_rdp_file(params, rdp)
            subprocess.Popen(["mstsc", rdp], shell=False)
            return ExecResult(
                action=Action(type="rdp_connect", params=params),
                performed=True, data={"host": host, "rdp_file": rdp},
                summary=f"[成功] 已拉起 mstsc 连接 {host}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="rdp_connect", params=params),
                performed=False, blocked=True,
                reason=f"RDP 连接失败：{e}", summary=f"[错误] RDP 连接失败：{e}",
            )
