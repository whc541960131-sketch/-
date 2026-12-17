"""F029 图像模板匹配定位通道 —— 与 F025 UIA 无障碍树互补的「离线像素定位」。

定位策略链两条通道：
  (1) F025 UIA 无障碍树：语义/结构级定位（角色、名称、自动化 ID）
  (2) F029 模板匹配：    外观/像素级定位（屏幕截图里找一张小图）

本模块只做「定位」（返回坐标），不点击；定位结果可喂给 ui_click_element 等动作。

设计要点：
  - TemplateMatcher.match()：在截图中查找模板图像，返回最佳匹配左上角 + 置信度。
      · 优先 lazy import cv2（opencv-python-headless，可选依赖）；
      · 不可用则回退**纯 numpy 归一化互相关（NCC）**，保证零 cv2 依赖也能跑通。
  - make_mock_screen()：把模板贴在已知坐标生成确定性截图，供 dry_run / 单测，无需真实屏幕。
  - load_image()：统一用 PIL 加载为 RGB 数组。

铁律：本模块不依赖显示设备；dry_run 用给定 screenshot 或 make_mock_screen，绝不截活屏。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np


@dataclass
class TemplateMatchResult:
    """一次模板匹配结果。"""

    x: int           # 匹配区域左上角 x
    y: int           # 匹配区域左上角 y
    w: int           # 模板宽
    h: int           # 模板高
    confidence: float  # 置信度 [0,1]，cv2 用 TM_CCOEFF_NORMED；numpy 兜底同公式

    @property
    def center(self) -> Tuple[int, int]:
        return (self.x + self.w // 2, self.y + self.h // 2)

    def to_dict(self) -> dict:
        return {
            "x": self.x,
            "y": self.y,
            "w": self.w,
            "h": self.h,
            "confidence": round(self.confidence, 4),
            "center": list(self.center),
        }


def load_image(path) -> np.ndarray:
    """用 PIL 把图像加载为 uint8 RGB 数组（H×W×3）。"""
    from PIL import Image

    img = Image.open(path).convert("RGB")
    return np.asarray(img)


def make_mock_screen(template: np.ndarray, at_xy: Tuple[int, int],
                     screen_size: Tuple[int, int] = (800, 600),
                     bg: int = 240) -> Tuple[np.ndarray, Tuple[int, int, int, int]]:
    """生成确定性截图：把模板贴在 at_xy 处，返回 (截图数组, 已知矩形)。

    用途：dry_run / 单测无需真实屏幕即可验证匹配算法找到正确坐标。
    """
    th, tw = template.shape[:2]
    screen = np.full((screen_size[1], screen_size[0], 3), bg, dtype=np.uint8)
    tx, ty = at_xy
    screen[ty:ty + th, tx:tx + tw] = template
    return screen, (tx, ty, tw, th)


def _to_gray(arr: np.ndarray) -> np.ndarray:
    """转灰度浮点。彩色按亮度加权；已是 2D 则原样返回。"""
    arr = np.asarray(arr, dtype=np.float64)
    if arr.ndim == 3:
        return 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
    return arr


def _match_ncc(image_gray: np.ndarray, template_gray: np.ndarray) -> np.ndarray:
    """纯 numpy 归一化互相关（NCC）滑窗匹配，返回 (Ph,Pw) 分数图，值域 [-1,1]。

    与 cv2.TM_CCOEFF_NORMED 同义：每个位置计算 template 与 image 补丁的相关系数。
    用 sliding_window_view 向量化，避免 Python 级双重循环。
    """
    t = template_gray
    th, tw = t.shape
    patches = np.lib.stride_tricks.sliding_window_view(image_gray, (th, tw))
    # patches.shape = (Ph, Pw, th, tw)
    p = patches.reshape(patches.shape[0], patches.shape[1], -1)  # (Ph, Pw, N)
    tv = t.reshape(-1)                                          # (N,)
    t_mean = tv.mean()
    p_mean = p.mean(axis=2, keepdims=True)                     # (Ph, Pw, 1)
    t_centered = tv - t_mean                                   # (N,)
    p_centered = p - p_mean                                    # (Ph, Pw, N)
    num = (p_centered * t_centered).sum(axis=2)                # (Ph, Pw)
    den = (np.sqrt((p_centered ** 2).sum(axis=2))
           * np.sqrt((t_centered ** 2).sum()))
    score = num / (den + 1e-12)
    return score


def match_template(screenshot: np.ndarray, template: np.ndarray,
                   threshold: float = 0.8,
                   region: Optional[List[int]] = None) -> Optional[TemplateMatchResult]:
    """在截图中查找模板，返回最佳匹配；置信度 < threshold 返回 None。

    Args:
        screenshot: H×W×3 或 H×W 的 uint8 / 数组，整屏或已知截图。
        template:  同上，要找的小图。
        threshold: 置信度阈值（默认 0.8）。
        region:    可选 [x, y, w, h] 限定搜索范围（截图的子区域），命中后加回偏移。

    Returns:
        TemplateMatchResult（含 center）或 None（未达阈值）。
    """
    simg = _to_gray(screenshot)
    timg = _to_gray(template)
    offset_x = offset_y = 0
    if region is not None:
        x, y, w, h = [int(v) for v in region]
        simg = simg[y:y + h, x:x + w]
        offset_x, offset_y = x, y

    try:
        import cv2  # 可选依赖：opencv-python-headless
        res = cv2.matchTemplate(simg, timg, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        best_val = float(max_val)
        bx, by = int(max_loc[0]), int(max_loc[1])
    except Exception:
        # 回退：纯 numpy NCC
        score = _match_ncc(simg, timg)
        best_val = float(score.max())
        by, bx = np.unravel_index(int(score.argmax()), score.shape)
        bx, by = int(bx), int(by)

    tw = timg.shape[1]
    th = timg.shape[0]
    bx += offset_x
    by += offset_y

    if best_val < threshold:
        return None
    return TemplateMatchResult(x=bx, y=by, w=tw, h=th, confidence=best_val)
