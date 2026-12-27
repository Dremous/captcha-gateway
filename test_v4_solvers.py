"""v4 phrase/icon 兜底求解器回归测试（不下载模型、不发网络请求）。

用法：python test_v4_solvers.py
"""

import os
import sys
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


def test_phrase_robust():
    from wulu_geetest_bypass_phrase import solver as ps

    saved = {
        key: getattr(ps, key)
        for key in ("_locate", "_ocr", "_order", "_rank")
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
            "phrase OCR 仅对缺字框做放大预处理重试",
            fake_ocr.calls == [4, 2],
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


def test_register():
    class Kernel:
        _solvers = {}

    v4_solvers.register_v4_solvers(Kernel)
    check(
        "v4 兜底求解器注册 phrase/icon",
        Kernel._solvers.get("phrase") is v4_solvers.solve_phrase_robust
        and Kernel._solvers.get("icon") is v4_solvers.solve_icon_robust,
        str(Kernel._solvers.keys()),
    )


if __name__ == "__main__":
    test_phrase_robust()
    test_icon_robust()
    test_register()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)