"""数据工具 worker（GW5）：时间 / 日期 / 工作日 / 日志 / JSON / 正则 / 编码 / 压缩。

与 browser/excel/http/fs/ui/gui worker 同构：引擎按 DATA_ACTIONS 集合路由到本模块。

设计铁律（与 F025~F036 一致）：
- **dry_run**：返回确定性 mock 结果。
- **真实模式**：纯标准库（datetime / re / json / base64 / zipfile）即可执行，
  不依赖任何第三方库；依赖缺失转化为清晰 `blocked`，不崩溃。
"""
from __future__ import annotations

import base64
import datetime
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult

# 本 worker 负责的动作集合（引擎据此路由）
DATA_ACTIONS = frozenset({
    "get_time",
    "get_date",
    "is_workday",
    "log_print",
    # GW5.3 数据工具集
    "json_parse",
    "json_dump",
    "regex_match",
    "regex_replace",
    "base64_encode",
    "base64_decode",
    "zip_archive",
    "zip_extract",
})


class DataWorker:
    """执行数据 / 时间 / 日期类动作。"""

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        if action_type == "get_time":
            return self._do_get_time(params, dry_run)
        if action_type == "get_date":
            return self._do_get_date(params, dry_run)
        if action_type == "is_workday":
            return self._do_is_workday(params, dry_run)
        if action_type == "log_print":
            return self._do_log_print(params, dry_run)
        if action_type == "json_parse":
            return self._do_json_parse(params, dry_run)
        if action_type == "json_dump":
            return self._do_json_dump(params, dry_run)
        if action_type == "regex_match":
            return self._do_regex_match(params, dry_run)
        if action_type == "regex_replace":
            return self._do_regex_replace(params, dry_run)
        if action_type == "base64_encode":
            return self._do_base64_encode(params, dry_run)
        if action_type == "base64_decode":
            return self._do_base64_decode(params, dry_run)
        if action_type == "zip_archive":
            return self._do_zip_archive(params, dry_run)
        if action_type == "zip_extract":
            return self._do_zip_extract(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知数据动作：{action_type}",
            summary=f"[错误] 未知数据动作 {action_type}",
        )

    # ---- 时间 / 日期 / 工作日 -------------------------------------------
    def _do_get_time(self, params: dict, dry_run: bool) -> ExecResult:
        fmt = str(params.get("format", "%Y-%m-%d %H:%M:%S"))
        if dry_run:
            return ExecResult(
                action=Action(type="get_time", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未取真实时间",
                summary=f"[dry_run] 将获取当前时间（format={fmt}）",
                data=datetime.datetime.now().strftime(fmt),
            )
        try:
            value = datetime.datetime.now().strftime(fmt)
        except Exception as e:
            return ExecResult(
                action=Action(type="get_time", params=params),
                performed=False, blocked=True,
                reason=f"时间格式化失败：{e}", error=str(e),
                summary="[错误] get_time 失败",
            )
        return ExecResult(
            action=Action(type="get_time", params=params),
            performed=True, blocked=False,
            summary=f"[执行] get_time 当前时间 {value}",
            data=value,
        )

    def _do_get_date(self, params: dict, dry_run: bool) -> ExecResult:
        fmt = str(params.get("format", "%Y-%m-%d"))
        if dry_run:
            return ExecResult(
                action=Action(type="get_date", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未取真实日期",
                summary=f"[dry_run] 将获取当前日期（format={fmt}）",
                data=datetime.date.today().strftime(fmt),
            )
        try:
            value = datetime.date.today().strftime(fmt)
        except Exception as e:
            return ExecResult(
                action=Action(type="get_date", params=params),
                performed=False, blocked=True,
                reason=f"日期格式化失败：{e}", error=str(e),
                summary="[错误] get_date 失败",
            )
        return ExecResult(
            action=Action(type="get_date", params=params),
            performed=True, blocked=False,
            summary=f"[执行] get_date 当前日期 {value}",
            data=value,
        )

    def _do_is_workday(self, params: dict, dry_run: bool) -> ExecResult:
        date_str = str(params.get("date", "")).strip()
        if dry_run:
            return ExecResult(
                action=Action(type="is_workday", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实判断工作日",
                summary=f"[dry_run] 将判断工作日（date={date_str or '今天'}）",
                data=True,
            )
        try:
            if date_str:
                d = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
            else:
                d = datetime.date.today()
            is_workday = d.weekday() < 5  # 周一~周五为工作日
        except Exception as e:
            return ExecResult(
                action=Action(type="is_workday", params=params),
                performed=False, blocked=True,
                reason=f"日期解析失败（期望 YYYY-MM-DD）：{e}", error=str(e),
                summary="[错误] is_workday 失败",
            )
        return ExecResult(
            action=Action(type="is_workday", params=params),
            performed=True, blocked=False,
            summary=f"[执行] is_workday {date_str or '今天'} -> {is_workday}",
            data=is_workday,
        )

    # ---- 日志打印 ----------------------------------------------------------
    def _do_log_print(self, params: dict, dry_run: bool) -> ExecResult:
        level = str(params.get("level", "info")).lower()
        if level not in ("info", "warn", "error"):
            level = "info"
        message = str(params.get("message", ""))
        # 轻量 {name} 模板：用 params 中同名非保留字段展开（{{variables.xxx}} 已由引擎 resolve）
        rendered = re.sub(
            r"\{(\w+)\}",
            lambda m: str(params.get(m.group(1), m.group(0))),
            message,
        )
        if dry_run:
            return ExecResult(
                action=Action(type="log_print", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实打印日志",
                summary=f"[dry_run] log_print({level}): {rendered}",
                data={"level": level, "message": rendered, "mock": True},
            )
        try:
            # 打印到控制台（测试用 capsys 捕获）
            print(f"[log:{level}] {rendered}")
        except Exception as e:
            return ExecResult(
                action=Action(type="log_print", params=params),
                performed=False, blocked=True,
                reason=f"日志打印失败：{e}", error=str(e),
                summary="[错误] log_print 失败",
            )
        return ExecResult(
            action=Action(type="log_print", params=params),
            performed=True, blocked=False,
            summary=f"[执行] log_print({level}): {rendered}",
            data={"level": level, "message": rendered},
        )

    # ---- JSON 工具 --------------------------------------------------------
    def _do_json_parse(self, params: dict, dry_run: bool) -> ExecResult:
        text = str(params.get("text", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="json_parse", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实解析 JSON",
                summary="[dry_run] 将解析 JSON 字符串",
                data={"mock": True},
            )
        try:
            value = json.loads(text)
        except Exception as e:
            return ExecResult(
                action=Action(type="json_parse", params=params),
                performed=False, blocked=True,
                reason=f"JSON 解析失败：{e}", error=str(e),
                summary="[错误] json_parse 失败",
            )
        return ExecResult(
            action=Action(type="json_parse", params=params),
            performed=True, blocked=False,
            summary=f"[执行] json_parse 解析为 {type(value).__name__}",
            data=value,
        )

    def _do_json_dump(self, params: dict, dry_run: bool) -> ExecResult:
        obj = params.get("value")
        pretty = bool(params.get("pretty", False))
        if dry_run:
            return ExecResult(
                action=Action(type="json_dump", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实序列化 JSON",
                summary="[dry_run] 将序列化 JSON",
                data="{}",
            )
        try:
            if isinstance(obj, str):
                obj = json.loads(obj)
            text = json.dumps(obj, ensure_ascii=False, indent=2 if pretty else None)
        except Exception as e:
            return ExecResult(
                action=Action(type="json_dump", params=params),
                performed=False, blocked=True,
                reason=f"JSON 序列化失败：{e}", error=str(e),
                summary="[错误] json_dump 失败",
            )
        return ExecResult(
            action=Action(type="json_dump", params=params),
            performed=True, blocked=False,
            summary=f"[执行] json_dump 输出 {len(text)} 字符",
            data=text,
        )

    # ---- 正则工具 ----------------------------------------------------------
    def _do_regex_match(self, params: dict, dry_run: bool) -> ExecResult:
        pattern = str(params.get("pattern", ""))
        text = str(params.get("text", ""))
        group = int(params.get("group", 0))
        if not pattern:
            return ExecResult(
                action=Action(type="regex_match", params=params),
                performed=False, blocked=True,
                reason="regex_match 缺少 pattern 参数",
                summary="[错误] regex_match 缺少 pattern",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="regex_match", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实匹配正则",
                summary=f"[dry_run] 将匹配正则 {pattern!r}",
                data={"matched": True, "groups": []},
            )
        try:
            m = re.search(pattern, text)
            if m is None:
                return ExecResult(
                    action=Action(type="regex_match", params=params),
                    performed=True, blocked=False,
                    summary="[执行] regex_match 未匹配",
                    data={"matched": False, "groups": []},
                )
            # group=-1 返回全部捕获组；否则返回指定组
            if group < 0:
                groups = list(m.groups())
                value = groups
            else:
                value = m.group(group)
        except Exception as e:
            return ExecResult(
                action=Action(type="regex_match", params=params),
                performed=False, blocked=True,
                reason=f"正则匹配失败：{e}", error=str(e),
                summary="[错误] regex_match 失败",
            )
        return ExecResult(
            action=Action(type="regex_match", params=params),
            performed=True, blocked=False,
            summary=f"[执行] regex_match 匹配 {value!r}",
            data={"matched": True, "groups": value},
        )

    def _do_regex_replace(self, params: dict, dry_run: bool) -> ExecResult:
        pattern = str(params.get("pattern", ""))
        replacement = str(params.get("replacement", ""))
        text = str(params.get("text", ""))
        if not pattern:
            return ExecResult(
                action=Action(type="regex_replace", params=params),
                performed=False, blocked=True,
                reason="regex_replace 缺少 pattern 参数",
                summary="[错误] regex_replace 缺少 pattern",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="regex_replace", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实替换",
                summary=f"[dry_run] 将替换正则 {pattern!r}",
                data=text,
            )
        try:
            value = re.sub(pattern, replacement, text)
        except Exception as e:
            return ExecResult(
                action=Action(type="regex_replace", params=params),
                performed=False, blocked=True,
                reason=f"正则替换失败：{e}", error=str(e),
                summary="[错误] regex_replace 失败",
            )
        return ExecResult(
            action=Action(type="regex_replace", params=params),
            performed=True, blocked=False,
            summary=f"[执行] regex_replace 替换完成（{len(value)} 字符）",
            data=value,
        )

    # ---- base64 工具 -------------------------------------------------------
    def _do_base64_encode(self, params: dict, dry_run: bool) -> ExecResult:
        text = str(params.get("text", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="base64_encode", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实编码",
                summary="[dry_run] 将 base64 编码",
                data="",
            )
        try:
            value = base64.b64encode(text.encode("utf-8")).decode("ascii")
        except Exception as e:
            return ExecResult(
                action=Action(type="base64_encode", params=params),
                performed=False, blocked=True,
                reason=f"base64 编码失败：{e}", error=str(e),
                summary="[错误] base64_encode 失败",
            )
        return ExecResult(
            action=Action(type="base64_encode", params=params),
            performed=True, blocked=False,
            summary=f"[执行] base64_encode 输出 {len(value)} 字符",
            data=value,
        )

    def _do_base64_decode(self, params: dict, dry_run: bool) -> ExecResult:
        text = str(params.get("text", ""))
        if dry_run:
            return ExecResult(
                action=Action(type="base64_decode", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实解码",
                summary="[dry_run] 将 base64 解码",
                data="",
            )
        try:
            value = base64.b64decode(text.encode("ascii")).decode("utf-8")
        except Exception as e:
            return ExecResult(
                action=Action(type="base64_decode", params=params),
                performed=False, blocked=True,
                reason=f"base64 解码失败：{e}", error=str(e),
                summary="[错误] base64_decode 失败",
            )
        return ExecResult(
            action=Action(type="base64_decode", params=params),
            performed=True, blocked=False,
            summary=f"[执行] base64_decode 输出 {len(value)} 字符",
            data=value,
        )

    # ---- 压缩工具（zipfile 标准库） ---------------------------------------
    def _do_zip_archive(self, params: dict, dry_run: bool) -> ExecResult:
        source = str(params.get("source", ""))
        output = str(params.get("output", ""))
        if not source or not output:
            return ExecResult(
                action=Action(type="zip_archive", params=params),
                performed=False, blocked=True,
                reason="zip_archive 需要 source 与 output 参数",
                summary="[错误] zip_archive 缺少参数",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="zip_archive", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实打包",
                summary=f"[dry_run] 将打包 {source} -> {output}",
                data={"output": output, "mock": True},
            )
        try:
            import zipfile  # lazy（stdlib）
            dirname = os.path.dirname(output)
            if dirname:
                os.makedirs(dirname, exist_ok=True)
            if os.path.isfile(source):
                with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
                    zf.write(source, arcname=os.path.basename(source))
                count = 1
            elif os.path.isdir(source):
                count = 0
                with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zf:
                    for root, _dirs, files in os.walk(source):
                        for fn in files:
                            full = os.path.join(root, fn)
                            arc = os.path.relpath(full, os.path.dirname(source))
                            zf.write(full, arcname=arc)
                            count += 1
            else:
                return ExecResult(
                    action=Action(type="zip_archive", params=params),
                    performed=False, blocked=True,
                    reason=f"source 不存在: {source}",
                    summary="[错误] zip_archive source 不存在",
                )
        except Exception as e:
            return ExecResult(
                action=Action(type="zip_archive", params=params),
                performed=False, blocked=True,
                reason=f"打包失败：{e}", error=str(e),
                summary="[错误] zip_archive 失败",
            )
        return ExecResult(
            action=Action(type="zip_archive", params=params),
            performed=True, blocked=False,
            summary=f"[执行] zip_archive 打包 {count} 个条目 -> {output}",
            data={"output": output, "entries": count},
        )

    def _do_zip_extract(self, params: dict, dry_run: bool) -> ExecResult:
        archive = str(params.get("archive", ""))
        output_dir = str(params.get("output_dir", ""))
        if not archive or not output_dir:
            return ExecResult(
                action=Action(type="zip_extract", params=params),
                performed=False, blocked=True,
                reason="zip_extract 需要 archive 与 output_dir 参数",
                summary="[错误] zip_extract 缺少参数",
            )
        if dry_run:
            return ExecResult(
                action=Action(type="zip_extract", params=params),
                performed=False, blocked=False,
                reason="dry_run 模式未真实解包",
                summary=f"[dry_run] 将解包 {archive} -> {output_dir}",
                data={"output_dir": output_dir, "mock": True},
            )
        try:
            import zipfile  # lazy（stdlib）
            if not os.path.isfile(archive):
                return ExecResult(
                    action=Action(type="zip_extract", params=params),
                    performed=False, blocked=True,
                    reason=f"压缩包不存在: {archive}",
                    summary="[错误] zip_extract 压缩包不存在",
                )
            os.makedirs(output_dir, exist_ok=True)
            with zipfile.ZipFile(archive, "r") as zf:
                zf.extractall(output_dir)
                names = zf.namelist()
        except Exception as e:
            return ExecResult(
                action=Action(type="zip_extract", params=params),
                performed=False, blocked=True,
                reason=f"解包失败：{e}", error=str(e),
                summary="[错误] zip_extract 失败",
            )
        return ExecResult(
            action=Action(type="zip_extract", params=params),
            performed=True, blocked=False,
            summary=f"[执行] zip_extract 解出 {len(names)} 个条目 -> {output_dir}",
            data={"output_dir": output_dir, "entries": len(names)},
        )
