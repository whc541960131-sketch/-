"""办公节点 worker（F036）：Word / PDF / 邮件。

与 browser/excel/http/fs/ui/gui 同构：引擎按 OFFICE_ACTIONS 集合路由到本模块。

设计铁律（与 F025~F035 一致）：
- **dry_run**：返回确定性 mock 结果，绝不 import python-docx / pypdf / 连接邮件服务器。
- **真实模式**：lazy import（python-docx / pypdf / smtplib / imaplib），依赖缺失或
  配置不全时转化为清晰 `blocked`，不崩溃。
"""
from __future__ import annotations

from typing import Any, Dict

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult

# 本 worker 负责的动作集合（引擎据此路由）
OFFICE_ACTIONS = frozenset({
    "word_read",
    "word_write",
    "pdf_read",
    "mail_send",
    "mail_read",
})


class OfficeWorker:
    """执行 Word / PDF / 邮件类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "word_read":
            return self._do_word_read(params, dry_run)
        if action_type == "word_write":
            return self._do_word_write(params, dry_run)
        if action_type == "pdf_read":
            return self._do_pdf_read(params, dry_run)
        if action_type == "mail_send":
            return self._do_mail_send(params, dry_run)
        if action_type == "mail_read":
            return self._do_mail_read(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知办公动作：{action_type}",
            summary=f"[错误] 未知办公动作 {action_type}",
        )

    # ---- Word ----------------------------------------------------------
    def _do_word_read(self, params: dict, dry_run: bool) -> ExecResult:
        path = str(params.get("path", ""))
        if not path:
            return ExecResult(
                action=Action(type="word_read", params=params),
                performed=False, blocked=True,
                reason="word_read 缺少 path 参数",
                summary="[错误] word_read 缺少 path",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="word_read", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实读取 Word",
                summary=f"[dry_run] 将读取 Word: {path}",
                data="dry_run word content",  # 字符串，便于下游 {{nodes.<id>.output}}
            )
        try:
            import docx  # lazy (python-docx)
            doc = docx.Document(path)
            text = "\n".join(p.text for p in doc.paragraphs)
        except Exception as e:
            return ExecResult(
                action=Action(type="word_read", params=params),
                performed=False, blocked=True,
                reason=f"Word 读取失败（python-docx 未装？）：{e}", error=str(e),
                summary="[错误] word_read 失败",
            )
        return ExecResult(
            action=Action(type="word_read", params=params),
            performed=True, blocked=False,
            summary=f"[执行] word_read 读取 {len(text)} 字",
            data=text,
        )

    def _do_word_write(self, params: dict, dry_run: bool) -> ExecResult:
        path = str(params.get("path", ""))
        content = str(params.get("content", ""))
        if not path:
            return ExecResult(
                action=Action(type="word_write", params=params),
                performed=False, blocked=True,
                reason="word_write 缺少 path 参数",
                summary="[错误] word_write 缺少 path",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="word_write", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实写入 Word",
                summary=f"[dry_run] 将写入 Word: {path}",
                data={"path": path, "written": True},
            )
        try:
            import docx  # lazy
            doc = docx.Document()
            for line in content.splitlines():
                doc.add_paragraph(line)
            doc.save(path)
        except Exception as e:
            return ExecResult(
                action=Action(type="word_write", params=params),
                performed=False, blocked=True,
                reason=f"Word 写入失败（python-docx 未装？）：{e}", error=str(e),
                summary="[错误] word_write 失败",
            )
        return ExecResult(
            action=Action(type="word_write", params=params),
            performed=True, blocked=False,
            summary=f"[执行] word_write 写入 {path}",
            data={"path": path, "written": True},
        )

    # ---- PDF -----------------------------------------------------------
    def _do_pdf_read(self, params: dict, dry_run: bool) -> ExecResult:
        path = str(params.get("path", ""))
        if not path:
            return ExecResult(
                action=Action(type="pdf_read", params=params),
                performed=False, blocked=True,
                reason="pdf_read 缺少 path 参数",
                summary="[错误] pdf_read 缺少 path",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="pdf_read", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实读取 PDF",
                summary=f"[dry_run] 将读取 PDF: {path}",
                data="dry_run pdf text",  # 字符串，便于下游 {{nodes.<id>.output}}
            )
        try:
            text = self._extract_pdf(path)
        except Exception as e:
            return ExecResult(
                action=Action(type="pdf_read", params=params),
                performed=False, blocked=True,
                reason=f"PDF 读取失败（pypdf 未装？）：{e}", error=str(e),
                summary="[错误] pdf_read 失败",
            )
        return ExecResult(
            action=Action(type="pdf_read", params=params),
            performed=True, blocked=False,
            summary=f"[执行] pdf_read 读取 {len(text)} 字",
            data=text,
        )

    @staticmethod
    def _extract_pdf(path: str) -> str:
        """lazy 提取 PDF 文本，优先 pypdf 其次 PyPDF2。"""
        try:
            from pypdf import PdfReader  # lazy
        except Exception:
            from PyPDF2 import PdfReader  # 兼容旧包名
        reader = PdfReader(path)
        return "\n".join((page.extract_text() or "") for page in reader.pages)

    # ---- 邮件 ----------------------------------------------------------
    def _do_mail_send(self, params: dict, dry_run: bool) -> ExecResult:
        to = str(params.get("to", ""))
        subject = str(params.get("subject", ""))
        body = str(params.get("body", ""))
        if not to:
            return ExecResult(
                action=Action(type="mail_send", params=params),
                performed=False, blocked=True,
                reason="mail_send 缺少 to 参数",
                summary="[错误] mail_send 缺少 to",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="mail_send", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实发送邮件",
                summary=f"[dry_run] 将发送邮件给 {to}: {subject}",
                data={"to": to, "subject": subject, "sent": True},
            )
        server = params.get("smtp_server")
        if not server:
            return ExecResult(
                action=Action(type="mail_send", params=params),
                performed=False, blocked=True,
                reason="mail_send 真实模式需提供 smtp_server",
                summary="[错误] mail_send 缺少 smtp_server",
            )
        try:
            import smtplib  # lazy（stdlib，可用）
            from email.mime.text import MIMEText
            msg = MIMEText(body, "plain", "utf-8")
            msg["Subject"] = subject
            msg["To"] = to
            msg["From"] = params.get("smtp_user", to)
            with smtplib.SMTP(server, int(params.get("smtp_port", 25)), timeout=10) as s:
                if params.get("smtp_user") and params.get("smtp_password"):
                    s.login(params["smtp_user"], params["smtp_password"])
                s.sendmail(params.get("smtp_user", to), [to], msg.as_string())
        except Exception as e:
            return ExecResult(
                action=Action(type="mail_send", params=params),
                performed=False, blocked=True,
                reason=f"邮件发送失败：{e}", error=str(e),
                summary="[错误] mail_send 失败",
            )
        return ExecResult(
            action=Action(type="mail_send", params=params),
            performed=True, blocked=False,
            summary=f"[执行] mail_send 发送给 {to}",
            data={"to": to, "subject": subject, "sent": True},
        )

    def _do_mail_read(self, params: dict, dry_run: bool) -> ExecResult:
        server = params.get("imap_server")
        user = params.get("user")
        password = params.get("password")
        mailbox = str(params.get("mailbox", "INBOX"))
        if not (server and user and password):
            return ExecResult(
                action=Action(type="mail_read", params=params),
                performed=False, blocked=True,
                reason="mail_read 需提供 imap_server/user/password",
                summary="[错误] mail_read 缺少 IMAP 配置",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="mail_read", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实读取邮件",
                summary=f"[dry_run] 将读取邮箱 {user} 的 {mailbox}",
                data=[{"from": "dry_run@example.com", "subject": "dry_run mail",
                        "body": "dry_run body"}],
            )
        try:
            import imaplib  # lazy（stdlib，可用）
            with imaplib.IMAP4_SSL(server) as im:
                im.login(user, password)
                im.select(mailbox)
                _, data = im.search(None, "ALL")
                ids = data[0].split()[-5:]  # 最近 5 封
                mails = []
                for mid in ids:
                    _, msg_data = im.fetch(mid, "(RFC822)")
                    mails.append({"id": mid.decode(), "raw": len(msg_data[0][1])})
        except Exception as e:
            return ExecResult(
                action=Action(type="mail_read", params=params),
                performed=False, blocked=True,
                reason=f"邮件读取失败：{e}", error=str(e),
                summary="[错误] mail_read 失败",
            )
        return ExecResult(
            action=Action(type="mail_read", params=params),
            performed=True, blocked=False,
            summary=f"[执行] mail_read 读取 {len(mails)} 封",
            data=mails,
        )
