"""动作原语 Schema —— AI 影刀的"原子动作词汇表"。

本模块是 planner（F001）、guardrails（F003）、executor（F002）三层的**唯一事实来源**。
所有动作类型、参数、危险标记在此集中定义，避免 schema 漂移。

迁移自知识库概念：
  - 「原子动作词汇表」：复杂操作拆为不可再分的原子单元，是组合基础。
  - 「LLM 动作黑名单安全校验」：动作类型本身是白名单，参数级危险由 guardrails 兜底。

动作类型（与主理人裁决一致）：
  click{x,y} / double_click{x,y} / right_click{x,y}
  type_text{text}
  key_press{key}            # 如 'enter'、'ctrl+c'
  screenshot{}             # 返回 base64 供 LLM 看
  wait{seconds}
  open_app{name}
  scroll{dx,dy}
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# 动作类型定义表（原子动作词汇表）
# ---------------------------------------------------------------------------
# dangerous=True 表示「高危动作」，guardrails 必须二次人工确认后才放行。
ACTION_TYPES: List[Dict[str, Any]] = [
    {"type": "click", "params": {"x": int, "y": int}, "required": ["x", "y"], "dangerous": False,
     "desc": "在屏幕绝对坐标 (x,y) 左键单击"},
    {"type": "double_click", "params": {"x": int, "y": int}, "required": ["x", "y"], "dangerous": False,
     "desc": "在屏幕绝对坐标 (x,y) 左键双击"},
    {"type": "right_click", "params": {"x": int, "y": int}, "required": ["x", "y"], "dangerous": False,
     "desc": "在屏幕绝对坐标 (x,y) 右键单击"},
    {"type": "type_text", "params": {"text": str}, "required": ["text"], "dangerous": False,
     "desc": "在当前焦点处输入文本"},
    {"type": "key_press", "params": {"key": str}, "required": ["key"], "dangerous": False,
     "desc": "按下键盘按键或组合键，如 'enter' 或 'ctrl+c'"},
    {"type": "screenshot", "params": {}, "required": [], "dangerous": False,
     "desc": "对当前屏幕截图，返回 base64 PNG（供 LLM 视觉观测）"},
    {"type": "wait", "params": {"seconds": (int, float)}, "required": ["seconds"], "dangerous": False,
     "desc": "等待指定秒数"},
    {"type": "open_app", "params": {"name": str}, "required": ["name"], "dangerous": False,
     "desc": "打开指定名称的应用程序"},
    {"type": "scroll", "params": {"dx": int, "dy": int}, "required": ["dx", "dy"], "dangerous": False,
     "desc": "滚动鼠标滚轮，dy 为正向下滚、为负向上滚，dx 为横向"},
    # ---- 浏览器自动化 (F015) ----
    {"type": "browser_navigate", "params": {"url": str}, "required": ["url"], "dangerous": False,
     "desc": "在浏览器中打开指定网页"},
    {"type": "browser_click", "params": {"x": int, "y": int}, "required": ["x", "y"], "dangerous": False,
     "desc": "在浏览器中点击指定坐标"},
    {"type": "browser_type", "params": {"text": str}, "required": ["text"], "dangerous": False,
     "desc": "在浏览器当前焦点输入文本"},
    {"type": "browser_screenshot", "params": {}, "required": [], "dangerous": False,
     "desc": "截取当前浏览器页面"},
    {"type": "browser_wait", "params": {"seconds": (int, float)}, "required": ["seconds"], "dangerous": False,
     "desc": "在浏览器中等待指定秒数"},
    {"type": "browser_scroll", "params": {"dx": int, "dy": int}, "required": ["dx", "dy"], "dangerous": False,
     "desc": "在浏览器中滚动页面"},
    {"type": "browser_extract_text", "params": {"selector": str}, "required": [], "dangerous": False,
     "desc": "提取浏览器页面中的文本内容"},
    # ---- Excel/CSV (F016) ----
    {"type": "excel_read", "params": {"path": str, "sheet": str, "delimiter": str, "has_header": bool}, "required": ["path"], "dangerous": False,
     "desc": "读取 Excel/CSV 文件内容"},
    {"type": "excel_write", "params": {"path": str, "headers": list, "rows": list, "sheet": str}, "required": ["path", "headers", "rows"], "dangerous": False,
     "desc": "写入数据到 Excel/CSV 文件"},
    # ---- HTTP (F017) ----
    {"type": "http_request", "params": {"method": str, "url": str, "headers": dict, "body": str, "timeout": int}, "required": ["method", "url"], "dangerous": False,
     "desc": "发送 HTTP 请求"},
    {"type": "http_get", "params": {"url": str, "headers": dict}, "required": ["url"], "dangerous": False,
     "desc": "发送 HTTP GET 请求"},
    {"type": "http_post", "params": {"url": str, "body": str, "headers": dict}, "required": ["url"], "dangerous": False,
     "desc": "发送 HTTP POST 请求"},
    {"type": "http_put", "params": {"url": str, "body": str, "headers": dict}, "required": ["url"], "dangerous": False,
     "desc": "发送 HTTP PUT 请求"},
    {"type": "http_delete", "params": {"url": str, "headers": dict}, "required": ["url"], "dangerous": False,
     "desc": "发送 HTTP DELETE 请求"},
    # ---- 文件系统 (F019) ----
    {"type": "fs_read", "params": {"path": str, "encoding": str}, "required": ["path"], "dangerous": False,
     "desc": "读取文件内容"},
    {"type": "fs_write", "params": {"path": str, "content": str, "encoding": str}, "required": ["path", "content"], "dangerous": False,
     "desc": "写入内容到文件"},
    {"type": "fs_append", "params": {"path": str, "content": str}, "required": ["path", "content"], "dangerous": False,
     "desc": "追加内容到文件末尾"},
    {"type": "fs_copy", "params": {"src": str, "dst": str}, "required": ["src", "dst"], "dangerous": False,
     "desc": "复制文件"},
    {"type": "fs_move", "params": {"src": str, "dst": str}, "required": ["src", "dst"], "dangerous": False,
     "desc": "移动/重命名文件"},
    {"type": "fs_delete", "params": {"path": str}, "required": ["path"], "dangerous": True,
     "desc": "删除文件（高危：不可逆）"},
    {"type": "fs_list", "params": {"path": str}, "required": ["path"], "dangerous": False,
     "desc": "列出目录中的文件"},
    {"type": "fs_mkdir", "params": {"path": str}, "required": ["path"], "dangerous": False,
     "desc": "创建目录"},
    {"type": "fs_exists", "params": {"path": str}, "required": ["path"], "dangerous": False,
     "desc": "检查文件/目录是否存在"},
    {"type": "fs_info", "params": {"path": str}, "required": ["path"], "dangerous": False,
     "desc": "获取文件/目录详细信息（大小、修改时间、类型）"},
    # ---- 元素级 UI 自动化 (F027) —— 消费 F025 无障碍树 + F026 选择器 ----
    # selector 必须是 dict（object），由 uia_selector.parse_selector 解析；
    # bounds 为可选 [x0,y0,x1,y1] 屏幕边界，越界拒绝。
    {"type": "ui_click_element", "params": {"selector": dict, "button": str, "bounds": list}, "required": ["selector"], "dangerous": False,
     "desc": "按语义选择器点击桌面元素（button=click/double/right）"},
    {"type": "ui_set_text", "params": {"selector": dict, "text": str, "bounds": list}, "required": ["selector", "text"], "dangerous": False,
     "desc": "在选中的元素中输入文本"},
    {"type": "ui_get_text", "params": {"selector": dict, "bounds": list}, "required": ["selector"], "dangerous": False,
     "desc": "读取选中元素的文本/值（供下游 {{nodes.<id>.output}} 引用）"},
    {"type": "ui_wait_element", "params": {"selector": dict, "timeout": (int, float), "state": str, "bounds": list}, "required": ["selector"], "dangerous": False,
     "desc": "等待元素出现/消失（state=present/absent）"},
    # ---- 窗口管理 (F028) ----
    {"type": "ui_activate_window", "params": {"window": str}, "required": ["window"], "dangerous": False,
     "desc": "激活/聚焦指定窗口（置于前台）"},
    {"type": "ui_minimize_window", "params": {"window": str}, "required": ["window"], "dangerous": False,
     "desc": "最小化指定窗口"},
    {"type": "ui_maximize_window", "params": {"window": str}, "required": ["window"], "dangerous": False,
     "desc": "最大化指定窗口"},
    {"type": "ui_close_window", "params": {"window": str}, "required": ["window"], "dangerous": False,
     "desc": "关闭指定窗口"},
    {"type": "ui_list_windows", "params": {}, "required": [], "dangerous": False,
     "desc": "枚举当前所有顶层窗口名称列表"},
    {"type": "ui_wait_window", "params": {"window": str, "state": str, "timeout": (int, float)}, "required": ["window"], "dangerous": False,
     "desc": "等待窗口出现/消失（state=present/absent）"},
    # ---- 模板匹配定位 (F029) —— 像素级定位通道，与 UIA 树互补 ----
    {"type": "ui_template_match", "params": {"template": str, "threshold": float, "region": list, "screenshot": str}, "required": ["template"], "dangerous": False,
     "desc": "在截图里查找模板图像，返回匹配坐标（像素级定位，供后续点击动作消费）"},
    {"type": "ui_pick", "params": {"x": int, "y": int, "capture_template": bool}, "required": ["x", "y"], "dangerous": False,
     "desc": "给定屏幕坐标反查其下最内层元素，生成可复用选择器（拾取器）；可选截取元素区域模板"},
    # ---- 剪贴板 / 对话框 / 通知节点 (F032) —— GUI 辅助，dry_run 确定性，真实模式 lazy import ----
    {"type": "clipboard_read", "params": {}, "required": [], "dangerous": False,
     "desc": "读取系统剪贴板文本（返回字符串，供下游 {{nodes.<id>.output}} 引用）"},
    {"type": "clipboard_write", "params": {"text": str}, "required": ["text"], "dangerous": False,
     "desc": "把文本写入系统剪贴板"},
    {"type": "msgbox", "params": {"title": str, "message": str, "buttons": str}, "required": ["message"], "dangerous": False,
     "desc": "弹出消息对话框（title/message/buttons=ok|yesno|okcancel），返回点击按钮"},
    {"type": "input_dialog", "params": {"title": str, "prompt": str, "default": str}, "required": ["prompt"], "dangerous": False,
     "desc": "弹出输入对话框，返回用户输入字符串（供下游 {{nodes.<id>.output}} 引用）"},
    {"type": "notify", "params": {"title": str, "message": str, "timeout": int}, "required": ["message"], "dangerous": False,
     "desc": "发送系统通知（toast）"},
    # ---- 子流程 (F033) —— 引用另一工作流，参数映射传入/传出，循环嵌套深度限制 ----
    {"type": "subflow", "params": {"workflow_id": str, "inputs": dict, "outputs": dict, "max_depth": int}, "required": ["workflow_id"], "dangerous": False,
     "desc": "调用另一个工作流（子流程）：inputs 映射父变量→子变量，outputs 映射子变量→父；嵌套深度受限"},
    # ---- 浏览器 DOM 级自动化 (F035) —— Playwright 通道，CSS/XPath 选择器 ----
    {"type": "browser_dom_click", "params": {"selector": str, "selector_type": str, "url": str}, "required": ["selector"], "dangerous": False,
     "desc": "用 CSS/XPath 选择器在网页点击元素（DOM 级，比坐标稳健）"},
    {"type": "browser_dom_fill", "params": {"selector": str, "value": str, "selector_type": str, "url": str}, "required": ["selector", "value"], "dangerous": False,
     "desc": "用 CSS/XPath 选择器在网页输入框填充文本"},
    {"type": "browser_dom_extract", "params": {"selector": str, "selector_type": str, "url": str}, "required": ["selector"], "dangerous": False,
     "desc": "用 CSS/XPath 选择器提取网页元素文本（返回字符串，供下游 {{nodes.<id>.output}} 引用）"},
    # ---- 办公节点包 (F036) —— Word / PDF / 邮件，lazy import python-docx/pypdf/smtplib/imaplib ----
    {"type": "word_read", "params": {"path": str}, "required": ["path"], "dangerous": False,
     "desc": "读取 Word 文档文本（返回字符串，供下游 {{nodes.<id>.output}} 引用）"},
    {"type": "word_write", "params": {"path": str, "content": str}, "required": ["path", "content"], "dangerous": False,
     "desc": "把文本写入 Word 文档"},
    {"type": "pdf_read", "params": {"path": str}, "required": ["path"], "dangerous": False,
     "desc": "读取 PDF 文档文本（返回字符串，供下游 {{nodes.<id>.output}} 引用）"},
    {"type": "mail_send", "params": {"to": str, "subject": str, "body": str, "smtp_server": str, "smtp_user": str, "smtp_password": str, "smtp_port": int}, "required": ["to"], "dangerous": False,
     "desc": "通过 SMTP 发送邮件"},
    {"type": "mail_read", "params": {"imap_server": str, "user": str, "password": str, "mailbox": str}, "required": ["imap_server", "user", "password"], "dangerous": False,
     "desc": "通过 IMAP 读取邮件列表"},
    # ---- 本地 OCR (F037) —— RapidOCR 通道，从图片路径/base64 识别文本 ----
    {"type": "ocr_read", "params": {"image_path": str, "image_b64": str, "language": str, "region": list}, "required": [], "dangerous": False,
     "desc": "从图片中识别文本（支持本地文件路径或 base64 编码），返回 text/blocks/confidence。可选 region 限定识别区域"},
    # ---- 数据库 (F038) —— 连接数据库执行 SQL（sqlite 标准库，mysql/postgres lazy import 驱动） ----
    {"type": "db_query", "params": {"dialect": str, "path": str, "dsn": str, "host": str, "port": int, "user": str, "password": str, "database": str, "sql": str}, "required": ["sql"], "dangerous": False,
     "desc": "在数据库中执行查询（SELECT），返回 rows/columns（供下游 {{nodes.<id>.output}} 引用）"},
    {"type": "db_execute", "params": {"dialect": str, "path": str, "dsn": str, "host": str, "port": int, "user": str, "password": str, "database": str, "sql": str}, "required": ["sql"], "dangerous": False,
     "desc": "在数据库中执行写操作（INSERT/UPDATE/DELETE），返回 affected 行数"},
    {"type": "db_insert", "params": {"dialect": str, "path": str, "dsn": str, "host": str, "port": int, "user": str, "password": str, "database": str, "table": str, "rows": list}, "required": ["table", "rows"], "dangerous": False,
     "desc": "向指定表批量插入行（rows 为 dict 列表），返回 inserted 行数"},
    {"type": "db_transaction", "params": {"dialect": str, "path": str, "dsn": str, "host": str, "port": int, "user": str, "password": str, "database": str, "statements": list}, "required": ["statements"], "dangerous": False,
     "desc": "在一个事务中顺序执行多条 SQL，全部成功才提交，任一失败则回滚"},
    # ---- FTP / SFTP (F039) —— 文件传输（FTP 标准库，SFTP lazy import paramiko） ----
    {"type": "ftp_upload", "params": {"host": str, "port": int, "user": str, "password": str, "local_path": str, "remote_path": str, "timeout": int}, "required": ["host", "local_path", "remote_path"], "dangerous": False,
     "desc": "通过 FTP 上传本地文件到远端"},
    {"type": "ftp_download", "params": {"host": str, "port": int, "user": str, "password": str, "local_path": str, "remote_path": str, "timeout": int}, "required": ["host", "local_path", "remote_path"], "dangerous": False,
     "desc": "通过 FTP 下载远端文件到本地"},
    {"type": "ftp_list", "params": {"host": str, "port": int, "user": str, "password": str, "remote_dir": str, "timeout": int}, "required": ["host"], "dangerous": False,
     "desc": "列举 FTP 远端目录条目"},
    {"type": "sftp_upload", "params": {"host": str, "port": int, "user": str, "password": str, "local_path": str, "remote_path": str}, "required": ["host", "local_path", "remote_path"], "dangerous": False,
     "desc": "通过 SFTP 上传本地文件到远端"},
    {"type": "sftp_download", "params": {"host": str, "port": int, "user": str, "password": str, "local_path": str, "remote_path": str}, "required": ["host", "local_path", "remote_path"], "dangerous": False,
     "desc": "通过 SFTP 下载远端文件到本地"},
    # ---- SSH (F039) —— 远程命令与文件收发（lazy import paramiko） ----
    {"type": "ssh_run", "params": {"host": str, "port": int, "user": str, "password": str, "command": str, "timeout": int}, "required": ["host", "command"], "dangerous": True,
     "desc": "在远程主机执行命令（高风险，需人工确认），返回 stdout/stderr/exit_code"},
    {"type": "ssh_upload", "params": {"host": str, "port": int, "user": str, "password": str, "local_path": str, "remote_path": str}, "required": ["host", "local_path", "remote_path"], "dangerous": False,
     "desc": "通过 SCP 上传本地文件到远端"},
    {"type": "ssh_download", "params": {"host": str, "port": int, "user": str, "password": str, "local_path": str, "remote_path": str}, "required": ["host", "local_path", "remote_path"], "dangerous": False,
     "desc": "通过 SCP 从远端下载文件到本地"},
    # ---- 手机自动化 / ADB (F040) —— 安卓设备控制（adb 命令行） ----
    {"type": "adb_collect_market", "params": {"device": str, "count": int, "output": str, "brand": str, "resume_market": bool, "today_only": bool},
     "required": [], "dangerous": False, "desc": "采集奢当家同行市场爱马仕箱包"},
    {"type": "adb_tap", "params": {"device": str, "x": int, "y": int}, "required": ["x", "y"], "dangerous": False,
     "desc": "在安卓设备屏幕坐标 (x,y) 点击"},
    {"type": "adb_input_text", "params": {"device": str, "text": str}, "required": ["text"], "dangerous": False,
     "desc": "向安卓设备当前焦点输入文本"},
    {"type": "adb_swipe", "params": {"device": str, "x1": int, "y1": int, "x2": int, "y2": int, "duration": int}, "required": ["x1", "y1", "x2", "y2"], "dangerous": False,
     "desc": "在安卓设备从 (x1,y1) 滑动到 (x2,y2)"},
    {"type": "adb_screenshot", "params": {"device": str, "path": str}, "required": ["path"], "dangerous": False,
     "desc": "截取安卓设备屏幕并保存到本地 path"},
    {"type": "adb_install", "params": {"device": str, "apk_path": str}, "required": ["apk_path"], "dangerous": False,
     "desc": "向安卓设备安装 APK"},
    {"type": "adb_launch", "params": {"device": str, "package": str, "activity": str}, "required": ["package"], "dangerous": False,
     "desc": "启动安卓设备上的 App（package 或 package/activity）"},
    # ---- 远程桌面 / RDP (F041) —— Windows mstsc.exe 连接（高风险，需人工确认） ----
    {"type": "rdp_connect", "params": {"host": str, "user": str, "password": str}, "required": ["host"], "dangerous": True,
     "desc": "连接 Windows 远程桌面（mstsc.exe），凭据由系统凭据管理器提供（高风险，需人工确认）"},
    # ---- AI 智能元素定位 (GW1.3) —— 自然语言描述 → UI 元素坐标 ----
    {"type": "ai_locate", "params": {"desc": str, "method": str, "screenshot_b64": str}, "required": ["desc"], "dangerous": False,
     "desc": "用自然语言描述定位 UI 元素（method: uia/vision/auto），返回 {x, y, confidence}"},
    # ---- 数据与时间工具 (GW5) —— 纯标准库，输出写入变量供下游引用 ----
    {"type": "get_time", "params": {"format": str}, "required": [], "dangerous": False,
     "desc": "获取当前时间字符串（format 默认 %Y-%m-%d %H:%M:%S），输出到变量"},
    {"type": "get_date", "params": {"format": str}, "required": [], "dangerous": False,
     "desc": "获取当前日期字符串（format 默认 %Y-%m-%d），输出到变量"},
    {"type": "is_workday", "params": {"date": str}, "required": [], "dangerous": False,
     "desc": "判断给定日期（可空=今天）是否为工作日，输出 True/False"},
    {"type": "log_print", "params": {"level": str, "message": str}, "required": ["message"], "dangerous": False,
     "desc": "打印日志到控制台并写入节点日志（level=info/warn/error，message 支持 {var} 模板）"},
    # ---- 数据工具集（GW5.3）—— JSON/正则/编码/压缩，纯标准库 ----
    {"type": "json_parse", "params": {"text": str}, "required": ["text"], "dangerous": False,
     "desc": "解析 JSON 字符串为对象/数组，输出到变量"},
    {"type": "json_dump", "params": {"value": dict, "pretty": bool}, "required": ["value"], "dangerous": False,
     "desc": "把对象/数组序列化为 JSON 字符串，输出到变量"},
    {"type": "regex_match", "params": {"pattern": str, "text": str, "group": int}, "required": ["pattern", "text"], "dangerous": False,
     "desc": "正则匹配返回捕获组（group=-1 返回全部捕获组）"},
    {"type": "regex_replace", "params": {"pattern": str, "replacement": str, "text": str}, "required": ["pattern", "replacement", "text"], "dangerous": False,
     "desc": "正则替换文本中的匹配片段"},
    {"type": "base64_encode", "params": {"text": str}, "required": ["text"], "dangerous": False,
     "desc": "把文本 base64 编码"},
    {"type": "base64_decode", "params": {"text": str}, "required": ["text"], "dangerous": False,
     "desc": "把 base64 文本解码为原始字符串"},
    {"type": "zip_archive", "params": {"source": str, "output": str}, "required": ["source", "output"], "dangerous": False,
     "desc": "把文件/目录打包为 zip 压缩包"},
    {"type": "zip_extract", "params": {"archive": str, "output_dir": str}, "required": ["archive", "output_dir"], "dangerous": False,
     "desc": "解压 zip 压缩包到目标目录"},
    # ---- 数据抓取（GW6.1）—— 网页表格/列表 → 结构化数据 ----
    {"type": "web_scrape", "params": {"url": str, "selector": str, "type": str, "limit": int}, "required": ["url"], "dangerous": False,
     "desc": "抓取网页表格/列表/自定义内容为结构化数据（type=table/list/custom），输出到变量"},
    # ---- AI 大语言模型（GW6.2）—— 纯文本补全节点 ----
    {"type": "ai_call", "params": {"model": str, "prompt": str, "system": str, "temperature": float, "max_tokens": int}, "required": ["prompt"], "dangerous": False,
     "desc": "调用大模型完成文本任务（prompt 必填，system 可选），返回文本并写入变量"},
]

# 类型名 -> 定义 的索引
_ACTION_INDEX: Dict[str, Dict[str, Any]] = {a["type"]: a for a in ACTION_TYPES}

# 允许的动作类型白名单（guardrails 直接复用）
ALLOWED_ACTION_TYPES = frozenset(_ACTION_INDEX.keys())


@dataclass
class Action:
    """一个结构化动作实例。"""
    type: str
    params: Dict[str, Any] = field(default_factory=dict)
    # 可选：来源快照（用于 dry_run 回显 / 重放）
    raw: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {"type": self.type, "params": self.params}


class ActionValidationError(ValueError):
    """动作不合法（类型不在白名单 / 缺参数 / 类型不匹配）。"""


def _coerce(value: Any, expected: Any) -> Any:
    """把 JSON 解析出的原始值向期望类型对齐。"""
    if expected is int:
        if isinstance(value, bool):
            raise ActionValidationError("布尔值不能当作 int")
        if isinstance(value, (int, float)):
            return int(value)
        raise ActionValidationError(f"期望 int，得到 {type(value).__name__}")
    if expected is float:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        raise ActionValidationError(f"期望 float，得到 {type(value).__name__}")
    if expected is str:
        if isinstance(value, str):
            return value
        raise ActionValidationError(f"期望 str，得到 {type(value).__name__}")
    if expected is bool:
        if isinstance(value, bool):
            return value
        raise ActionValidationError(f"期望 bool，得到 {type(value).__name__}")
    if expected is list:
        if isinstance(value, list):
            return value
        # 容错：str 变单元素列表
        if isinstance(value, str):
            return [value]
        raise ActionValidationError(f"期望 list，得到 {type(value).__name__}")
    if expected is dict:
        if isinstance(value, dict):
            return value
        raise ActionValidationError(f"期望 dict，得到 {type(value).__name__}")
    # 允许多类型（如 seconds: (int, float)）
    if isinstance(expected, tuple):
        for t in expected:
            try:
                return _coerce(value, t)
            except ActionValidationError:
                continue
        raise ActionValidationError(f"期望 {expected}，得到 {type(value).__name__}")
    return value


def validate_action(action: Dict[str, Any]) -> Action:
    """校验并归一化一个原始动作 dict，返回 Action 实例。

    这就是「动作 Schema 强校验」，对应共识报告风险项
    「模型幻觉产生非法动作序列 —— 动作 schema 强校验 + 执行前 dry-run 检查」。
    """
    if not isinstance(action, dict):
        raise ActionValidationError(f"动作必须是 dict，得到 {type(action).__name__}")
    atype = action.get("type")
    if not isinstance(atype, str):
        raise ActionValidationError("动作缺少字符串 type 字段")
    if atype not in ALLOWED_ACTION_TYPES:
        raise ActionValidationError(
            f"未知动作类型 '{atype}'，不在白名单 {sorted(ALLOWED_ACTION_TYPES)}"
        )
    spec = _ACTION_INDEX[atype]
    raw_params = action.get("params") or {}
    if not isinstance(raw_params, dict):
        raise ActionValidationError("params 必须是 dict")

    out: Dict[str, Any] = {}
    for req in spec["required"]:
        if req not in raw_params:
            raise ActionValidationError(f"动作 '{atype}' 缺少必填参数 '{req}'")
    for pname, pval in raw_params.items():
        if pname not in spec["params"]:
            raise ActionValidationError(f"动作 '{atype}' 存在未定义参数 '{pname}'")
        out[pname] = _coerce(pval, spec["params"][pname])
    return Action(type=atype, params=out, raw=action)


def is_dangerous_type(atype: str) -> bool:
    """该动作类型本身是否标记为高危。"""
    spec = _ACTION_INDEX.get(atype)
    return bool(spec and spec.get("dangerous"))


# ---------------------------------------------------------------------------
# 生成 LLM function-calling 用的 tools schema
# ---------------------------------------------------------------------------
def _json_type(py_type: Any) -> str:
    if py_type is int:
        return "integer"
    if py_type is float:
        return "number"
    if py_type is str:
        return "string"
    if py_type is bool:
        return "boolean"
    if py_type is list:
        return "array"
    if py_type is dict:
        return "object"
    if isinstance(py_type, tuple):
        # 多类型取第一个作为主类型（int/float 场景）
        return _json_type(py_type[0])
    return "string"


def build_tool_schema() -> List[Dict[str, Any]]:
    """把 ACTION_TYPES 编译成 OpenAI function-calling 的 tools 列表。

    每个动作一个 function，planner 调用 LLM 时一次性注册全部原子动作。
    """
    tools = []
    for a in ACTION_TYPES:
        props = {}
        for pname, ptype in a["params"].items():
            props[pname] = {
                "type": _json_type(ptype),
                "description": f"{a['type']} 的 {pname} 参数",
            }
        tools.append({
            "type": "function",
            "function": {
                "name": a["type"],
                "description": a["desc"],
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": list(a["required"]),
                },
            },
        })
    return tools


def normalize_plan(raw_actions: List[Dict[str, Any]]) -> List[Action]:
    """把 LLM 返回的原始动作列表归一化为 Action 列表，任一非法即抛错。"""
    return [validate_action(a) for a in raw_actions]

