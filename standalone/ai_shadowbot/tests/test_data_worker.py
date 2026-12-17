"""GW5 测试：数据与时间工具（get_time / get_date / is_workday / log_print / 数据工具集）。

验证：
- 动作类型注册入白名单
- dry_run 返回确定性 mock
- 真实模式纯标准库执行：get_time 格式匹配正则、is_workday 已知日期 True/False
- 引擎路由：DATA_ACTIONS 集合包含全部动作
- 数据流：输出写入变量供下游引用
"""
import datetime
import json
import os
import re
import sys

from ai_shadowbot.guardrails import Guardrails
from ai_shadowbot.executor import Executor
from ai_shadowbot.engine import Engine
from ai_shadowbot.workflow import Workflow, Node, NodeType
from ai_shadowbot.actions import ALLOWED_ACTION_TYPES


def _make_engine(dry_run=True):
    g = Guardrails(strategy="skip")
    e = Executor(guardrails=g, dry_run=dry_run)
    return Engine(executor=e, guardrails=g, dry_run=dry_run)


def _wf(action_type, params, node_id="d1", variables=None):
    return Workflow(
        id="wf", name="t",
        nodes=[
            Node(id="start", type=NodeType.start, next=node_id),
            Node(id=node_id, type=NodeType.atomic, next="end",
                  params={"atomic_action": action_type, **params}),
            Node(id="end", type=NodeType.end),
        ],
        variables=variables or {},
    )


def _node(res, nid="d1"):
    return [n for n in res.node_logs if n.node_id == nid][0]


# --- 1. 类型注册入白名单 ------------------------------------------------
def test_data_types_in_allowlist():
    for t in ["get_time", "get_date", "is_workday"]:
        assert t in ALLOWED_ACTION_TYPES


# --- 2. get_time dry_run ------------------------------------------------
def test_get_time_dry_run():
    eng = _make_engine()
    res = eng.dry_run(_wf("get_time", {"format": "%Y-%m-%d %H:%M:%S"}))
    node = _node(res)
    assert node.status == "SUCCESS"
    assert re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", node.action_result.data)


# --- 3. get_time 真实模式格式匹配正则 -----------------------------------
def test_get_time_real_format():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute("get_time", {"format": "%Y-%m-%d"}, dry_run=False)
    assert res.performed is True
    assert re.match(r"\d{4}-\d{2}-\d{2}$", res.data)


# --- 4. get_date 真实模式 ------------------------------------------------
def test_get_date_real():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute("get_date", {}, dry_run=False)
    assert res.performed is True
    assert re.match(r"\d{4}-\d{2}-\d{2}$", res.data)
    assert res.data == datetime.date.today().strftime("%Y-%m-%d")


# --- 5. is_workday 已知日期断言 True/False -------------------------------
def test_is_workday_known_dates():
    from ai_shadowbot.data_worker import DataWorker
    # 2026-08-03 是周一（工作日）
    res1 = DataWorker().execute("is_workday", {"date": "2026-08-03"}, dry_run=False)
    assert res1.performed is True
    assert res1.data is True
    # 2026-08-02 是周日（非工作日）
    res2 = DataWorker().execute("is_workday", {"date": "2026-08-02"}, dry_run=False)
    assert res2.performed is True
    assert res2.data is False


# --- 6. is_workday 非法日期 → blocked ------------------------------------
def test_is_workday_invalid_date_blocked():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute("is_workday", {"date": "not-a-date"}, dry_run=False)
    assert res.blocked is True
    assert res.error


# --- 7. 引擎路由：DATA_ACTIONS 集合包含全部动作 --------------------------
def test_engine_data_actions_set():
    from ai_shadowbot.data_worker import DATA_ACTIONS
    assert "get_time" in DATA_ACTIONS
    assert "get_date" in DATA_ACTIONS
    assert "is_workday" in DATA_ACTIONS


# --- 8. 数据流：get_time 写入 _node_outputs ------------------------------
def test_get_time_registered_for_downstream():
    eng = _make_engine()
    res = eng.dry_run(_wf("get_time", {"format": "%Y"}))
    assert res.success is True
    assert re.match(r"\d{4}$", str(eng._node_outputs.get("d1")))


# --- 9. 未知动作 → blocked ----------------------------------------------
def test_unknown_data_action_blocked():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute("nope", {}, dry_run=False)
    assert res.blocked is True
    assert "未知" in res.reason


# --- GW5.2: log_print ----------------------------------------------------

# --- 10. log_print 类型注册入白名单 -------------------------------------
def test_log_print_in_allowlist():
    assert "log_print" in ALLOWED_ACTION_TYPES


