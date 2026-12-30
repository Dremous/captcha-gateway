"""v3 图标方向点选单元测试（不下载模型、不发网络请求）。

用法：python test_scripts/test_icon_click.py
"""

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import os
import sys
from pathlib import Path

os.environ.setdefault("MOCK_MODE", "1")

import cv2  # noqa: E402

import icon_click_solver as ics  # noqa: E402

ROOT = _REPO_ROOT
DATA = ROOT / "tests" / "samples" / "icon"

PASS = FAIL = 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def close_point(actual, expected, tol=3.0):
    return abs(actual[0] - expected[0]) <= tol and abs(actual[1] - expected[1]) <= tol


def test_prompt_arrows():
    cases = {
        "7ea7e5a0_click_01.jpg": ["ru", "l", "r"],
        "0a04c264_click_01.jpg": ["u", "r", "ld"],
        # 浅色叶片与白色提示条连成一片的历史失败样本
        "3e08de02_click_01.jpg": ["ld", "u", "r"],
    }
    for name, expected in cases.items():
        raw = (DATA / name).read_bytes()
        got = ics.extract_prompt_arrows(raw)
        check(f"提示箭头识别 {name}", got == expected, f"got={got} expected={expected}")


def test_direction_solve():
    old = ics.detect_direction_icons
    try:
        raw = (DATA / "7ea7e5a0_click_01.jpg").read_bytes()
        ics.detect_direction_icons = lambda _image: [
            {"direction": "r", "bbox": [73, 140, 132, 205], "conf": 0.96},
            {"direction": "ru", "bbox": [24, 250, 88, 316], "conf": 0.95},
            {"direction": "l", "bbox": [243, 222, 305, 280], "conf": 0.95},
            {"direction": "ld", "bbox": [2, 352, 48, 381], "conf": 0.74},
        ]
        res = ics.solve_icon_direction(raw)
        check("按提示方向顺序选择背景图标", len(res.coords) == 3, str(res.coords))
        if len(res.coords) == 3:
            check(
                "ru -> 左上角图标",
                close_point(res.coords[0], (56.0, 283.0)),
                str(res.coords[0]),
            )
            check(
                "l -> 右侧图标",
                close_point(res.coords[1], (274.0, 251.0)),
                str(res.coords[1]),
            )
            check(
                "r -> 底部图标",
                close_point(res.coords[2], (102.5, 172.5)),
                str(res.coords[2]),
            )
        check(
            "结果携带可诊断 details",
            res.details is not None
            and res.details.get("backend") == "v3-icon-direction"
            and len(res.details.get("matched", [])) == 3,
        )

        raw2 = (DATA / "0a04c264_click_01.jpg").read_bytes()
        ics.detect_direction_icons = lambda _image: [
            {"direction": "r", "bbox": [218, 3, 261, 69], "conf": 0.95},
            {"direction": "ld", "bbox": [76, 54, 143, 123], "conf": 0.95},
            {"direction": "u", "bbox": [72, 179, 135, 224], "conf": 0.94},
        ]
        res2 = ics.solve_icon_direction(raw2)
        expected2 = [(103.5, 201.5), (239.5, 36.0), (109.5, 88.5)]
        check(
            "第二个真实样本方向顺序正确",
            len(res2.coords) == 3
            and all(close_point(a, b) for a, b in zip(res2.coords, expected2)),
            str(res2.coords),
        )
    finally:
        ics.detect_direction_icons = old


def test_routing_and_fallback():
    class Result:
        coords = [(1.0, 2.0)]
        confidences = [0.9]
        k = 1
        m = 1
        margin = 0.9
        details = {"backend": "fallback"}

    class Fallback:
        def __init__(self):
            self.called = 0
            self.include_details = False

        def solve(self, image):
            self.called += 1
            return Result()

    fallback = Fallback()
    solver = ics.RoutingClickSolver(fallback, include_details=True)
    check(
        "RoutingClickSolver 声明支持 pic_type 并同步 include_details",
        solver.supports_pic_type is True and fallback.include_details is True,
    )

    # 当前样本的检测结果缺少方向 -> 自动回退到原始求解器
    old = ics.detect_direction_icons
    try:
        ics.detect_direction_icons = lambda _image: []
        res = solver.solve(
            (DATA / "7ea7e5a0_click_01.jpg").read_bytes(), pic_type="icon"
        )
        check(
            "图标方向失败时回退原始求解器",
            fallback.called == 1 and res.coords == [(1.0, 2.0)],
            str(res.coords),
        )
    finally:
        ics.detect_direction_icons = old

    called = {"icon": 0}
    old_solve = ics.solve_icon_direction
    try:
        def marker(_image):
            called["icon"] += 1
            raise ics.IconDirectionError("skip")

        ics.solve_icon_direction = marker
        solver.solve(b"not-an-icon", pic_type="word")
        check(
            "非 icon 题型不触发方向求解器",
            called["icon"] == 0 and fallback.called == 2,
            f"icon={called['icon']} fallback={fallback.called}",
        )
    finally:
        ics.solve_icon_direction = old_solve


def main():
    test_prompt_arrows()
    test_direction_solve()
    test_routing_and_fallback()
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()