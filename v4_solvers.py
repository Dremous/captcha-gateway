"""v4 上游求解器兜底封装。

- phrase：定位阈值兜底 + OCR 预处理重试 + 结构化日志
- icon：方向资源 MD5 未知时回退相似度模型（locate + Siamese）
"""

from __future__ import annotations

import logging
import re

import cv2
import numpy as np

log = logging.getLogger("captcha_gateway.v4_solvers")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _first_cjk(text: object) -> str:
    match = _CJK_RE.search(str(text or ""))
    return match.group(0) if match else ""


def _ocr_variants(crop: np.ndarray) -> list[np.ndarray]:
    if crop is None or crop.size == 0:
        return []
    h, w = crop.shape[:2]
    variants = []
    for scale in (2.0, 3.0):
        resized = cv2.resize(
            crop,
            (max(1, round(w * scale)), max(1, round(h * scale))),
            interpolation=cv2.INTER_CUBIC,
        )
        # 增加白边，避免字贴边时识别模型切掉笔画。
        pad = 10
        padded = cv2.copyMakeBorder(
            resized,
            pad,
            pad,
            pad,
            pad,
            cv2.BORDER_CONSTANT,
            value=(255, 255, 255),
        )
        variants.append(padded)
    return variants


def _recognize_phrase_chars(ps, img: np.ndarray, boxes: list[tuple]) -> tuple[list[str], list[float]]:
    crops = [img[y : y + bh, x : x + bw] for x, y, bw, bh in boxes]
    try:
        result = ps._ocr().recognize_txt(crops)
    except Exception as exc:
        log.info("v4 phrase OCR failed: %s", exc)
        result = None
    txts = list(getattr(result, "txts", None) or [])
    scores = list(getattr(result, "scores", None) or [])
    chars = [""] * len(boxes)
    confs = [0.0] * len(boxes)
    for i in range(len(boxes)):
        raw = txts[i] if i < len(txts) else ""
        chars[i] = _first_cjk(raw)
        confs[i] = float(scores[i]) if i < len(scores) else 0.0

    # 空识别或低置信度时，对问题框做放大+白边 OCR 重试。
    retry = [i for i, c in enumerate(chars) if not c or confs[i] < 0.55]
    if retry:
        variants: list[np.ndarray] = []
        owners: list[int] = []
        for i in retry:
            for variant in _ocr_variants(crops[i]):
                variants.append(variant)
                owners.append(i)
        if variants:
            try:
                result2 = ps._ocr().recognize_txt(variants)
            except Exception as exc:
                log.info("v4 phrase OCR retry failed: %s", exc)
                result2 = None
            txts2 = list(getattr(result2, "txts", None) or [])
            scores2 = list(getattr(result2, "scores", None) or [])
            for n, owner in enumerate(owners):
                raw = txts2[n] if n < len(txts2) else ""
                ch = _first_cjk(raw)
                if not ch:
                    continue
                sc = float(scores2[n]) if n < len(scores2) else 0.0
                if not chars[owner] or sc > confs[owner]:
                    chars[owner] = ch
                    confs[owner] = sc
    return chars, confs


def solve_phrase_robust(bg: bytes) -> list[tuple[float, float]]:
    """v4 phrase 点选：定位/OCR 失败兜底，返回归一化点击坐标。"""
    from wulu_geetest_bypass_phrase import solver as ps

    img = cv2.imdecode(np.frombuffer(bg, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("failed to decode phrase image")

    boxes = ps._locate(img)
    if len(boxes) != 4:
        for conf in (0.55, 0.40):
            try:
                alt = ps._locate(img, conf=conf)
            except Exception:
                break
            if len(alt) == 4 or len(alt) > len(boxes):
                boxes = alt
            if len(boxes) == 4:
                break
    if len(boxes) != 4:
        log.info("v4 phrase locate failed: boxes=%d", len(boxes))
        return []

    chars, confs = _recognize_phrase_chars(ps, img, boxes)
    if any(not c for c in chars):
        log.info(
            "v4 phrase recognize incomplete: chars=%s confs=%s boxes=%d",
            chars,
            [round(c, 3) for c in confs],
            len(boxes),
        )
        return []

    try:
        order = tuple(int(i) for i in ps._order(chars))
    except Exception:
        log.exception("v4 phrase ordering failed: chars=%s", chars)
        return []
    if len(order) != 4 or sorted(order) != [0, 1, 2, 3]:
        log.info("v4 phrase ordering invalid: chars=%s order=%s", chars, order)
        return []

    phrase = "".join(chars[i] for i in order)
    try:
        ranked = ps._rank(chars)
        top2 = [
            "".join(chars[i] for i in perm)
            for perm in ranked[:2]
        ]
    except Exception:
        top2 = []
    log.info(
        "v4 phrase solved: chars=%s order=%s phrase=%s confs=%s top_candidates=%s",
        chars,
        order,
        phrase,
        [round(c, 3) for c in confs],
        top2,
    )

    h, w = img.shape[:2]
    clicks: list[tuple[float, float]] = []
    for i in order:
        x, y, bw, bh = boxes[i]
        clicks.append(((x + bw / 2) / w, (y + bh / 2) / h))
    return clicks


def solve_icon_robust(imgs: bytes, ques: list[bytes]):
    """v4 icon：方向 MD5 资产未知时回退相似度模型。"""
    from wulu_geetest_bypass_icon._common import UnsupportedQuestionError
    from wulu_geetest_bypass_icon.solver import solve_icon

    try:
        return solve_icon(imgs, ques, icon_type="direction")
    except UnsupportedQuestionError as exc:
        text = str(exc)
        if "not a known direction asset" not in text and "no background detection" not in text:
            raise
        log.info("v4 icon direction lookup failed, trying similarity fallback: %s", exc)
        try:
            clicks = solve_icon(imgs, ques, icon_type="similarity")
            log.info("v4 icon similarity fallback succeeded")
            return clicks
        except Exception as fallback_exc:
            raise UnsupportedQuestionError(
                f"{text}; similarity fallback failed: {fallback_exc}"
            ) from fallback_exc


def register_v4_solvers(kernel_cls) -> None:
    """把兜底求解器注册到指定 Geetest 子类，不修改全局基类。"""
    solvers = dict(getattr(kernel_cls, "_solvers", {}))
    try:
        import wulu_geetest_bypass_phrase.solver  # noqa: F401
    except Exception:
        log.info("phrase plugin not installed; keep upstream phrase solver")
    else:
        solvers["phrase"] = solve_phrase_robust
    try:
        import wulu_geetest_bypass_icon.solver  # noqa: F401
    except Exception:
        log.info("icon plugin not installed; keep upstream icon solver")
    else:
        solvers["icon"] = solve_icon_robust
    kernel_cls._solvers = solvers