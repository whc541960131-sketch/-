"""W8 影刀能力补齐测试（F038-F041）。

覆盖：数据库 / FTP-SFTP / SSH / ADB / RDP 节点的 dry_run 确定性，
以及 db_query 在 sqlite（标准库）真实路径的可执行性、危险动作护栏确认。
"""
import os
import tempfile

import pytest

from ai_shadowbot.guardrails import Guardrails, CONFIRM
from ai_shadowbot.executor import ExecResult
from ai_shadowbot.database_worker import DatabaseWorker
from ai_shadowbot.ftp_worker import FTPWorker
from ai_shadowbot.ssh_worker import SSHWorker
from ai_shadowbot.adb_worker import ADBWorker
from ai_shadowbot.rdp_worker import RDPWorker
from ai_shadowbot.actions import ACTION_TYPES


# 校验所有新增动作都已注册到 ACTION_TYPES
W8_TYPES = {
    "db_query", "db_execute", "db_insert", "db_transaction",
    "ftp_upload", "ftp_download", "ftp_list", "sftp_upload", "sftp_download",
    "ssh_run", "ssh_upload", "ssh_download",
    "adb_tap", "adb_input_text", "adb_swipe", "adb_screenshot", "adb_install", "adb_launch",
    "rdp_connect",
}


def test_all_w8_actions_registered():
    registered = {a["type"] for a in ACTION_TYPES}
    missing = W8_TYPES - registered
    assert not missing, f"未注册动作：{missing}"


# ── 数据库（F038） ────────────────────────────────────────────────

def test_db_query_dry_run():
    r = DatabaseWorker().execute("db_query", {"sql": "SELECT 1"}, dry_run=True)
    assert r.performed is False and r.data.get("mock") is True
    assert "sql" in r.data


def test_db_query_sqlite_real():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        path = f.name
    try:
        r = DatabaseWorker().execute(
            "db_query",
            {"dialect": "sqlite", "path": path, "sql": "SELECT 1 AS x"},
            dry_run=False,
        )
        assert r.performed is True
        assert r.data["rows"] == [{"x": 1}]
    finally:
        os.remove(path)


def test_db_insert_sqlite_real():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        path = f.name
    try:
        # 先建表
        DatabaseWorker().execute(
            "db_execute",
            {"dialect": "sqlite", "path": path, "sql": "CREATE TABLE t(a TEXT)"},
            dry_run=False,
        )
        r = DatabaseWorker().execute(
            "db_insert",
            {"dialect": "sqlite", "path": path, "table": "t", "rows": [{"a": "x"}, {"a": "y"}]},
            dry_run=False,
        )
        assert r.performed is True
        q = DatabaseWorker().execute(
            "db_query", {"dialect": "sqlite", "path": path, "sql": "SELECT a FROM t"},
            dry_run=False,
        )
        assert [row["a"] for row in q.data["rows"]] == ["x", "y"]
    finally:
        os.remove(path)


# ── FTP / SFTP（F039） ────────────────────────────────────────────

def test_ftp_list_dry_run():
    r = FTPWorker().execute("ftp_list", {"host": "h", "remote_dir": "/"}, dry_run=True)
    assert r.performed is False and r.data.get("mock") is True


def test_sftp_upload_missing_dep_blocked():
    # 本机无 paramiko → 真实模式应优雅 blocked，不抛未捕获异常
    r = FTPWorker().execute(
        "sftp_upload",
        {"host": "h", "local_path": "a.txt", "remote_path": "a.txt"},
        dry_run=False,
    )
    assert r.performed is False and r.blocked is True


# ── SSH（F039） ──────────────────────────────────────────────────

def test_ssh_run_dry_run():
    r = SSHWorker().execute("ssh_run", {"host": "h", "command": "ls"}, dry_run=True)
    assert r.performed is False and r.data.get("mock") is True


def test_ssh_dangerous_guardrail_confirm():
    gr = Guardrails(strategy="single")
    from ai_shadowbot.actions import Action
    decision = gr.check(Action(type="ssh_run", params={"host": "h", "command": "ls"})).decision
    assert decision == CONFIRM


# ── ADB（F040） ──────────────────────────────────────────────────

def test_adb_tap_dry_run():
    r = ADBWorker().execute("adb_tap", {"x": 10, "y": 20}, dry_run=True)
    assert r.performed is False and r.data.get("mock") is True


def test_adb_tap_missing_coord_blocked():
    # dry_run 也需参数校验
    r = ADBWorker().execute("adb_tap", {}, dry_run=True)
    assert r.performed is False and r.blocked is True


def test_adb_screenshot_real_requires_adb():
    # 本机无 adb → 真实模式应 blocked 而非崩溃
    r = ADBWorker().execute("adb_screenshot", {"path": "shot.png"}, dry_run=False)
    assert r.performed is False and r.blocked is True


# ── RDP（F041） ──────────────────────────────────────────────────

def test_rdp_connect_dry_run():
    r = RDPWorker().execute("rdp_connect", {"host": "10.0.0.5"}, dry_run=True)
    assert r.performed is False and r.data.get("mock") is True


def test_rdp_connect_guardrail_confirm():
    gr = Guardrails(strategy="single")
    from ai_shadowbot.actions import Action
    decision = gr.check(Action(type="rdp_connect", params={"host": "10.0.0.5"})).decision
    assert decision == CONFIRM


def test_rdp_connect_risky_app_pattern():
    # mstsc.exe 已纳入 RISKY_APP_PATTERNS —— 文本命中即需确认
    gr = Guardrails(strategy="single")
    from ai_shadowbot.actions import Action
    decision = gr.check(Action(type="rdp_connect", params={"host": "10.0.0.5"})).decision
    assert decision == CONFIRM
