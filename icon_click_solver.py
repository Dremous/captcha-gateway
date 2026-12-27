"""极验 v3 图标方向点选求解。

v3 ``pic_type=icon`` 的实际题型是：左下提示条给出 2~4 个方向箭头，
背景里是同一种物品（乌龟/飞机/蝴蝶/鱼等）旋转成不同方向的图标，
需要按提示箭头从左到右依次点击方向匹配的图标。

gtlv 经典模型面向文字/普通图标匹配，对这种“物体旋转方向匹配”命中率很低。
这里复用 ``wulu-geetest-bypass-icon`` 的公开 8 方向检测模型识别背景图标方向，
提示条箭头则用几何主轴 + 质心偏移直接判定；只在 ``pic_type=icon`` 时启用，
失败时由 :class:`RoutingClickSolver` 回退原有求解器，不影响其他题型。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

import cv2
import numpy as np

log = logging.getLogger("captcha_gateway.icon_click")

# 与 wulu-geetest-bypass-icon 的 8 方向名称保持一致。
# 屏幕坐标：x 向右，y 向下；角度 atan2(dy, dx)。
_DIR_BY_INDEX = ("r", "rd", "d", "ld", "l", "lu", "u", "ru")
# 图标方向检测置信度下限（固定值，不通过环境变量调整）
ICON_DIR_MIN_CONF = 0.35


class IconDirectionError(RuntimeError):
    """当前图片不是可求解的图标方向点选，或方向匹配失败。"""


@dataclass
class IconClickResult:
    coords: list[tuple[float, float]]
    confidences: list[float]
    k: int
    m: int
    margin: float
    details: dict | None = None


def _decode_bgr(image: bytes) -> np.ndarray:
    arr = np.frombuffer(image, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise IconDirectionError("failed to decode click image")
    return img


def _find_prompt_bar(img: np.ndarray) -> tuple[int, int, int, int] | None:
    """在底部左侧查找白色提示条，返回相对原图的 (x, y, w, h)。"""
    h, w = img.shape[:2]
    sub_h = min(60, h)
    sub_w = min(200, w)
    sub = img[h - sub_h : h, 0:sub_w]
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    best = None
    # 提示条背景接近纯白；先用高阈值避免把背景照片里的浅色天空/雪地连进来。
    for threshold in (235, 225, 200):
        white = (gray > threshold).astype(np.uint8) * 255
        white = cv2.morphologyEx(white, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        num, _labels, stats, _cent = cv2.connectedComponentsWithStats(white, 8)
        best = None
        for i in range(1, num):
            x, y, ww, hh, area = (int(v) for v in stats[i])
            if x <= 3 and ww >= 80 and hh >= 25 and area >= 1500 and y + hh >= sub_h - 5:
                if best is None or area > best[0]:
                    best = (area, x, y, ww, hh)
        if best is not None:
            break
    if best is None:
        return None
    _, x, y, ww, hh = best
    return x, y + (h - sub_h), ww, hh


def _classify_arrow(comp: np.ndarray) -> tuple[str, float]:
    """按主轴 + 质心偏移判定单箭头朝向，comp 为 0/255 掩码。"""
    ys, xs = np.where(comp > 0)
    if len(xs) < 8:
        raise IconDirectionError("arrow too small")
    pts = np.column_stack([xs, ys]).astype(np.float64)
    mean = pts.mean(axis=0)
    cov = np.cov((pts - mean).T)
    vals, vecs = np.linalg.eigh(cov)
    v = vecs[:, int(np.argmax(vals))]
    proj = (pts - mean) @ v
    lo, hi = float(proj.min()), float(proj.max())
    if hi - lo < 4:
        raise IconDirectionError("arrow axis too short")
    mid = (lo + hi) / 2.0
    # 质心在主轴投影上为 0；箭头头部较宽，质心会偏向箭头指向的一端。
    if mid > 0:
        v = -v
    angle = math.degrees(math.atan2(float(v[1]), float(v[0]))) % 360.0
    idx = int(round(angle / 45.0)) % 8
    return _DIR_BY_INDEX[idx], angle


def _extract_prompt_arrows_detail(image: bytes) -> tuple[list[dict], dict]:
    img = _decode_bgr(image)
    h, w = img.shape[:2]
    bar = _find_prompt_bar(img)
    if bar is None:
        raise IconDirectionError("no prompt bar detected")
    bx, by, bw, bh = bar
    # 即使浅色照片与提示条连成一块，也只取图像底部真实提示条区域。
    max_bar_h = max(44, int(round(w * 44 / 344)))
    if bh > max_bar_h:
        by += bh - max_bar_h
        bh = max_bar_h
    bar_img = img[by : by + bh, bx : bx + bw]
    # 去掉 2px 边框，避免边界线干扰连通域。
    inner = bar_img[2:-2, 2:-2]
    if inner.size == 0:
        raise IconDirectionError("prompt bar too small")
    gray = cv2.cvtColor(inner, cv2.COLOR_BGR2GRAY)
    _, binary = cv2.threshold(gray, 150, 255, cv2.THRESH_BINARY_INV)
    if (binary > 0).mean() > 0.45:
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    num, labels, stats, _cent = cv2.connectedComponentsWithStats(binary, 8)
    comps = []
    for i in range(1, num):
        cx, cy, cw, ch, area = (int(v) for v in stats[i])
        if area < 20 or cw < 4 or ch < 4 or area > 0.4 * binary.size:
            continue
        comp = (labels == i).astype(np.uint8) * 255
        comp = comp[cy : cy + ch, cx : cx + cw].copy()
        comps.append((cx, cy, cw, ch, area, comp))
    comps.sort(key=lambda item: item[0])
    if not comps:
        raise IconDirectionError("no prompt arrows detected")
    max_area = max(item[4] for item in comps)
    comps = [item for item in comps if item[4] >= max(20, max_area * 0.15)]
    if not 2 <= len(comps) <= 4:
        raise IconDirectionError(f"prompt arrow count out of range: {len(comps)}")

    arrows = []
    for cx, cy, cw, ch, area, comp in comps:
        direction, angle = _classify_arrow(comp)
        arrows.append(
            {
                "direction": direction,
                "angle": round(angle, 2),
                "bbox": [cx, cy, cw, ch],
                "area": area,
            }
        )
    return arrows, {"bar": [bx, by, bw, bh], "image_size": [w, h]}


def extract_prompt_arrows(image: bytes) -> list[str]:
    """返回提示条从左到右的箭头方向列表（u/d/l/r/lu/ld/ru/rd）。"""
    arrows, _ = _extract_prompt_arrows_detail(image)
    return [a["direction"] for a in arrows]


def detect_direction_icons(image: bytes) -> list[dict]:
    """用公开 v4 方向 YOLO 检测背景图标，返回方向/框/置信度列表。"""
    # 延迟导入：仅部署环境需要该可选依赖，单元测试可 mock 本函数。
    from wulu_geetest_bypass_icon.solver import _detect

    img = _decode_bgr(image)
    h, _w = img.shape[:2]
    # 切掉底部提示条，避免把提示条箭头也当成背景图标。
    bg = img[: max(1, h - 45)]
    raw = _detect(bg)
    min_conf = ICON_DIR_MIN_CONF
    detections = []
    for item in raw:
        conf = float(item.get("conf", 0.0))
        if conf < min_conf:
            continue
        detections.append(
            {
                "direction": str(item["direction"]),
                "bbox": [int(v) for v in item["bbox"]],
                "conf": conf,
            }
        )
    return detections


def solve_icon_direction(image: bytes) -> IconClickResult:
    """求解 v3 图标方向点选；失败抛出 :class:`IconDirectionError`。"""
    arrows, meta = _extract_prompt_arrows_detail(image)
    detections = detect_direction_icons(image)
    if len(detections) < len(arrows):
        raise IconDirectionError(
            f"detected {len(detections)} icon boxes for {len(arrows)} arrows"
        )

    used: set[int] = set()
    coords: list[tuple[float, float]] = []
    confidences: list[float] = []
    matched: list[dict] = []
    for arrow in arrows:
        candidates = [
            (i, det)
            for i, det in enumerate(detections)
            if i not in used and det["direction"] == arrow["direction"]
        ]
        if not candidates:
            raise IconDirectionError(
                f"no detected icon for direction {arrow['direction']!r}"
            )
        idx, det = max(candidates, key=lambda pair: pair[1]["conf"])
        used.add(idx)
        x1, y1, x2, y2 = det["bbox"]
        coords.append(((x1 + x2) / 2.0, (y1 + y2) / 2.0))
        confidences.append(det["conf"])
        matched.append(
            {
                "arrow": arrow["direction"],
                "detection_index": idx,
                "bbox": det["bbox"],
                "conf": det["conf"],
            }
        )

    details = {
        "backend": "v3-icon-direction",
        "arrows": arrows,
        "detections": detections,
        "matched": matched,
        "meta": meta,
    }
    return IconClickResult(
        coords=coords,
        confidences=confidences,
        k=len(arrows),
        m=len(detections),
        margin=min(confidences) if confidences else 0.0,
        details=details,
    )


class RoutingClickSolver:
    """按 ``pic_type`` 路由 v3 点选器；图标题型优先走方向求解并自动兜底。"""

    supports_pic_type = True

    def __init__(self, fallback, *, include_details: bool = False):
        self._fallback = fallback
        self._include_details = bool(include_details)
        self._sync_fallback_details()
        self.last_details = None

    def _sync_fallback_details(self) -> None:
        if hasattr(self._fallback, "include_details"):
            self._fallback.include_details = self._include_details

    @property
    def include_details(self) -> bool:
        return self._include_details

    @include_details.setter
    def include_details(self, value: bool) -> None:
        self._include_details = bool(value)
        self._sync_fallback_details()

    def solve(self, image: bytes, pic_type: str | None = None):
        if (pic_type or "").strip().lower() == "icon":
            try:
                result = solve_icon_direction(image)
                self.last_details = result.details
                return result
            except Exception as exc:
                log.info(
                    "v3 icon direction solver failed, fallback to classic solver: %s",
                    exc,
                )
        result = self._fallback.solve(image)
        details = getattr(result, "details", None)
        if details is None:
            details = getattr(self._fallback, "last_details", None)
        self.last_details = details
        return result