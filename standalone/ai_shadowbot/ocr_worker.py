"""F037 本地 OCR worker（RapidOCR 通道）。

与 browser/excel/http/fs/gui/ui worker 同构：引擎按 OCR_ACTIONS 集合路由。

设计铁律（与 F025~F030、F032、F036 一致）：
- **dry_run**：返回确定性 mock 结果，绝不 import RapidOCR/opencv。
- **真实模式**：lazy import rapidocr_onnxruntime，依赖缺失抛 RuntimeError 不静默降级。
- **输入**：图片路径（本地文件）或 base64 编码字符串；也可通过 observer 获取当前截图。

本模块纯新增，不改动任何既有文件的逻辑（除 actions.py 注册 + engine 路由）。
"""
from __future__ import annotations

import base64
import os
from typing import Any, Dict, List, Optional, Tuple

from ai_shadowbot.actions import Action
from ai_shadowbot.executor import ExecResult

# 本 worker 负责的动作集合（引擎据此路由）
OCR_ACTIONS = frozenset({
    "ocr_read",
})


def _image_from_path(path: str) -> Any:
    """从文件路径加载图片为 numpy 数组（BGR）。"""
    import cv2
    if not os.path.isfile(path):
        raise FileNotFoundError(f"图片文件不存在: {path}")
    img = cv2.imread(path)
    if img is None:
        raise ValueError(f"无法解码图片: {path}")
    return img


def _image_from_base64(b64: str) -> Any:
    """从 base64 字符串解码为 numpy 数组（BGR）。"""
    import cv2
    import numpy as np
    raw = base64.b64decode(b64)
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("无法解码 base64 图片")
    return img


class OCRWorker:
    """本地 OCR 文字识别 worker（RapidOCR 通道）。

    Attributes:
        _engine: lazily initialized RapidOCR instance (None until first real execute).
    """

    def __init__(self):
        self._engine: Any = None  # RapidOCR instance, lazy init

    def _get_engine(self) -> Any:
        """Lazy import + initialize RapidOCR（只在实际使用时加载 ONNX 模型）。"""
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR
            self._engine = RapidOCR()
        return self._engine

    def execute(self, action_type: str, params: dict, dry_run: bool) -> ExecResult:
        """执行 OCR 动作，返回 ExecResult。"""
        if action_type == "ocr_read":
            return self._do_ocr_read(params, dry_run)
        return ExecResult(
            action=Action(type=action_type, params=params),
            performed=False, blocked=True,
            reason=f"未知 OCR 动作：{action_type}",
            summary=f"[错误] 未知 OCR 动作 {action_type}",
        )

    # ------------------------------------------------------------------
    # ocr_read — 从图片中识别全部文本
    #   params:
    #     - image_path (str, 可选): 本地图片文件路径
    #     - image_b64 (str, 可选): base64 编码的图片数据
    #     - language (str, 可选): 语言参数（RapidOCR v2+ 支持 'ch'/'en'/'ch_en'，默认不传自动检测）
    #     - region (list[x0,y0,x1,y1], 可选): 识别区域边界
    #   返回 data: {"text": "...", "blocks": [...], "block_count": N}
    # ------------------------------------------------------------------
    def _do_ocr_read(self, params: dict, dry_run: bool) -> ExecResult:
        action = Action(type="ocr_read", params=params)
        if dry_run:
            return ExecResult(
                action=action, performed=False, blocked=False,
                reason="dry_run 模式未真实调用 OCR 引擎",
                summary="[dry_run] OCR 将识别文本",
                data={"text": "dry_run ocr output", "blocks": [], "block_count": 0},
            )

        # 真实模式
        try:
            # 加载图片
            image_path = params.get("image_path")
            image_b64 = params.get("image_b64")
            if image_path:
                img = _image_from_path(str(image_path))
            elif image_b64:
                img = _image_from_base64(str(image_b64))
            else:
                return ExecResult(
                    action=action, performed=False, blocked=True,
                    reason="缺少 image_path 或 image_b64 参数",
                    summary="[跳过] OCR 缺少输入图片",
                )

            # 区域裁剪
            region = params.get("region")
            if isinstance(region, (list, tuple)) and len(region) == 4:
                x0, y0, x1, y1 = int(region[0]), int(region[1]), int(region[2]), int(region[3])
                h, w = img.shape[:2]
                x0, y0 = max(0, x0), max(0, y0)
                x1, y1 = min(w, x1), min(h, y1)
                if x1 <= x0 or y1 <= y0:
                    return ExecResult(
                        action=action, performed=False, blocked=True,
                        reason=f"识别区域无效: ({x0},{y0},{x1},{y1})",
                        summary="[跳过] OCR 区域无效",
                    )
                img = img[y0:y1, x0:x1]

            # 调用 OCR 引擎
            engine = self._get_engine()
            raw_results, _ = engine(img)

            # 归一化输出
            blocks: List[Dict[str, Any]] = []
            texts: List[str] = []
            if raw_results:
                for r in raw_results:
                    # RapidOCR 返回: [bbox_4points, text, confidence_str]
                    bbox, text, score = r[0], str(r[1]), float(r[2])
                    texts.append(text)
                    blocks.append({
                        "text": text,
                        "confidence": round(score, 4),
                        "bbox": [[int(p[0]), int(p[1])] for p in bbox],
                    })

            full_text = "\n".join(texts)
            return ExecResult(
                action=action, performed=True, blocked=False,
                summary=f"OCR 识别到 {len(blocks)} 个文本块",
                data={
                    "text": full_text,
                    "blocks": blocks,
                    "block_count": len(blocks),
                },
            )

        except FileNotFoundError as e:
            return ExecResult(
                action=action, performed=False, blocked=True,
                reason=str(e), summary=f"[错误] {e}",
            )
        except ImportError as e:
            return ExecResult(
                action=action, performed=False, blocked=True,
                reason=f"OCR 依赖不可用: {e}", summary=f"[错误] 缺少 OCR 依赖: {e}",
            )
        except Exception as e:
            return ExecResult(
                action=action, performed=False, blocked=False,
                error=str(e), summary=f"[异常] OCR 识别失败: {e}",
            )
