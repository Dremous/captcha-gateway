"""v4 phrase/icon 兜底求解器回归测试（不下载模型、不发网络请求）。

用法：python test_scripts/test_v4_solvers.py
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import os
import sys
import itertools
from types import SimpleNamespace

os.environ.setdefault("MOCK_MODE", "1")

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import v4_solvers  # noqa: E402

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def make_image_bytes():
    img = np.full((344, 200, 3), 255, np.uint8)
    cv2.rectangle(img, (10, 10), (150, 60), (0, 0, 0), 2)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def matrix_for_order(order, strength=8.0):
    """构造让指定排列得分最高的 4x4 语序模型打分矩阵。"""
    matrix = np.zeros((len(order), len(order)), dtype=float)
    for pos, idx in enumerate(order):
        matrix[idx, pos] = strength
    return matrix


def test_phrase_robust():
    from wulu_geetest_bypass_phrase import solver as ps

    saved = {
        key: getattr(ps, key)
        for key in ("_locate", "_ocr", "_order", "_rank", "_matrix")
    }
    locate_calls = []

    def fake_locate(img, *, conf=0.70, iou=0.45):
        locate_calls.append(conf)
        if len(locate_calls) == 1:
            return [(10, 10, 30, 30), (50, 10, 30, 30), (90, 10, 30, 30)]
        return [
            (10, 10, 30, 30),
            (50, 10, 30, 30),
            (90, 10, 30, 30),
            (130, 10, 30, 30),
        ]

    class FakeOCR:
        def __init__(self):
            self.calls = []

        def recognize_txt(self, imgs):
            self.calls.append(len(imgs))
            if len(self.calls) == 1:
                return SimpleNamespace(
                    txts=("成", "语", "", "猜"), scores=[0.90, 0.82, 0.10, 0.95]
                )
            return SimpleNamespace(txts=("谜", "谜"), scores=[0.99, 0.60])

    fake_ocr = FakeOCR()

    def fake_order(chars):
        check("phrase OCR 重试补齐缺字", chars == ["成", "语", "谜", "猜"], str(chars))
        return (2, 0, 3, 1)

    def fake_rank(chars):
        return [(2, 0, 3, 1), (0, 2, 3, 1)]

    ps._locate = fake_locate
    ps._ocr = lambda: fake_ocr
    ps._order = fake_order
    ps._rank = fake_rank
    ps._matrix = lambda chars: matrix_for_order((2, 0, 3, 1), strength=8.0)
    try:
        clicks = v4_solvers.solve_phrase_robust(make_image_bytes())
        expected = [(105 / 200, 25 / 344), (25 / 200, 25 / 344), (145 / 200, 25 / 344), (65 / 200, 25 / 344)]
        ok = len(clicks) == 4 and all(
            abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6
            for a, b in zip(clicks, expected)
        )
        check("phrase 定位阈值兜底并返回归一化坐标", ok, f"clicks={clicks} expected={expected}")
        check(
            "phrase 检测失败后降低置信度重试",
            locate_calls == [0.70, 0.55],
            str(locate_calls),
        )
        check(
            "phrase OCR 缺字框先单独放大/对比度重试，再对全框补充候选",
            fake_ocr.calls == [4, 3, 12],
            str(fake_ocr.calls),
        )
    finally:
        for key, value in saved.items():
            setattr(ps, key, value)

    # 定位仍不足 4 个框时返回空表，不提交错误坐标
    ps._locate = lambda img, *, conf=0.70, iou=0.45: [(10, 10, 20, 20)]
    try:
        out = v4_solvers.solve_phrase_robust(make_image_bytes())
        check("phrase 定位不足 4 框返回空表", out == [], str(out))
    finally:
        ps._locate = saved["_locate"]


def test_phrase_lexicon_and_candidates():
    from wulu_geetest_bypass_phrase import solver as ps

    saved = {
        key: getattr(ps, key)
        for key in ("_locate", "_ocr", "_order", "_rank", "_matrix")
    }
    saved_ctc = v4_solvers._phrase_ctc_candidates
    locate = lambda img, *, conf=0.70, iou=0.45: [
        (10, 10, 30, 30),
        (50, 10, 30, 30),
        (90, 10, 30, 30),
        (130, 10, 30, 30),
    ]
    boxes = locate(None)

    lex = v4_solvers._phrase_lexicon()
    check(
        "phrase 离线词表覆盖真实常见四字短语",
        all(
            w in lex
            for w in (
                "举不胜举",
                "更进一步",
                "专业技能",
                "国际市场",
                "旅游景区",
                "管理规定",
                "学习方法",
                "输出电压",
                "今天晚上",
                "大学毕业",
            )
        )
        and not any(w in lex for w in ("举不胜枚", "更一进步", "技业专能", "市场国际")),
        f"lexicon={len(lex)}",
    )
    word_freq = v4_solvers._phrase_word_freq()
    seg_kind, seg_score = v4_solvers._phrase_quality(
        "旅游景区", frozenset(), word_freq, 0.0
    )
    bad_kind, bad_score = v4_solvers._phrase_quality(
        "旅游区景", frozenset(), word_freq, 0.0
    )
    swap_kind, swap_score = v4_solvers._phrase_quality(
        "输出电压", frozenset(), word_freq, 0.0
    )
    swap_bad_kind, swap_bad_score = v4_solvers._phrase_quality(
        "输出压电", frozenset(), word_freq, 0.0
    )
    check(
        "phrase 2+2 词组作为小权重加分且保留词频区分",
        seg_kind == "word_pair" and bad_kind == "plain"
        and seg_score > bad_score and swap_kind == "word_pair"
        and swap_bad_kind == "word_pair" and swap_score > swap_bad_score
        and seg_score < 0.06 and swap_score < 0.06,
        f"seg={seg_kind}:{seg_score:.3f}/{bad_kind}:{bad_score:.3f} "
        f"swap={swap_kind}:{swap_score:.3f}/{swap_bad_kind}:{swap_bad_score:.3f}",
    )
    lex_kind, lex_score = v4_solvers._phrase_quality("民族文化", lex, word_freq, 0.0)
    swap_bad_kind, swap_bad_score = v4_solvers._phrase_quality(
        "文化民族", lex, word_freq, 0.0
    )
    check(
        "phrase 词表命中作为强证据且分数高于 2+2 词组",
        lex_kind == "lexicon" and swap_bad_kind == "word_pair"
        and lex_score > swap_bad_score and lex_score >= 3.0,
        f"lex={lex_kind}:{lex_score:.3f} swap={swap_bad_kind}:{swap_bad_score:.3f}",
    )

    class FakeOCR:
        def __init__(self, txts):
            self.txts = txts
            self.calls = []

        def recognize_txt(self, imgs):
            self.calls.append(len(imgs))
            return SimpleNamespace(txts=tuple(self.txts), scores=[0.99] * len(self.txts))

    # 语序模型强烈偏向错误顺序（更一进步），但词表命中应强覆盖为 更进一步。
    fake_ocr = FakeOCR(["步", "更", "进", "一"])
    order_called = []

    def wrong_order(chars):
        order_called.append(chars)
        return (1, 3, 2, 0)

    ps._locate = locate
    ps._ocr = lambda: fake_ocr
    ps._order = wrong_order
    ps._matrix = lambda chars: matrix_for_order((1, 3, 2, 0), strength=8.0)
    v4_solvers._phrase_ctc_candidates = lambda ps_, crops, limit=3: [[] for _ in crops]
    try:
        clicks = v4_solvers.solve_phrase_robust(make_image_bytes())
        expected_order = (1, 2, 3, 0)  # 更(1) 进(2) 一(3) 步(0)
        expected = [
            ((boxes[i][0] + boxes[i][2] / 2) / 200, (boxes[i][1] + boxes[i][3] / 2) / 344)
            for i in expected_order
        ]
        ok = len(clicks) == 4 and all(
            abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6
            for a, b in zip(clicks, expected)
        )
        check("phrase 词表强覆盖语序模型错误（更进一步）", ok, f"clicks={clicks} expected={expected}")
        check("phrase 上游模型错序时调用 _order 但不采用其错误答案", order_called == [["步", "更", "进", "一"]], str(order_called))

        # OCR top1 把“举”误识别为“枚”，原始四字也能拼成“不胜枚举”；
        # 但语序模型对“举不胜举”的组合置信度更高，应结合 CTC 候选选回正确组合。
        fake_ocr = FakeOCR(["胜", "枚", "不", "举"])
        ps._ocr = lambda: fake_ocr

        def fake_matrix_ambiguous(chars):
            if chars == ["胜", "举", "不", "举"]:
                return matrix_for_order((1, 2, 0, 3), strength=8.0)
            # 原始四字组合的 24 个排列概率接近（均匀分布）
            return np.zeros((4, 4), dtype=float)

        ps._matrix = fake_matrix_ambiguous
        v4_solvers._phrase_ctc_candidates = (
            lambda ps_, crops, limit=3: [[], [("举", 0.40)], [], []]
        )
        clicks = v4_solvers.solve_phrase_robust(make_image_bytes())
        expected_order = (1, 2, 0, 3)  # 举(替代框1) 不(2) 胜(0) 举(3)
        expected = [
            ((boxes[i][0] + boxes[i][2] / 2) / 200, (boxes[i][1] + boxes[i][3] / 2) / 344)
            for i in expected_order
        ]
        ok = len(clicks) == 4 and all(
            abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6
            for a, b in zip(clicks, expected)
        )
        check("phrase OCR 形近字 + 二义成语候选结合语序选回（举不胜举）", ok, f"clicks={clicks}")
    finally:
        v4_solvers._phrase_ctc_candidates = saved_ctc
        for key, value in saved.items():
            setattr(ps, key, value)


def test_phrase_word_pair_tiebreak():
    from wulu_geetest_bypass_phrase import solver as ps

    saved = {
        key: getattr(ps, key)
        for key in ("_locate", "_ocr", "_order", "_matrix")
    }
    saved_ctc = v4_solvers._phrase_ctc_candidates
    boxes = [
        (10, 10, 30, 30),
        (50, 10, 30, 30),
        (90, 10, 30, 30),
        (130, 10, 30, 30),
    ]

    class FakeOCR:
        def recognize_txt(self, imgs):
            return SimpleNamespace(txts=("编", "辑", "扩", "大"), scores=[0.99] * 4)

    ps._locate = lambda img, *, conf=0.70, iou=0.45: boxes
    ps._ocr = lambda: FakeOCR()
    v4_solvers._phrase_ctc_candidates = lambda ps_, crops, limit=3: [[] for _ in crops]

    def center_order(clicks):
        centers = [((x + bw / 2) / 200, (y + bh / 2) / 344) for x, y, bw, bh in boxes]
        out = []
        for click in clicks:
            out.append(
                min(range(4), key=lambda i: abs(centers[i][0] - click[0]) + abs(centers[i][1] - click[1]))
            )
        return tuple(out)

    try:
        # 模型强烈偏好非 2+2 排列“辑编大扩”，2+2 词组不能推翻明显更优的模型结果。
        ps._matrix = lambda chars: matrix_for_order((1, 0, 3, 2), strength=8.0)
        ps._order = lambda chars: (1, 0, 3, 2)
        clicks = v4_solvers.solve_phrase_robust(make_image_bytes())
        check(
            "phrase 2+2 词组不覆盖明显更优的语序模型结果",
            center_order(clicks) == (1, 0, 3, 2),
            f"order={center_order(clicks)} clicks={clicks}",
        )

        # 模型各排列概率接近时，2+2 词组作为破平项选出 编辑扩大。
        ps._matrix = lambda chars: np.zeros((4, 4), dtype=float)
        ps._order = lambda chars: (2, 3, 0, 1)
        clicks = v4_solvers.solve_phrase_robust(make_image_bytes())
        check(
            "phrase 2+2 词组只在模型概率接近时作为破平项",
            center_order(clicks) == (0, 1, 2, 3),
            f"order={center_order(clicks)} clicks={clicks}",
        )
    finally:
        v4_solvers._phrase_ctc_candidates = saved_ctc
        for key, value in saved.items():
            setattr(ps, key, value)


def test_word_robust():
    from wulu_geetest_bypass_word import solver as ws

    saved = {
        key: getattr(ws, key)
        for key in ("detect_candidates", "match_chars")
    }
    bg = make_image_bytes()
    ques = [b"q1", b"q2", b"q3"]
    boxes = [(10, 10, 30, 30), (50, 10, 30, 30), (90, 10, 30, 30)]

    # 正常路径：原始图 conf=0.40 一次检测到 3 个候选，直接匹配。
    detect_calls = []
    match_calls = []

    def detect_ok(img, conf=0.4, iou=0.45, limit=None):
        detect_calls.append((img.shape[1], conf, limit))
        return boxes if conf >= 0.4 else []

    def match_ok(qs, crops):
        match_calls.append(len(crops))
        return [2, 0, 1]

    ws.detect_candidates = detect_ok
    ws.match_chars = match_ok
    try:
        clicks = v4_solvers.solve_word_robust(bg, ques)
        expected = [
            ((boxes[i][0] + boxes[i][2] / 2) / 200, (boxes[i][1] + boxes[i][3] / 2) / 344)
            for i in [2, 0, 1]
        ]
        ok = len(clicks) == 3 and all(
            abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6
            for a, b in zip(clicks, expected)
        )
        check("word 正常路径仅原始图低阈值一次检测并返回坐标", ok, f"clicks={clicks}")
        check(
            "word 正常路径不触发兜底重试",
            detect_calls == [(200, 0.4, 5)] and match_calls == [3],
            f"detect={detect_calls} match={match_calls}",
        )

        # 兜底路径：高阈值只检出 1 个，降低置信度后检出 3 个。
        detect_calls.clear()
        match_calls.clear()

        def detect_fallback(img, conf=0.4, iou=0.45, limit=None):
            detect_calls.append((img.shape[1], conf, limit))
            if conf == 0.4:
                return boxes[:1]
            return boxes if img.shape[1] == 200 else boxes[:1]

        ws.detect_candidates = detect_fallback
        ws.match_chars = match_ok
        clicks = v4_solvers.solve_word_robust(bg, ques)
        ok = len(clicks) == 3 and any(c[1] == 0.25 for c in detect_calls)
        check("word 候选不足时按 0.40→0.25 置信度逐级重试", ok, f"calls={detect_calls}")
        check(
            "word 兜底找到足够候选后正常匹配",
            match_calls == [3],
            f"match={match_calls}",
        )

        # 全部失败：覆盖 3 个置信度 × 原始/放大/对比度 3 个变体，并把上游错误原样抛出。
        detect_calls.clear()
        match_calls.clear()

        def detect_insufficient(img, conf=0.4, iou=0.45, limit=None):
            detect_calls.append((img.shape[1], conf, limit))
            return boxes[:1]

        def match_fail(qs, crops):
            match_calls.append(len(crops))
            raise ws.WordError(f"word: {len(qs)} questions but only {len(crops)} candidates")

        ws.detect_candidates = detect_insufficient
        ws.match_chars = match_fail
        raised = None
        try:
            v4_solvers.solve_word_robust(bg, ques)
        except ws.WordError as exc:
            raised = exc
        ok = (
            raised is not None
            and "3 questions but only 1 candidates" in str(raised)
            and len(detect_calls) == 9
            and {c[1] for c in detect_calls} == {0.4, 0.25, 0.15}
            and {c[0] for c in detect_calls} == {200, 300}
            and match_calls == [1]
        )
        check(
            "word 候选始终不足时记录全部变体/置信度尝试并抛错",
            ok,
            f"raised={raised} calls={detect_calls} match={match_calls}",
        )
    finally:
        for key, value in saved.items():
            setattr(ws, key, value)


def test_icon_robust():
    from wulu_geetest_bypass_icon import solver as icon_solver
    from wulu_geetest_bypass_icon._common import UnsupportedQuestionError

    saved = icon_solver.solve_icon
    calls = []

    def fake_solve(imgs, ques, icon_type="direction"):
        calls.append(icon_type)
        if icon_type == "direction":
            raise UnsupportedQuestionError(
                "icon: question MD5 'c9adbdd89951d65129af961ec28f5444' is not a known direction asset"
            )
        return [(0.25, 0.5), (0.75, 0.5)]

    icon_solver.solve_icon = fake_solve
    try:
        clicks = v4_solvers.solve_icon_robust(b"bg", [b"q1", b"q2"])
        check(
            "icon 未知方向资源回退 similarity 成功",
            clicks == [(0.25, 0.5), (0.75, 0.5)] and calls == ["direction", "similarity"],
            f"clicks={clicks} calls={calls}",
        )
    finally:
        icon_solver.solve_icon = saved

    calls.clear()

    def fake_other_error(imgs, ques, icon_type="direction"):
        calls.append(icon_type)
        raise UnsupportedQuestionError("icon: unsupported icon_type 'bad'")

    icon_solver.solve_icon = fake_other_error
    try:
        raised = None
        try:
            v4_solvers.solve_icon_robust(b"bg", [b"q"])
        except UnsupportedQuestionError as exc:
            raised = exc
        check(
            "icon 其他上游错误不误走 similarity",
            raised is not None and calls == ["direction"],
            f"raised={raised!r} calls={calls}",
        )
    finally:
        icon_solver.solve_icon = saved


def test_v3_icon_adapter():
    """v3 图标方向点选依赖 icon 扩展的私有 _detect，升级内核时守住返回契约。"""
    import icon_click_solver as ics
    from wulu_geetest_bypass_icon import solver as icon_solver

    saved = icon_solver._detect
    calls = []

    def fake_detect(bg, max_det=10):
        calls.append(bg.shape[:2])
        return [
            {"direction": "u", "bbox": [10, 0, 30, 20], "conf": 0.9},
            {"direction": "l", "bbox": [5, 5, 15, 15], "conf": 0.2},
        ]

    icon_solver._detect = fake_detect
    try:
        got = ics.detect_direction_icons(make_image_bytes())
        ok = (
            len(got) == 1
            and got[0]["direction"] == "u"
            and got[0]["bbox"] == [10, 0, 30, 20]
            and abs(got[0]["conf"] - 0.9) < 1e-9
            and calls == [(299, 200)]
        )
        check("v3 图标方向适配兼容 0.6.x icon._detect 返回契约并过滤低置信框", ok,
              f"got={got} calls={calls}")
    finally:
        icon_solver._detect = saved


def test_register():
    class Kernel:
        _solvers = {}

    v4_solvers.register_v4_solvers(Kernel)
    check(
        "v4 兜底求解器注册 phrase/word/icon",
        Kernel._solvers.get("phrase") is v4_solvers.solve_phrase_robust
        and Kernel._solvers.get("word") is v4_solvers.solve_word_robust
        and Kernel._solvers.get("icon") is v4_solvers.solve_icon_robust,
        str(Kernel._solvers.keys()),
    )


if __name__ == "__main__":
    test_phrase_robust()
    test_phrase_lexicon_and_candidates()
    test_phrase_word_pair_tiebreak()
    test_word_robust()
    test_icon_robust()
    test_v3_icon_adapter()
    test_register()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)