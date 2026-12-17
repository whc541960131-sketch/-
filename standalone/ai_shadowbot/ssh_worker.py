"""SSH 节点 worker（F039）：远程命令执行与文件收发。

设计铁律（与 F016/F017/F019/F036 一致）：
- **dry_run**：返回确定性 mock 结果，绝不建立真实连接。
- **真实模式**：lazy import paramiko；依赖缺失或参数不全时返回 blocked。

安全提示：ssh_run 执行远端命令属高风险动作，引擎应在执行前经 guardrails 二次确认。
"""
from __future__ import annotations

from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult


# 本 worker 负责的动作集合（引擎据此路由）
SSH_ACTIONS = frozenset({
    "ssh_run",
    "ssh_upload",
    "ssh_download",
})


def _connect(params: dict):
    try:
        import paramiko  # type: ignore
    except ImportError:
        raise RuntimeError("缺少 paramiko，无法使用 SSH")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=params.get("host", ""),
        port=int(params.get("port") or 22),
        username=params.get("user"),
        password=params.get("password"),
        timeout=int(params.get("timeout") or 10),
    )
    return client


class SSHWorker:
    """执行 SSH 命令/文件传输类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "ssh_run":
            return self._do_run(params, dry_run)
        if action_type == "ssh_upload":
            return self._do_upload(params, dry_run)
        if action_type == "ssh_download":
            return self._do_download(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 SSH 动作：{action_type}",
            summary=f"[错误] 未知 SSH 动作 {action_type}",
        )

    def _do_run(self, params: dict, dry_run: bool) -> ExecResult:
        cmd = str(params.get("command", "")).strip()
        host = str(params.get("host", ""))
        if not (cmd and host):
            return ExecResult(
                action=Action(type="ssh_run", params=params),
                performed=False, blocked=True,
                reason="ssh_run 缺少 host/command",
                summary="[错误] ssh_run 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="ssh_run", params=params),
                performed=False,
                data={"mock": True, "command": cmd},
                summary=f"[dry_run] 将在 {host} 执行：{cmd[:80]}",
            )
        try:
            client = _connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="ssh_run", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            stdin, stdout, stderr = client.exec_command(cmd)
            out = stdout.read().decode("utf-8", "replace")
            err = stderr.read().decode("utf-8", "replace")
            code = stdout.channel.recv_exit_status()
            return ExecResult(
                action=Action(type="ssh_run", params=params),
                performed=True, data={"stdout": out, "stderr": err, "exit_code": code},
                summary=f"[成功] 退出码 {code}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="ssh_run", params=params),
                performed=False, blocked=True,
                reason=f"SSH 命令失败：{e}", summary=f"[错误] SSH 命令失败：{e}",
            )
        finally:
            client.close()

    def _do_upload(self, params: dict, dry_run: bool) -> ExecResult:
        local = str(params.get("local_path", ""))
        remote = str(params.get("remote_path", ""))
        host = str(params.get("host", ""))
        if not (local and remote and host):
            return ExecResult(
                action=Action(type="ssh_upload", params=params),
                performed=False, blocked=True,
                reason="ssh_upload 缺少 host/local_path/remote_path",
                summary="[错误] ssh_upload 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="ssh_upload", params=params),
                performed=False,
                data={"mock": True, "local": local, "remote": remote},
                summary=f"[dry_run] 将 SCP 上传 {local} → {remote}",
            )
        try:
            client = _connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="ssh_upload", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            sftp = client.open_sftp()
            sftp.put(local, remote)
            sftp.close()
            return ExecResult(
                action=Action(type="ssh_upload", params=params),
                performed=True, data={"uploaded": local},
                summary=f"[成功] SCP 上传 {local} → {remote}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="ssh_upload", params=params),
                performed=False, blocked=True,
                reason=f"SCP 上传失败：{e}", summary=f"[错误] SCP 上传失败：{e}",
            )
        finally:
            client.close()

    def _do_download(self, params: dict, dry_run: bool) -> ExecResult:
        local = str(params.get("local_path", ""))
        remote = str(params.get("remote_path", ""))
        host = str(params.get("host", ""))
        if not (local and remote and host):
            return ExecResult(
                action=Action(type="ssh_download", params=params),
                performed=False, blocked=True,
                reason="ssh_download 缺少 host/local_path/remote_path",
                summary="[错误] ssh_download 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="ssh_download", params=params),
                performed=False,
                data={"mock": True, "local": local, "remote": remote},
                summary=f"[dry_run] 将 SCP 下载 {remote} → {local}",
            )
        try:
            client = _connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="ssh_download", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            sftp = client.open_sftp()
            sftp.get(remote, local)
            sftp.close()
            return ExecResult(
                action=Action(type="ssh_download", params=params),
                performed=True, data={"downloaded": local},
                summary=f"[成功] SCP 下载 {remote} → {local}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="ssh_download", params=params),
                performed=False, blocked=True,
                reason=f"SCP 下载失败：{e}", summary=f"[错误] SCP 下载失败：{e}",
            )
        finally:
            client.close()
