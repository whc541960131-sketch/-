"""流程打包 / 导入导出（F043）：自包含 .sbot 单文件格式。

把若干工作流（及其关联模板）打包进一个 `.sbot` 文件（ZIP 归档，标准库 zipfile，
无额外依赖），支持在另一台机器 / 实例上一键导入还原——即"流程随身带走"。

设计分层：
1) 纯数据函数 ``build_bundle`` / ``parse_bundle``：只依赖 zipfile + json，
   不碰 DB / CanvasAPI，可独立单测、可往返验证。
2) 适配层 ``export_bundle`` / ``import_bundle``：对接 CanvasAPI / TemplateMarket
   鸭子类型（不反向依赖具体实现）。

安全：
- 打包时文件名做 slug 清洗（仅保留 ``[A-Za-z0-9._-]``）。
- 解包时先整体校验所有成员名，拒绝任何含 ``..`` / 绝对路径的成员。
- 只读取 ``workflows/`` 与 ``templates/`` 前缀下的条目，绝不信任 manifest 里
  写的路径——从根本上杜绝 zip-slip 越界写。
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

BUNDLE_FORMAT = "shadowbot-bundle"
BUNDLE_VERSION = 1


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------
def _slug(name: str) -> str:
    """把任意 id / name 清洗成安全文件名（仅保留 ``[A-Za-z0-9._-]``），空则兜底。"""
    s = re.sub(r"[^A-Za-z0-9._-]", "_", name or "")
    s = s.strip("._-")
    return s or "untitled"


def _unique(slug: str, seen: set) -> str:
    """在 ``seen`` 内保证 slug 唯一（碰撞则追加 ``_2``/``_3``...）。"""
    base = slug
    i = 2
    while slug in seen:
        slug = f"{base}_{i}"
        i += 1
    seen.add(slug)
    return slug


def _safe_member_names(zf: zipfile.ZipFile) -> None:
    """校验 zip 成员名安全（拒绝对路径 / ``..`` / 空）。不返回，非法即抛 ValueError。"""
    for name in zf.namelist():
        if not name or name.startswith(("/", "\\")):
            raise ValueError(f"非法的归档成员名: {name!r}")
        parts = name.replace("\\", "/").split("/")
        if any(p == ".." for p in parts):
            raise ValueError(f"非法的归档成员名: {name!r}")


# ---------------------------------------------------------------------------
# 1) 纯数据函数：构建 / 解析（可独立单测、可往返验证）
# ---------------------------------------------------------------------------
def build_bundle(
    workflows: List[Dict[str, Any]],
    templates: Optional[List[Dict[str, Any]]] = None,
    *,
    name: Optional[str] = None,
) -> bytes:
    """把工作流列表 + 模板列表打包成 ``.sbot`` 字节（ZIP）。

    ``workflows`` 每个元素是 ``export_workflow()`` 风格 dict（至少含 ``id``/``name``/``flow``）。
    ``templates`` 每个元素是 ``vars(TemplateRecord)`` 风格 dict（至少含 ``name``/``workflow``）。
    返回可直接写盘或经 HTTP 下载的字节。
    """
    workflows = workflows or []
    templates = templates or []
    manifest = {
        "format": BUNDLE_FORMAT,
        "version": BUNDLE_VERSION,
        "name": name or "shadowbot-bundle",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        # 以下两项仅作信息展示；解析时不依赖它们定位文件
        "workflow_ids": [str(w.get("id", "")) for w in workflows],
        "template_names": [str(t.get("name", "")) for t in templates],
    }
    seen_wf: set = set()
    seen_tpl: set = set()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)
        )
        for wf in workflows:
            wid = _unique(_slug(str(wf.get("id", "wf"))), seen_wf)
            zf.writestr(f"workflows/{wid}.json", json.dumps(wf, ensure_ascii=False))
        for tpl in templates:
            tid = _unique(_slug(str(tpl.get("name", "tpl"))), seen_tpl)
            zf.writestr(f"templates/{tid}.json", json.dumps(tpl, ensure_ascii=False))
    return buf.getvalue()


def parse_bundle(data: bytes) -> Dict[str, Any]:
    """解析 ``.sbot`` 字节，返回 ``{manifest, workflows:[...], templates:[...]}``。

    只读取 ``workflows/`` 与 ``templates/`` 前缀下的成员（不信任 manifest 里的路径），
    且成员名经 ``_safe_member_names`` 校验，杜绝 zip-slip。
    """
    if not data:
        raise ValueError("空归档")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile:
        raise ValueError("不是合法的 .sbot 归档（ZIP 解析失败）")
    with zf:
        _safe_member_names(zf)  # 先整体校验，拒绝对抗样本
        names = set(zf.namelist())
        if "manifest.json" not in names:
            raise ValueError("归档缺少 manifest.json")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest.get("format") != BUNDLE_FORMAT:
            raise ValueError(f"未知的归档格式: {manifest.get('format')!r}")
        workflows: List[Dict[str, Any]] = []
        templates: List[Dict[str, Any]] = []
        for n in zf.namelist():
            if n.startswith("workflows/") and n.endswith(".json") and n != "workflows/":
                workflows.append(json.loads(zf.read(n).decode("utf-8")))
            elif n.startswith("templates/") and n.endswith(".json") and n != "templates/":
                templates.append(json.loads(zf.read(n).decode("utf-8")))
    return {"manifest": manifest, "workflows": workflows, "templates": templates}


# ---------------------------------------------------------------------------
# 2) 适配层：对接 CanvasAPI / TemplateMarket（鸭子类型）
# ---------------------------------------------------------------------------
@dataclass
class ImportResult:
    """导入结果。``workflows`` 为 原 id → 新 id 映射（overwrite 时原 id 不变）。"""

    workflows: Dict[str, str] = field(default_factory=dict)
    templates: List[str] = field(default_factory=list)
    skipped_templates: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflows": self.workflows,
            "templates": self.templates,
            "skipped_templates": self.skipped_templates,
            "success": True,
        }


def export_bundle(
    canvas_api,
    workflow_ids: List[str],
    *,
    template_market=None,
    include_templates: bool = True,
    template_names: Optional[List[str]] = None,
    name: Optional[str] = None,
) -> bytes:
    """从 CanvasAPI + TemplateMarket 导出 ``.sbot`` 字节。

    ``workflow_ids`` 要打包的工作流 id 列表（缺失的静默跳过）。
    ``template_market`` 可选 TemplateMarket 实例；``include_templates`` 时把
    指定（``template_names``）/ 全部模板一起打包。
    """
    if isinstance(workflow_ids, str):
        workflow_ids = [workflow_ids]
    workflows = []
    for wid in workflow_ids:
        wf = canvas_api.export_workflow(wid)
        if wf is not None:
            workflows.append(wf)
    templates = []
    if include_templates and template_market is not None:
        if template_names is None:
            recs = template_market.list_templates()
        else:
            recs = [template_market.get_template(t) for t in template_names]
        for rec in recs:
            if rec is None:
                continue
            # TemplateRecord → dict（兼容 vars() 或 to_dict）
            templates.append(vars(rec) if not hasattr(rec, "to_dict") else rec.to_dict())
    return build_bundle(workflows, templates, name=name)


def import_bundle(
    data: bytes,
    *,
    canvas_api,
    template_market=None,
    overwrite: bool = False,
) -> ImportResult:
    """把 ``.sbot`` 字节导入到 CanvasAPI + TemplateMarket。

    ``overwrite=True``：工作流原 id 已存在则更新（幂等重导）；模板同名则覆盖。
    ``overwrite=False``：工作流新建（新 id）；模板已存在则跳过（记入 ``skipped_templates``）。
    """
    parsed = parse_bundle(data)
    result = ImportResult()
    for wf in parsed["workflows"]:
        orig_id = wf.get("id")
        if (
            overwrite
            and orig_id
            and canvas_api.get_workflow(orig_id) is not None
        ):
            ok = canvas_api.update_workflow(
                orig_id,
                {"name": wf.get("name", "导入的工作流"), "flow": wf.get("flow", {})},
            )
            new_id = orig_id if ok else canvas_api.import_workflow(wf)
        else:
            new_id = canvas_api.import_workflow(wf)
        if orig_id:
            result.workflows[orig_id] = new_id
    if template_market is not None:
        for tpl in parsed["templates"]:
            tname = tpl.get("name")
            if tname is None:
                continue
            if (not overwrite) and template_market.get_template(tname) is not None:
                result.skipped_templates.append(tname)
                continue
            template_market.save_template(
                tname,
                tpl.get("workflow", {}),
                tags=tpl.get("tags", []) or [],
                source=tpl.get("source", "bundle"),
                description=tpl.get("description", ""),
            )
            result.templates.append(tname)
    return result
