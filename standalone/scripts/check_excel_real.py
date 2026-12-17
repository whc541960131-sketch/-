"""Excel engine 真实产物核验（W7 检测总命令）。

用 engine 真实执行 excel_write 写 .xlsx，再用 openpyxl 校验产物可打开且内容正确。
输出含 `XLSX_OK` 且退出码 0 才通过。

用法: python scripts/check_excel_real.py
"""
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "ai_shadowbot"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    from ai_shadowbot.guardrails import Guardrails
    from ai_shadowbot.executor import Executor
    from ai_shadowbot.engine import Engine
    from ai_shadowbot.workflow import Workflow, Node, NodeType, Variable, VariableType

    tmp = tempfile.mkdtemp(prefix="excel_real_")
    xlsx_path = os.path.join(tmp, "out.xlsx")

    flow = Workflow(
        id="w7_check_001", name="Excel 真实产物核验",
        nodes=[
            Node(id="n1", type=NodeType.start, next="n2"),
            Node(id="n2", type=NodeType.atomic,
                 params={"atomic_action": "excel_write", "path": xlsx_path,
                         "sheet": "Sheet1", "headers": ["col1", "col2"], "rows": [["a", "b"], ["c", "d"]]},
                 next="n3"),
            Node(id="n3", type=NodeType.end),
        ],
        variables={"ok": Variable(type=VariableType.bool_type, default=True)},
    )

    guardrails = Guardrails(strategy="skip")
    executor = Executor(guardrails=guardrails, dry_run=False)
    engine = Engine(executor=executor, guardrails=guardrails, dry_run=False)
    result = engine.execute(flow)

    if not result.success:
        print("FAILED: engine.execute 返回失败")
        for r in result.node_logs:
            if r.status == "FAILED":
                print(f"  {r.node_id}: {r.error}")
        sys.exit(1)

    if not os.path.isfile(xlsx_path):
        print("FAILED: 未生成 xlsx 文件")
        sys.exit(1)

    # 校验产物是合法 xlsx 且内容正确
    try:
        import openpyxl
        wb = openpyxl.load_workbook(xlsx_path, read_only=True, data_only=True)
        ws = wb.active
        a1 = ws["A1"].value
        rows = list(ws.iter_rows(values_only=True))
        wb.close()
    except Exception as e:
        print(f"FAILED: 产物非合法 xlsx —— {e}")
        sys.exit(1)

    if a1 != "col1" or len(rows) != 3:
        print(f"FAILED: 内容不符 A1={a1!r} rows={rows!r}")
        sys.exit(1)

    print("XLSX_OK")
    print(f"  path: {xlsx_path}")
    print(f"  A1: {a1} | rows: {len(rows)}")


if __name__ == "__main__":
    main()
