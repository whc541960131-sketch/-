"""FTP / SFTP 节点 worker（F039）：文件上传下载与列举。

支持：
  - FTP：标准库 ftplib（无需三方依赖）
  - SFTP：lazy import paramiko；依赖缺失时转化为清晰的 blocked

设计铁律（与 F016/F017/F019 一致）：
- **dry_run**：返回确定性 mock 结果，绝不建立真实连接。
- **真实模式**：lazy import paramiko；参数不全（缺 host/认证）时返回 blocked。
"""
from __future__ import annotations

from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult


# 本 worker 负责的动作集合（引擎据此路由）
FTP_ACTIONS = frozenset({
    "ftp_upload",
    "ftp_download",
    "ftp_list",
    "sftp_upload",
    "sftp_download",
})


class FTPWorker:
    """执行 FTP / SFTP 文件传输类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "ftp_upload":
            return self._do_ftp_upload(params, dry_run)
        if action_type == "ftp_download":
            return self._do_ftp_download(params, dry_run)
        if action_type == "ftp_list":
            return self._do_ftp_list(params, dry_run)
        if action_type == "sftp_upload":
            return self._do_sftp_upload(params, dry_run)
        if action_type == "sftp_download":
            return self._do_sftp_download(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 FTP/SFTP 动作：{action_type}",
            summary=f"[错误] 未知 FTP/SFTP 动作 {action_type}",
        )

    def _do_ftp_upload(self, params: dict, dry_run: bool) -> ExecResult:
        local = str(params.get("local_path", ""))
        remote = str(params.get("remote_path", ""))
        host = str(params.get("host", ""))
        if not (local and remote and host):
            return ExecResult(
                action=Action(type="ftp_upload", params=params),
                performed=False, blocked=True,
                reason="ftp_upload 缺少 host/local_path/remote_path",
                summary="[错误] ftp_upload 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="ftp_upload", params=params),
                performed=False,
                data={"mock": True, "local": local, "remote": remote},
                summary=f"[dry_run] 将上传 {local} → ftp://{host}/{remote}",
            )
        try:
            from ftplib import FTP
            ftp = FTP(host, timeout=int(params.get("timeout") or 10))
            if params.get("user"):
                ftp.login(params.get("user"), params.get("password", ""))
            else:
                ftp.login()
            with open(local, "rb") as f:
                ftp.storbinary(f"STOR {remote}", f)
            ftp.quit()
            return ExecResult(
                action=Action(type="ftp_upload", params=params),
                performed=True, data={"uploaded": local},
                summary=f"[成功] 上传 {local} → {remote}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="ftp_upload", params=params),
                performed=False, blocked=True,
                reason=f"FTP 上传失败：{e}", summary=f"[错误] FTP 上传失败：{e}",
            )

    def _do_ftp_download(self, params: dict, dry_run: bool) -> ExecResult:
        local = str(params.get("local_path", ""))
        remote = str(params.get("remote_path", ""))
        host = str(params.get("host", ""))
        if not (local and remote and host):
            return ExecResult(
                action=Action(type="ftp_download", params=params),
                performed=False, blocked=True,
                reason="ftp_download 缺少 host/local_path/remote_path",
                summary="[错误] ftp_download 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="ftp_download", params=params),
                performed=False,
                data={"mock": True, "local": local, "remote": remote},
                summary=f"[dry_run] 将下载 ftp://{host}/{remote} → {local}",
            )
        try:
            from ftplib import FTP
            ftp = FTP(host, timeout=int(params.get("timeout") or 10))
            if params.get("user"):
                ftp.login(params.get("user"), params.get("password", ""))
            else:
                ftp.login()
            with open(local, "wb") as f:
                ftp.retrbinary(f"RETR {remote}", f.write)
            ftp.quit()
            return ExecResult(
                action=Action(type="ftp_download", params=params),
                performed=True, data={"downloaded": local},
                summary=f"[成功] 下载 {remote} → {local}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="ftp_download", params=params),
                performed=False, blocked=True,
                reason=f"FTP 下载失败：{e}", summary=f"[错误] FTP 下载失败：{e}",
            )

    def _do_ftp_list(self, params: dict, dry_run: bool) -> ExecResult:
        host = str(params.get("host", ""))
        remote_dir = str(params.get("remote_dir", "/"))
        if not host:
            return ExecResult(
                action=Action(type="ftp_list", params=params),
                performed=False, blocked=True,
                reason="ftp_list 缺少 host",
                summary="[错误] ftp_list 缺少 host",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="ftp_list", params=params),
                performed=False,
                data={"files": [], "mock": True, "dir": remote_dir},
                summary=f"[dry_run] 将列举 ftp://{host}/{remote_dir}",
            )
        try:
            from ftplib import FTP
            ftp = FTP(host, timeout=int(params.get("timeout") or 10))
            if params.get("user"):
                ftp.login(params.get("user"), params.get("password", ""))
            else:
                ftp.login()
            files = ftp.nlst(remote_dir)
            ftp.quit()
            return ExecResult(
                action=Action(type="ftp_list", params=params),
                performed=True, data={"files": files},
                summary=f"[成功] 列举 {len(files)} 个条目",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="ftp_list", params=params),
                performed=False, blocked=True,
                reason=f"FTP 列举失败：{e}", summary=f"[错误] FTP 列举失败：{e}",
            )

    def _do_sftp_upload(self, params: dict, dry_run: bool) -> ExecResult:
        local = str(params.get("local_path", ""))
        remote = str(params.get("remote_path", ""))
        host = str(params.get("host", ""))
        if not (local and remote and host):
            return ExecResult(
                action=Action(type="sftp_upload", params=params),
                performed=False, blocked=True,
                reason="sftp_upload 缺少 host/local_path/remote_path",
                summary="[错误] sftp_upload 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="sftp_upload", params=params),
                performed=False,
                data={"mock": True, "local": local, "remote": remote},
                summary=f"[dry_run] 将 SFTP 上传 {local} → {remote}",
            )
        try:
            import paramiko  # type: ignore
        except ImportError:
            return ExecResult(
                action=Action(type="sftp_upload", params=params),
                performed=False, blocked=True,
                reason="缺少 paramiko，无法使用 SFTP",
                summary="[blocked] 缺少 paramiko 驱动",
            )
        try:
            t = paramiko.Transport((host, int(params.get("port") or 22)))
            t.connect(username=params.get("user"), password=params.get("password"))
            sftp = paramiko.SFTPClient.from_transport(t)
            sftp.put(local, remote)
            sftp.close()
            t.close()
            return ExecResult(
                action=Action(type="sftp_upload", params=params),
                performed=True, data={"uploaded": local},
                summary=f"[成功] SFTP 上传 {local} → {remote}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="sftp_upload", params=params),
                performed=False, blocked=True,
                reason=f"SFTP 上传失败：{e}", summary=f"[错误] SFTP 上传失败：{e}",
            )

    def _do_sftp_download(self, params: dict, dry_run: bool) -> ExecResult:
        local = str(params.get("local_path", ""))
        remote = str(params.get("remote_path", ""))
        host = str(params.get("host", ""))
        if not (local and remote and host):
            return ExecResult(
                action=Action(type="sftp_download", params=params),
                performed=False, blocked=True,
                reason="sftp_download 缺少 host/local_path/remote_path",
                summary="[错误] sftp_download 参数不全",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="sftp_download", params=params),
                performed=False,
                data={"mock": True, "local": local, "remote": remote},
                summary=f"[dry_run] 将 SFTP 下载 {remote} → {local}",
            )
        try:
            import paramiko  # type: ignore
        except ImportError:
            return ExecResult(
                action=Action(type="sftp_download", params=params),
                performed=False, blocked=True,
                reason="缺少 paramiko，无法使用 SFTP",
                summary="[blocked] 缺少 paramiko 驱动",
            )
        try:
            t = paramiko.Transport((host, int(params.get("port") or 22)))
            t.connect(username=params.get("user"), password=params.get("password"))
            sftp = paramiko.SFTPClient.from_transport(t)
            sftp.get(remote, local)
            sftp.close()
            t.close()
            return ExecResult(
                action=Action(type="sftp_download", params=params),
                performed=True, data={"downloaded": local},
                summary=f"[成功] SFTP 下载 {remote} → {local}",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="sftp_download", params=params),
                performed=False, blocked=True,
                reason=f"SFTP 下载失败：{e}", summary=f"[错误] SFTP 下载失败：{e}",
            )