# --- 11. log_print 写入 node_logs 且含模板展开 ----------------------------
def test_log_print_writes_node_logs_and_expands_template():
    from ai_shadowbot.workflow import Variable, VariableType
    eng = _make_engine()
    res = eng.dry_run(_wf(
        "log_print",
        {"level": "info", "message": "用户 {{variables.name}} 登录"},
        variables={"name": Variable(type=VariableType.str_type, default="张三")},
    ))
    node = _node(res)
    assert node.status == "SUCCESS"
    # 引擎 resolve_params 已展开 {{variables.xxx}}，展开后写入 node_logs
    assert "用户 张三 登录" in node.action_result.summary
    assert node.action_result.data["message"] == "用户 张三 登录"
    assert node.action_result.data["level"] == "info"


# --- 12. log_print 真实模式打印到控制台（capsys 捕获） --------------------
def test_log_print_real_console(capsys):
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute(
        "log_print", {"level": "warn", "message": "磁盘空间 {pct}%", "pct": 90},
        dry_run=False,
    )
    assert res.performed is True
    captured = capsys.readouterr()
    assert "[log:warn]" in captured.out
    assert "磁盘空间 90%" in captured.out
    assert res.data["message"] == "磁盘空间 90%"


# --- GW5.3: 数据工具集 ------------------------------------------------------

# --- 13. json round-trip：parse → dump 一致 ---------------------------------
def test_json_round_trip():
    from ai_shadowbot.data_worker import DataWorker
    parsed = DataWorker().execute(
        "json_parse", {"text": '{"a": 1, "b": [1, 2, 3]}'}, dry_run=False,
    )
    assert parsed.performed is True
    assert parsed.data == {"a": 1, "b": [1, 2, 3]}
    dumped = DataWorker().execute(
        "json_dump", {"value": parsed.data}, dry_run=False,
    )
    assert dumped.performed is True
    assert json.loads(dumped.data) == {"a": 1, "b": [1, 2, 3]}


# --- 14. json_parse 非法 JSON → blocked ------------------------------------
def test_json_parse_invalid_blocked():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute("json_parse", {"text": "{bad"}, dry_run=False)
    assert res.blocked is True
    assert res.error


# --- 15. regex 捕获组 -------------------------------------------------------
def test_regex_match_capture_groups():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute(
        "regex_match",
        {"pattern": r"(\d{4})-(\d{2})-(\d{2})", "text": "日期 2026-08-06 今天", "group": -1},
        dry_run=False,
    )
    assert res.performed is True
    assert res.data["matched"] is True
    assert res.data["groups"] == ["2026", "08", "06"]


# --- 16. regex 无匹配 -------------------------------------------------------
def test_regex_match_no_hit():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute(
        "regex_match", {"pattern": r"\d+", "text": "无数字"}, dry_run=False,
    )
    assert res.performed is True
    assert res.data["matched"] is False


# --- 17. regex_replace ------------------------------------------------------
def test_regex_replace():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute(
        "regex_replace",
        {"pattern": r"\d+", "replacement": "N", "text": "abc123def456"},
        dry_run=False,
    )
    assert res.performed is True
    assert res.data == "abcNdefN"


# --- 18. base64 往返 --------------------------------------------------------
def test_base64_round_trip():
    from ai_shadowbot.data_worker import DataWorker
    enc = DataWorker().execute("base64_encode", {"text": "hello 影刀"}, dry_run=False)
    assert enc.performed is True
    dec = DataWorker().execute("base64_decode", {"text": enc.data}, dry_run=False)
    assert dec.performed is True
    assert dec.data == "hello 影刀"


# --- 19. zip 打包/解包真实临时目录 ------------------------------------------
def test_zip_archive_extract_real(tmp_path):
    from ai_shadowbot.data_worker import DataWorker
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("AAA", encoding="utf-8")
    (src_dir / "b.txt").write_text("BBB", encoding="utf-8")
    zip_path = str(tmp_path / "out.zip")
    out_dir = str(tmp_path / "out")

    arch = DataWorker().execute(
        "zip_archive", {"source": str(src_dir), "output": zip_path}, dry_run=False,
    )
    assert arch.performed is True
    assert os.path.isfile(zip_path)

    ext = DataWorker().execute(
        "zip_extract", {"archive": zip_path, "output_dir": out_dir}, dry_run=False,
    )
    assert ext.performed is True
    # zip 打包目录保留顶层目录名（与 Windows 压缩行为一致）
    assert sorted(os.listdir(out_dir)) == ["src"]
    inner = os.path.join(out_dir, "src")
    assert sorted(os.listdir(inner)) == ["a.txt", "b.txt"]
    assert open(os.path.join(inner, "a.txt"), encoding="utf-8").read() == "AAA"


# --- 20. zip 打包源不存在 → blocked -----------------------------------------
def test_zip_archive_missing_source_blocked():
    from ai_shadowbot.data_worker import DataWorker
    res = DataWorker().execute(
        "zip_archive", {"source": "no/such/path", "output": "x.zip"}, dry_run=False,
    )
    assert res.blocked is True
