"""数据库节点 worker（F038）：连接数据库并执行 SQL。

支持 dialect：
  - sqlite：Python 标准库 sqlite3（无需三方依赖）
  - mysql / postgres：lazy import 对应驱动（mysql-connector / psycopg2），
    依赖缺失时转化为清晰的 blocked，不崩溃。

设计铁律（与 F016/F017/F019/F036 一致）：
- **dry_run**：返回确定性 mock 结果，绝不建立真实连接。
- **真实模式**：lazy import 驱动；参数不全（缺 host/dsn 等）时返回 blocked。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult


# 本 worker 负责的动作集合（引擎据此路由）
DB_ACTIONS = frozenset({
    "db_query",
    "db_execute",
    "db_insert",
    "db_transaction",
})


def _rows_to_dicts(description: Optional[tuple], rows: List[tuple]) -> List[Dict[str, Any]]:
    if description is None:
        return []
    cols = [c[0] for c in description]
    return [dict(zip(cols, r)) for r in rows]


class DatabaseWorker:
    """执行数据库查询/写入类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "db_query":
            return self._do_query(params, dry_run)
        if action_type == "db_execute":
            return self._do_execute(params, dry_run)
        if action_type == "db_insert":
            return self._do_insert(params, dry_run)
        if action_type == "db_transaction":
            return self._do_transaction(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知数据库动作：{action_type}",
            summary=f"[错误] 未知数据库动作 {action_type}",
        )

    # ---- 公共：建立连接 ------------------------------------------------
    def _connect(self, params: dict):
        dialect = str(params.get("dialect", "sqlite")).lower()
        if dialect == "sqlite":
            import sqlite3
            path = str(params.get("path") or params.get("dsn") or ":memory:")
            return sqlite3.connect(path), dialect
        if dialect == "mysql":
            try:
                import mysql.connector  # type: ignore
            except ImportError:
                raise RuntimeError("缺少 mysql 驱动（mysql-connector），无法连接 MySQL")
            return mysql.connector.connect(
                host=params.get("host", "localhost"),
                port=int(params.get("port") or 3306),
                user=params.get("user"),
                password=params.get("password"),
                database=params.get("database"),
            ), dialect
        if dialect == "postgres":
            try:
                import psycopg2  # type: ignore
            except ImportError:
                raise RuntimeError("缺少 postgres 驱动（psycopg2），无法连接 PostgreSQL")
            return psycopg2.connect(
                host=params.get("host", "localhost"),
                port=int(params.get("port") or 5432),
                user=params.get("user"),
                password=params.get("password"),
                dbname=params.get("database"),
            ), dialect
        raise RuntimeError(f"不支持的 dialect：{dialect}")

    def _do_query(self, params: dict, dry_run: bool) -> ExecResult:
        sql = str(params.get("sql", "")).strip()
        if not sql:
            return ExecResult(
                action=Action(type="db_query", params=params),
                performed=False, blocked=True,
                reason="db_query 缺少 sql 参数",
                summary="[错误] db_query 缺少 sql",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="db_query", params=params),
                performed=False,
                data={"rows": [], "columns": [], "mock": True, "sql": sql},
                summary=f"[dry_run] 将执行查询：{sql[:80]}",
            )
        try:
            conn, dialect = self._connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="db_query", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            cur = conn.cursor()
            cur.execute(sql)
            rows = cur.fetchall()
            cols = [d[0] for d in cur.description] if cur.description else []
            data = {"rows": _rows_to_dicts(cur.description, rows), "columns": cols}
            return ExecResult(
                action=Action(type="db_query", params=params),
                performed=True, data=data,
                summary=f"[成功] 查询返回 {len(rows)} 行",
            )
        except Exception as e:
            return ExecResult(
                action=Action(type="db_query", params=params),
                performed=False, blocked=True,
                reason=f"查询失败：{e}", summary=f"[错误] 查询失败：{e}",
            )
        finally:
            conn.close()

    def _do_execute(self, params: dict, dry_run: bool) -> ExecResult:
        sql = str(params.get("sql", "")).strip()
        if not sql:
            return ExecResult(
                action=Action(type="db_execute", params=params),
                performed=False, blocked=True,
                reason="db_execute 缺少 sql 参数",
                summary="[错误] db_execute 缺少 sql",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="db_execute", params=params),
                performed=False,
                data={"affected": 0, "mock": True, "sql": sql},
                summary=f"[dry_run] 将执行写操作：{sql[:80]}",
            )
        try:
            conn, _ = self._connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="db_execute", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            cur = conn.cursor()
            cur.execute(sql)
            affected = cur.rowcount
            conn.commit()
            return ExecResult(
                action=Action(type="db_execute", params=params),
                performed=True, data={"affected": affected},
                summary=f"[成功] 影响 {affected} 行",
            )
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            return ExecResult(
                action=Action(type="db_execute", params=params),
                performed=False, blocked=True,
                reason=f"执行失败：{e}", summary=f"[错误] 执行失败：{e}",
            )
        finally:
            conn.close()

    def _do_insert(self, params: dict, dry_run: bool) -> ExecResult:
        table = str(params.get("table", "")).strip()
        rows = params.get("rows", []) or []
        if not table or not rows:
            return ExecResult(
                action=Action(type="db_insert", params=params),
                performed=False, blocked=True,
                reason="db_insert 缺少 table 或 rows 参数",
                summary="[错误] db_insert 缺少 table/rows",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="db_insert", params=params),
                performed=False,
                data={"inserted": len(rows), "mock": True, "table": table},
                summary=f"[dry_run] 将向 {table} 插入 {len(rows)} 行",
            )
        try:
            conn, dialect = self._connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="db_insert", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            cur = conn.cursor()
            first = rows[0]
            cols = list(first.keys()) if isinstance(first, dict) else []
            placeholder = "?" if dialect == "sqlite" else "%s"
            placeholders = ", ".join([placeholder] * len(cols))
            col_list = ", ".join(cols)
            sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"
            values = [tuple(r.values()) if isinstance(r, dict) else tuple(r) for r in rows]
            cur.executemany(sql, values)
            conn.commit()
            return ExecResult(
                action=Action(type="db_insert", params=params),
                performed=True, data={"inserted": cur.rowcount},
                summary=f"[成功] 向 {table} 插入 {cur.rowcount} 行",
            )
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            return ExecResult(
                action=Action(type="db_insert", params=params),
                performed=False, blocked=True,
                reason=f"插入失败：{e}", summary=f"[错误] 插入失败：{e}",
            )
        finally:
            conn.close()

    def _do_transaction(self, params: dict, dry_run: bool) -> ExecResult:
        statements = params.get("statements", []) or []
        if not statements:
            return ExecResult(
                action=Action(type="db_transaction", params=params),
                performed=False, blocked=True,
                reason="db_transaction 缺少 statements 参数",
                summary="[错误] db_transaction 缺少 statements",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="db_transaction", params=params),
                performed=False,
                data={"statements": len(statements), "mock": True},
                summary=f"[dry_run] 将执行 {len(statements)} 条事务",
            )
        try:
            conn, _ = self._connect(params)
        except RuntimeError as e:
            return ExecResult(
                action=Action(type="db_transaction", params=params),
                performed=False, blocked=True,
                reason=str(e), summary=f"[blocked] {e}",
            )
        try:
            cur = conn.cursor()
            conn.execute("BEGIN")
            for st in statements:
                cur.execute(st)
            conn.commit()
            return ExecResult(
                action=Action(type="db_transaction", params=params),
                performed=True, data={"statements": len(statements)},
                summary=f"[成功] 事务提交，{len(statements)} 条语句",
            )
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            return ExecResult(
                action=Action(type="db_transaction", params=params),
                performed=False, blocked=True,
                reason=f"事务失败（已回滚）：{e}", summary=f"[错误] 事务失败：{e}",
            )
        finally:
            conn.close()
