"""v4 上游求解器兜底封装。

- phrase：定位阈值兜底 + OCR 候选字/多尺度重试 + 离线四字词表辅助语序
- word：候选检测置信度逐级兜底 + 放大/对比度变体重试 + 结构化日志
- icon：方向资源 MD5 未知时回退相似度模型（locate + Siamese）
"""

from __future__ import annotations

import itertools
import json
import logging
import math
import os
import re
import time
import uuid
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger("captcha_gateway.v4_solvers")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PHRASE_LEXICON_FILE = Path(__file__).with_name("v4_phrase_lexicon.txt")
# 归一化后的语序模型概率范围为 0~1；词表命中作为强证据，2+2 词组仅作近似平手时的小权重加分。
_PHRASE_LEXICON_BONUS = 3.0
_PHRASE_WORD_PAIR_BONUS_MIN = 0.02
_PHRASE_WORD_PAIR_BONUS_MAX = 0.05
_PHRASE_WORD_PAIR_TIE_MARGIN = 0.02
_V4_CAPTURE_CTX: ContextVar[dict | None] = ContextVar("v4_capture_ctx", default=None)


def _image_ext_bytes(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return ".bin"


def set_capture_context(directory: Path | str | None):
    """为当前异步请求设置 v4 样本目录上下文。"""
    if not directory:
        return _V4_CAPTURE_CTX.set(None)
    return _V4_CAPTURE_CTX.set(
        {
            "dir": Path(directory),
            "attempt": 0,
            "debug_index": 0,
            "last_attempt": None,
        }
    )


def reset_capture_context(token) -> None:
    _V4_CAPTURE_CTX.reset(token)


def save_v4_attempt(data: dict) -> Path | None:
    """保存本次 auto_solve 实际加载的题目图片与尝试元信息。"""
    ctx = _V4_CAPTURE_CTX.get()
    if ctx is None:
        return None
    try:
        ctx["attempt"] = int(ctx.get("attempt", 0)) + 1
        target = ctx["dir"] / f"attempt_{ctx['attempt']:02d}"
        target.mkdir(parents=True, exist_ok=True)
        ctx["last_attempt"] = target
        images: dict[str, object] = {}
        for key in ("imgs", "bg", "slice"):
            value = data.get(key)
            if isinstance(value, (bytes, bytearray, memoryview)):
                raw = bytes(value)
                name = f"{key}{_image_ext_bytes(raw)}"
                (target / name).write_bytes(raw)
                images[key] = name
        ques = data.get("ques")
        if isinstance(ques, (list, tuple)):
            q_names: list[str] = []
            for idx, item in enumerate(ques):
                if isinstance(item, (bytes, bytearray, memoryview)):
                    raw = bytes(item)
                    name = f"q{idx + 1:02d}{_image_ext_bytes(raw)}"
                    (target / name).write_bytes(raw)
                    q_names.append(name)
            if q_names:
                images["ques"] = q_names
        meta = {
            "attempt": ctx["attempt"],
            "captcha_type": data.get("captcha_type"),
            "images": images,
        }
        if data.get("nine_nums") is not None:
            meta["nine_nums"] = data.get("nine_nums")
        (target / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        return target
    except Exception as exc:
        log.warning("v4 attempt sample save failed: %s", exc)
        return None


def save_v4_answer(answer: object) -> None:
    """保存本次 auto_solve 的识别答案（不保存体积较大的 track）。"""
    ctx = _V4_CAPTURE_CTX.get()
    target = ctx.get("last_attempt") if ctx else None
    if target is None:
        return
    try:
        if isinstance(answer, dict):
            payload = {k: v for k, v in answer.items() if k != "track"}
        else:
            payload = {"answer": answer}
        (target / "answer.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception as exc:
        log.warning("v4 answer sample save failed: %s", exc)


def save_v4_answer_error(exc: BaseException) -> None:
    ctx = _V4_CAPTURE_CTX.get()
    target = ctx.get("last_attempt") if ctx else None
    if target is None:
        return
    try:
        (target / "error.json").write_text(
            json.dumps(
                {"error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc_save:
        log.warning("v4 answer error save failed: %s", exc_save)


def _save_debug_sample(
    kind: str,
    bg: bytes | np.ndarray,
    ques: list[bytes] | None = None,
    info: dict | None = None,
) -> Path | None:
    """保存 v4 求解诊断；有请求级捕获时归入当前 attempt 目录。"""
    ctx = _V4_CAPTURE_CTX.get()
    if ctx is not None:
        try:
            base = ctx.get("last_attempt") or ctx["dir"]
            base.mkdir(parents=True, exist_ok=True)
            ctx["debug_index"] = int(ctx.get("debug_index", 0)) + 1
            target = base / f"debug_{kind}_{ctx['debug_index']:02d}.json"
            target.write_text(
                json.dumps(
                    {"kind": kind, "info": info or {}},
                    ensure_ascii=False,
                    indent=2,
                    default=str,
                ),
                encoding="utf-8",
            )
            log.info("v4 debug sample saved: %s", target)
            return target
        except Exception as exc:
            log.warning("v4 debug sample save failed: %s", exc)
            return None
    root = os.getenv("V4_CAPTURE_DIR", "").strip()
    if not root:
        return None
    try:
        target = Path(root) / f"{time.strftime('%Y%m%d-%H%M%S')}_{kind}_{uuid.uuid4().hex[:8]}"
        target.mkdir(parents=True, exist_ok=False)
        if isinstance(bg, (bytes, bytearray)):
            (target / f"{kind}_bg.jpg").write_bytes(bytes(bg))
        else:
            ok, buf = cv2.imencode(".png", bg)
            if ok:
                (target / f"{kind}_bg.png").write_bytes(buf.tobytes())
        for idx, item in enumerate(ques or []):
            if isinstance(item, (bytes, bytearray)):
                (target / f"{kind}_q{idx}.img").write_bytes(bytes(item))
            elif isinstance(item, np.ndarray):
                ok, buf = cv2.imencode(".png", item)
                if ok:
                    (target / f"{kind}_q{idx}.png").write_bytes(buf.tobytes())
        (target / "meta.json").write_text(
            json.dumps({"kind": kind, "info": info or {}}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log.info("v4 debug sample saved: %s", target)
        return target
    except Exception as exc:
        log.warning("v4 debug sample save failed: %s", exc)
        return None


def _first_cjk(text: object) -> str:
    match = _CJK_RE.search(str(text or ""))
    return match.group(0) if match else ""


@lru_cache(maxsize=1)
def _phrase_resources() -> tuple[frozenset[str], dict[str, int]]:
    """加载离线资源：四字短语词表 + 二字词频（用于 2+2 词组组合评分）。"""
    phrases: set[str] = set()
    word_freq: dict[str, int] = {}
    try:
        with _PHRASE_LEXICON_FILE.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw or raw.startswith("#"):
                    continue
                parts = raw.split()
                if len(parts) == 1:
                    word = parts[0]
                    if len(word) == 4 and all(_CJK_RE.fullmatch(ch) for ch in word):
                        phrases.add(word)
                elif len(parts) == 2:
                    word = parts[0]
                    if len(word) == 2 and all(_CJK_RE.fullmatch(ch) for ch in word):
                        try:
                            word_freq[word] = int(parts[1])
                        except ValueError:
                            pass
    except OSError as exc:
        log.warning("v4 phrase lexicon unavailable: %s", exc)
    return frozenset(phrases), word_freq


def _phrase_lexicon() -> frozenset[str]:
    """离线四字词表，用于在 OCR 候选组合/语序模型结果之间做选择。"""
    return _phrase_resources()[0]


def _phrase_word_freq() -> dict[str, int]:
    return _phrase_resources()[1]


def _pad_resize(crop: np.ndarray, scale: float) -> np.ndarray:
    h, w = crop.shape[:2]
    resized = cv2.resize(
        crop,
        (max(1, round(w * scale)), max(1, round(h * scale))),
        interpolation=cv2.INTER_CUBIC,
    )
    pad = 10
    return cv2.copyMakeBorder(
        resized,
        pad,
        pad,
        pad,
        pad,
        cv2.BORDER_CONSTANT,
        value=(255, 255, 255),
    )


def _ocr_variants(crop: np.ndarray) -> list[np.ndarray]:
    if crop is None or crop.size == 0:
        return []
    variants = [_pad_resize(crop, scale) for scale in (2.0, 3.0)]
    try:
        lab = cv2.cvtColor(crop, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
        enhanced = cv2.cvtColor(
            cv2.merge([clahe.apply(l_ch), a_ch, b_ch]), cv2.COLOR_LAB2BGR
        )
        variants.append(_pad_resize(enhanced, 2.0))
    except Exception as exc:
        log.debug("v4 phrase contrast OCR variant failed: %s", exc)
    return variants


def _phrase_primary_ocr(ps, crops: list[np.ndarray]) -> tuple[list[str], list[float]]:
    try:
        result = ps._ocr().recognize_txt(crops)
    except Exception as exc:
        log.info("v4 phrase OCR failed: %s", exc)
        result = None
    txts = list(getattr(result, "txts", None) or [])
    scores = list(getattr(result, "scores", None) or [])
    chars = [""] * len(crops)
    confs = [0.0] * len(crops)
    for i in range(len(crops)):
        raw = txts[i] if i < len(txts) else ""
        chars[i] = _first_cjk(raw)
        confs[i] = float(scores[i]) if i < len(scores) else 0.0
    return chars, confs


def _phrase_ctc_candidates(ps, crops: list[np.ndarray], limit: int = 4) -> list[list[tuple[str, float]]]:
    """从 RapidOCR 识别模型的 CTC 后验里取每个单字的 top-k 候选。

    常规 ``recognize_txt`` 只返回 top1 文本，容易把形近字直接丢掉（例如 举/枚）。
    这里复用同一识别模型，在单字峰值帧上取非 blank 的 top-k 字符，不增加模型加载。
    """
    result: list[list[tuple[str, float]]] = [[] for _ in crops]
    try:
        ocr = ps._ocr()
        rec = ocr._load_rec_model()
        sess = rec.session
        ort_sess = getattr(sess, "session", sess)
        input_name = sess.get_input_names()[0]
        chars_table = rec.postprocess_op.character
        img_h, img_w = int(rec.rec_image_shape[1]), int(rec.rec_image_shape[2])
        valid = [(i, c) for i, c in enumerate(crops) if c is not None and c.size > 0]
        if not valid:
            return result
        max_ratio = max(
            img_w / img_h,
            max(c.shape[1] / max(c.shape[0], 1) for _, c in valid),
        )
        blob = np.stack([rec.resize_norm_img(c, max_ratio) for _, c in valid]).astype(np.float32)
        logits = np.asarray(ort_sess.run(None, {input_name: blob})[0], dtype=np.float32)
        if logits.ndim == 3:
            logits = logits - logits.max(axis=-1, keepdims=True)
            probs = np.exp(logits)
            probs /= np.maximum(probs.sum(axis=-1, keepdims=True), 1e-9)
        else:
            return result
        for batch_idx, (crop_idx, _) in enumerate(valid):
            seq = probs[batch_idx]
            if seq.shape[1] <= 1:
                continue
            nonblank = seq[:, 1:]
            peak = int(np.argmax(nonblank.sum(axis=1)))
            row = nonblank[peak]
            top = np.argsort(-row)[: max(1, limit)]
            entries: list[tuple[str, float]] = []
            for idx in top:
                table_idx = int(idx) + 1
                score = float(row[idx])
                if table_idx >= len(chars_table) or score <= 0.01:
                    continue
                ch = _first_cjk(chars_table[table_idx])
                if ch:
                    entries.append((ch, score))
            result[crop_idx] = entries
    except Exception as exc:
        log.debug("v4 phrase CTC candidate extraction unavailable: %s", exc)
    return result


def _phrase_has_lexicon_match(chars: list[str]) -> bool:
    if len(chars) != 4 or any(not c for c in chars):
        return False
    lexicon = _phrase_lexicon()
    return any(
        "".join(chars[i] for i in perm) in lexicon
        for perm in itertools.permutations(range(4))
    )


def _chars_have_structured_phrase(
    chars: list[str], lexicon: frozenset[str], word_freq: dict[str, int]
) -> bool:
    """轻量预筛：替代候选组合可能构成词表短语或 2+2 词组时才调用语序模型。"""
    for perm in itertools.permutations(range(4)):
        phrase = "".join(chars[i] for i in perm)
        if phrase in lexicon:
            return True
        if phrase[:2] in word_freq and phrase[2:] in word_freq:
            return True
    return False


def _ocr_variant_collect(
    ps,
    crops: list[np.ndarray],
    owners: list[int],
    candidate_maps: list[dict[str, float]],
    chars: list[str],
    confs: list[float],
    allow_override: bool,
) -> None:
    variants: list[np.ndarray] = []
    label_owners: list[int] = []
    for i in owners:
        for variant in _ocr_variants(crops[i]):
            variants.append(variant)
            label_owners.append(i)
    if not variants:
        return
    try:
        result = ps._ocr().recognize_txt(variants)
    except Exception as exc:
        log.info("v4 phrase OCR variants failed: %s", exc)
        result = None
    txts = list(getattr(result, "txts", None) or [])
    scores = list(getattr(result, "scores", None) or [])
    for n, owner in enumerate(label_owners):
        raw = txts[n] if n < len(txts) else ""
        ch = _first_cjk(raw)
        if not ch:
            continue
        sc = float(scores[n]) if n < len(scores) else 0.0
        candidate_maps[owner][ch] = max(candidate_maps[owner].get(ch, 0.0), sc)
        if allow_override and (
            not chars[owner] or (confs[owner] < 0.75 and sc > confs[owner])
        ):
            chars[owner] = ch
            confs[owner] = sc


def _recognize_phrase_candidates(
    ps, img: np.ndarray, boxes: list[tuple]
) -> tuple[list[str], list[float], list[list[tuple[str, float]]]]:
    """返回主识别字、置信度，以及每个框的候选（主识别字优先，其次 CTC/重试候选）。"""
    crops = [img[y : y + bh, x : x + bw] for x, y, bw, bh in boxes]
    chars, confs = _phrase_primary_ocr(ps, crops)
    candidate_maps: list[dict[str, float]] = []
    for ch, conf in zip(chars, confs):
        item: dict[str, float] = {}
        if ch:
            item[ch] = max(float(conf), 0.001)
        candidate_maps.append(item)

    # 低置信度/空识别时的放大+白边 OCR 重试（保持原有行为，允许替换主字）。
    retry = [i for i, c in enumerate(chars) if not c or confs[i] < 0.75]
    if retry:
        _ocr_variant_collect(
            ps, crops, retry, candidate_maps, chars, confs, allow_override=True
        )

    # 主识别四字不在离线词表时，对全部字框再跑一遍放大/白边 OCR，
    # 只把结果加入候选集合（不覆盖高置信主识别字），用于发现形近字误识别。
    if not _phrase_has_lexicon_match(chars):
        _ocr_variant_collect(
            ps,
            crops,
            list(range(len(crops))),
            candidate_maps,
            chars,
            confs,
            allow_override=False,
        )

    # 识别模型的 CTC 候选集合：即使 top1 置信度高，也保留第二候选用于纠错/词表选择。
    ctc_candidates = _phrase_ctc_candidates(ps, crops)
    for i, entries in enumerate(ctc_candidates):
        for ch, sc in entries:
            candidate_maps[i][ch] = max(candidate_maps[i].get(ch, 0.0), float(sc))

    candidate_entries: list[list[tuple[str, float]]] = []
    for i, ch in enumerate(chars):
        ordered: list[tuple[str, float]] = []
        if ch:
            ordered.append((ch, max(candidate_maps[i].get(ch, confs[i]), 0.001)))
        for alt, score in sorted(candidate_maps[i].items(), key=lambda item: -item[1]):
            if all(alt != seen for seen, _ in ordered):
                ordered.append((alt, max(float(score), 0.001)))
            if len(ordered) >= 4:  # 保留主字 + 最多 3 个替代候选（组合先用词表/词频预筛）
                break
        candidate_entries.append(ordered)
    return chars, confs, candidate_entries


def _model_order_scores(ps, chars: list[str]) -> list[tuple[tuple[int, ...], float]]:
    """返回语序模型对全部排列的归一化概率，按概率降序排列。

    使用上游 ``_matrix()`` 的原始打分做 softmax 归一化；若内部接口不可用，
    依次回退到 ``_rank()`` 的排名归一化与均匀分布。
    """
    n = len(chars)
    perms = list(itertools.permutations(range(n)))
    try:
        matrix = np.asarray(ps._matrix(chars), dtype=float)
        if matrix.shape != (n, n):
            raise ValueError(f"unexpected matrix shape {matrix.shape}")
        totals = np.array(
            [sum(float(matrix[i, pos]) for pos, i in enumerate(perm)) for perm in perms],
            dtype=float,
        )
        shifted = totals - float(totals.max())
        weights = np.exp(shifted)
        probs = weights / max(float(weights.sum()), 1e-12)
        ranked = np.argsort(-totals, kind="stable")
        return [(perms[int(j)], float(probs[int(j)])) for j in ranked]
    except Exception as exc:
        log.debug("v4 phrase model matrix unavailable: %s", exc)
    try:
        ranked_orders = [
            tuple(int(i) for i in perm) for perm in ps._rank(chars)
        ]
        ranked_orders = [
            p for p in ranked_orders if len(p) == n and sorted(p) == list(range(n))
        ]
        if ranked_orders:
            count = len(ranked_orders)
            denom = count * (count + 1) / 2.0
            return [
                (perm, (count - idx) / denom)
                for idx, perm in enumerate(ranked_orders)
            ]
    except Exception as exc:
        log.debug("v4 phrase order rank fallback unavailable: %s", exc)
    uniform = 1.0 / max(len(perms), 1)
    return [(perm, uniform) for perm in perms]


def _ranked_orders(ps, chars: list[str]) -> list[tuple[int, ...]]:
    return [order for order, _ in _model_order_scores(ps, chars)]


def _phrase_quality(
    phrase: str,
    lexicon: frozenset[str],
    word_freq: dict[str, int],
    model_score: float,
) -> tuple[str, float]:
    """四字短语评分，返回 (类别, 分数)。

    类别：``lexicon``（四字词表命中，可强覆盖语序模型）、
    ``word_pair``（仅 2+2 二字词组，作为模型分数接近时的小权重加分）、
    ``plain``（无结构证据）。
    """
    score = float(model_score)
    if len(phrase) == 4:
        if phrase in lexicon:
            return "lexicon", score + _PHRASE_LEXICON_BONUS
        head, tail = phrase[:2], phrase[2:]
        if head in word_freq and tail in word_freq:
            freq_log = math.log(word_freq[head]) + math.log(word_freq[tail])
            ratio = min(1.0, max(freq_log, 0.0) / 20.0)
            bonus = _PHRASE_WORD_PAIR_BONUS_MIN + (
                _PHRASE_WORD_PAIR_BONUS_MAX - _PHRASE_WORD_PAIR_BONUS_MIN
            ) * ratio
            return "word_pair", score + bonus
    return "plain", score


def _best_phrase_order(
    ps,
    chars: list[str],
    lexicon: frozenset[str],
    word_freq: dict[str, int],
) -> tuple[tuple[int, ...], str, str, float, float]:
    """按归一化语序模型分数 + 词表/词组评分选择最优排列。

    返回 ``(order, phrase, kind, quality, model_prob)``。
    """
    model_scores = _model_order_scores(ps, chars)
    best: tuple[tuple[int, ...], str, str, float, float] | None = None
    for order, model_prob in model_scores:
        phrase = "".join(chars[i] for i in order)
        kind, quality = _phrase_quality(phrase, lexicon, word_freq, model_prob)
        candidate = (order, phrase, kind, quality, model_prob)
        if best is None or quality > best[3]:
            best = candidate
    if best is None:
        fallback = tuple(range(len(chars)))
        phrase = "".join(chars[i] for i in fallback)
        kind, quality = _phrase_quality(phrase, lexicon, word_freq, 0.0)
        return fallback, phrase, kind, quality, 0.0
    return best


def solve_phrase_robust(bg: bytes) -> list[tuple[float, float]]:
    """v4 phrase 点选：定位/OCR/语序兜底，返回归一化点击坐标。"""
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
        _save_debug_sample("phrase", bg, info={"stage": "locate", "boxes": len(boxes)})
        return []

    chars, confs, candidate_entries = _recognize_phrase_candidates(ps, img, boxes)
    if any(not entries for entries in candidate_entries):
        log.info(
            "v4 phrase recognize incomplete: chars=%s confs=%s boxes=%d",
            chars,
            [round(c, 3) for c in confs],
            len(boxes),
        )
        _save_debug_sample(
            "phrase", bg, info={"stage": "recognize", "chars": chars, "confs": confs, "boxes": boxes}
        )
        return []
    candidate_chars = [[ch for ch, _ in entries] for entries in candidate_entries]
    candidate_scores = [dict(entries) for entries in candidate_entries]
    # 主识别字缺失时用首个可用候选补齐（候选来自放大重试/CTC）。
    chars = [
        chars[i] if chars[i] else candidate_chars[i][0]
        for i in range(4)
    ]
    confs = [candidate_scores[i].get(chars[i], confs[i]) for i in range(4)]

    lexicon = _phrase_lexicon()
    word_freq = _phrase_word_freq()
    selected_chars = list(chars)
    selected_confs = [candidate_scores[i].get(selected_chars[i], confs[i]) for i in range(4)]
    best_order, best_phrase, best_kind, quality, best_model_prob = _best_phrase_order(
        ps, selected_chars, lexicon, word_freq
    )
    selected_source = "primary"
    primary_ocr = sum(selected_confs) / 4.0
    best_score: float | None = (quality + primary_ocr) if best_kind != "plain" else None
    best_combo = None

    # 即使主识别字能拼出词表短语，也要检查 CTC 替代候选：OCR 可能把字认成了
    # 另一个同样合法的成语（例如 枚→举 导致 不胜枚举 / 举不胜举 二义性）。
    if any(len(c) > 1 for c in candidate_chars):
        for combo in itertools.product(*candidate_chars):
            combo_chars = list(combo)
            if combo_chars == list(chars):
                continue
            ocr_score = sum(candidate_scores[i].get(combo[i], 0.0) for i in range(4)) / 4.0
            if ocr_score < primary_ocr * 0.5:
                continue
            if not _chars_have_structured_phrase(combo_chars, lexicon, word_freq):
                continue
            order, phrase, combo_kind, combo_quality, combo_model_prob = _best_phrase_order(
                ps, combo_chars, lexicon, word_freq
            )
            if combo_kind == "plain":
                continue
            score = combo_quality + ocr_score
            if best_score is None or score > best_score:
                best_score = score
                best_combo = (
                    combo_chars,
                    order,
                    phrase,
                    combo_kind,
                    combo_quality,
                    combo_model_prob,
                )
        if best_combo is not None:
            (
                selected_chars,
                best_order,
                best_phrase,
                best_kind,
                quality,
                best_model_prob,
            ) = best_combo
            selected_confs = [
                candidate_scores[i].get(selected_chars[i], 0.001) for i in range(4)
            ]
            selected_source = "lexicon_alt" if best_kind == "lexicon" else "segmentation_alt"

    # 最终语序：上游已验证的词表答案优先；四字词表命中可强覆盖模型错序；
    # 2+2 二字词组只在上游与最佳候选的归一化模型概率接近时用于破平。
    upstream_order = None
    try:
        candidate_order = tuple(int(i) for i in ps._order(selected_chars))
        if len(candidate_order) == 4 and sorted(candidate_order) == [0, 1, 2, 3]:
            upstream_order = candidate_order
    except Exception:
        if best_kind == "plain":
            log.exception("v4 phrase ordering failed: chars=%s", selected_chars)
            _save_debug_sample(
                "phrase", bg, info={"stage": "order", "chars": selected_chars, "candidates": candidate_chars}
            )
            return []
    upstream_phrase = (
        "".join(selected_chars[i] for i in upstream_order) if upstream_order is not None else None
    )
    if upstream_order is not None and upstream_phrase in lexicon:
        order = upstream_order
    elif best_kind == "lexicon":
        order = best_order
    elif upstream_order is not None:
        order = upstream_order
        if best_kind == "word_pair" and best_order != upstream_order:
            model_scores = dict(_model_order_scores(ps, selected_chars))
            upstream_prob = model_scores.get(upstream_order, 0.0)
            best_prob = model_scores.get(best_order, 0.0)
            if upstream_prob - best_prob <= _PHRASE_WORD_PAIR_TIE_MARGIN:
                order = best_order
    elif best_kind == "word_pair":
        order = best_order
    else:
        log.info(
            "v4 phrase ordering invalid: chars=%s order=%s",
            selected_chars,
            upstream_order,
        )
        _save_debug_sample(
            "phrase", bg, info={"stage": "order_invalid", "chars": selected_chars, "order": upstream_order}
        )
        return []

    phrase = "".join(selected_chars[i] for i in order)
    ranked = _ranked_orders(ps, selected_chars)
    top2 = ["".join(selected_chars[i] for i in perm) for perm in ranked[:2]]
    log.info(
        "v4 phrase solved: chars=%s order=%s phrase=%s kind=%s model_prob=%.3f confs=%s source=%s lexicon_hit=%s top_candidates=%s candidates=%s",
        selected_chars,
        order,
        phrase,
        best_kind,
        best_model_prob,
        [round(c, 3) for c in selected_confs],
        selected_source,
        phrase in lexicon,
        top2,
        candidate_chars,
    )

    h, w = img.shape[:2]
    clicks: list[tuple[float, float]] = []
    for i in order:
        x, y, bw, bh = boxes[i]
        clicks.append(((x + bw / 2) / w, (y + bh / 2) / h))
    return clicks


def _word_make_variants(bg_img: np.ndarray) -> list[tuple[str, np.ndarray]]:
    variants: list[tuple[str, np.ndarray]] = [("original", bg_img)]
    try:
        h, w = bg_img.shape[:2]
        upscaled = cv2.resize(
            bg_img,
            (max(1, round(w * 1.5)), max(1, round(h * 1.5))),
            interpolation=cv2.INTER_CUBIC,
        )
        variants.append(("upscaled", upscaled))
    except Exception as exc:
        log.debug("v4 word upscale variant failed: %s", exc)
    try:
        lab = cv2.cvtColor(bg_img, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        enhanced = cv2.cvtColor(
            cv2.merge([clahe.apply(l_ch), a_ch, b_ch]), cv2.COLOR_LAB2BGR
        )
        variants.append(("contrast", enhanced))
    except Exception as exc:
        log.debug("v4 word contrast variant failed: %s", exc)
    return variants


def solve_word_robust(bg: bytes, ques: list[bytes]):
    """v4 word：检测候选不足时按置信度/图像变体重试，再交给上游匹配。"""
    from wulu_geetest_bypass_word import solver as ws

    bg_img = ws._as_image(bg)
    n = len(ques)
    if n <= 0:
        raise ws.WordError("word: empty question list")
    candidate_limit = max(int(getattr(ws, "_CANDIDATES", 5)), n)
    attempts: list[dict[str, object]] = []
    best: tuple[int, list[tuple], str, float, np.ndarray] | None = None
    chosen_variant = bg_img
    chosen_boxes: list[tuple] = []
    chosen_source = "original"
    chosen_conf = 0.40

    for conf in (0.40, 0.25, 0.15):
        for source, variant in _word_make_variants(bg_img):
            try:
                boxes = ws.detect_candidates(variant, conf=conf, limit=candidate_limit)
            except Exception as exc:
                attempts.append({"source": source, "conf": conf, "error": str(exc)})
                log.debug(
                    "v4 word detect attempt failed: source=%s conf=%.2f err=%s",
                    source,
                    conf,
                    exc,
                )
                continue
            count = len(boxes)
            attempts.append({"source": source, "conf": conf, "count": count})
            if best is None or count > best[0]:
                best = (count, boxes, source, conf, variant)
            if count >= n:
                chosen_variant, chosen_boxes = variant, boxes
                chosen_source, chosen_conf = source, conf
                log.info(
                    "v4 word candidates found: questions=%d candidates=%d source=%s conf=%.2f attempts=%s",
                    n,
                    count,
                    source,
                    conf,
                    attempts,
                )
                return _word_match_and_click(ws, chosen_variant, ques, chosen_boxes)

    if best is not None:
        _, chosen_boxes, chosen_source, chosen_conf, chosen_variant = best

    if not chosen_boxes:
        log.warning("v4 word no candidates: questions=%d attempts=%s", n, attempts)
        _save_debug_sample(
            "word", bg, ques=ques, info={"stage": "detect", "questions": n, "attempts": attempts}
        )
        raise ws.WordError(
            f"word: no character detected in background image; attempts={attempts}"
        )
    log.warning(
        "v4 word candidates insufficient: questions=%d candidates=%d source=%s conf=%.2f attempts=%s",
        n,
        len(chosen_boxes),
        chosen_source,
        chosen_conf,
        attempts,
    )
    try:
        return _word_match_and_click(ws, chosen_variant, ques, chosen_boxes)
    except Exception as exc:
        log.warning(
            "v4 word solve failed: questions=%d candidates=%d source=%s conf=%.2f attempts=%s error=%s",
            n,
            len(chosen_boxes),
            chosen_source,
            chosen_conf,
            attempts,
            exc,
        )
        _save_debug_sample(
            "word",
            bg,
            ques=ques,
            info={
                "stage": "match",
                "questions": n,
                "candidates": len(chosen_boxes),
                "source": chosen_source,
                "conf": chosen_conf,
                "attempts": attempts,
                "error": str(exc),
            },
        )
        raise


def _word_match_and_click(ws, bg_img: np.ndarray, ques: list[bytes], boxes: list[tuple]):
    h, w = bg_img.shape[:2]
    crops = [bg_img[y : y + bh, x : x + bw] for x, y, bw, bh in boxes]
    order = ws.match_chars(ques, crops)
    return [
        ((boxes[i][0] + boxes[i][2] / 2) / w, (boxes[i][1] + boxes[i][3] / 2) / h)
        for i in order
    ]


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
        import wulu_geetest_bypass_word.solver  # noqa: F401
    except Exception:
        log.info("word plugin not installed; keep upstream word solver")
    else:
        solvers["word"] = solve_word_robust
    try:
        import wulu_geetest_bypass_icon.solver  # noqa: F401
    except Exception:
        log.info("icon plugin not installed; keep upstream icon solver")
    else:
        solvers["icon"] = solve_icon_robust
    kernel_cls._solvers = solvers