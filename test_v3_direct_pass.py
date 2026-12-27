"""v3 Playwright 浏览器统一求解适配回归测试（不加载模型、不发真实网络请求）。

覆盖：
- 直通、滑块、九宫格、space 题型均通过浏览器结果适配；
- 滑块成功/失败阶段映射和诊断信息（last_slide_result）；
- 九宫格保存 pic/pic_type/1 基 col_row 答案；
- Playwright 失败不回退 gtlv，不发起 gtlv HTTP 预检。
"""

import asyncio
import sys

import slide_browser
from errors import SolveFailure
from gtlv.client import Validation
from gt_nine import NineAwareClient, SpaceCaptchaUnsupportedError, nine_answer

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


class RecordingSolver:
    def __init__(self):
        self.called = False

    def solve(self, image: bytes):
        self.called = True
        raise RuntimeError("solver should not be called")


async def case_direct_pass():
    orig_solve = slide_browser.solve_v3_with_playwright
    calls = []

    def fake_direct(gt, challenge, solver=None):
        calls.append((gt, challenge, solver))
        return {
            "success": True,
            "validate": "browser-direct",
            "challenge": "browser-direct-challenge",
            "captcha_type": "success",
            "stage": "success",
        }

    slide_browser.solve_v3_with_playwright = fake_direct
    try:
        solver = RecordingSolver()
        async with NineAwareClient(click_solver=solver, max_attempts=1, verify_delay=0) as client:
            result = await client.solve("gt-b", "ch-b")
        check(
            "浏览器直通返回 validate 且不调用点选求解器",
            isinstance(result, Validation)
            and result.challenge == "browser-direct-challenge"
            and result.validate == "browser-direct"
            and result.captcha_type == "success"
            and calls == [("gt-b", "ch-b", solver)]
            and not solver.called,
            f"{result!r} calls={calls}",
        )
    finally:
        slide_browser.solve_v3_with_playwright = orig_solve


async def case_slide_playwright():
    orig_solve = slide_browser.solve_v3_with_playwright
    try:
        def fake_pw_ok(gt, challenge, solver=None):
            return {
                "success": True,
                "validate": "pw-validate",
                "challenge": "pw-challenge-new",
                "stage": "success",
                "captcha_type": "slide",
                "solver": "playwright",
                "distance": 128.0,
                "slider_moved": 128.0,
                "mouse_backend": "xdotool",
                "detect": {"matchScore": 0.995},
            }

        slide_browser.solve_v3_with_playwright = fake_pw_ok
        async with NineAwareClient(click_solver=object(), max_attempts=1, verify_delay=0) as client:
            result = await client.solve("gt-abc", "challenge-4b")
            solver_label = client.last_solver
            slide_summary = client.last_slide_result
        check(
            "Playwright 滑块成功返回 validate 并保留新 challenge",
            result.challenge == "pw-challenge-new"
            and result.validate == "pw-validate"
            and result.captcha_type == "slide"
            and solver_label == "playwright",
            str(result),
        )
        check(
            "Playwright 滑块成功时记录 last_slide_result 诊断",
            isinstance(slide_summary, dict)
            and slide_summary.get("distance") == 128.0
            and slide_summary.get("slider_moved") == 128.0
            and slide_summary.get("matchScore") == 0.995
            and slide_summary.get("mouse_backend") == "xdotool"
            and slide_summary.get("stage") == "success",
            str(slide_summary),
        )

        slide_browser.solve_v3_with_playwright = lambda gt, challenge, solver=None: {
            "success": False,
            "stage": "verify_failed",
            "error": "drag mismatch",
            "captcha_type": "slide",
            "challenge_expired": True,
            "distance": 150.0,
            "slider_moved": 150.0,
            "mouse_backend": "xdotool",
            "detect": {"matchScore": 0.998},
        }
        async with NineAwareClient(click_solver=object(), max_attempts=1, verify_delay=0) as client:
            raised = None
            try:
                await client.solve("gt-abc", "challenge-4c")
            except SolveFailure as exc:
                raised = exc
        check(
            "Playwright 失败抛 SolveFailure 并保留阶段与诊断",
            raised is not None
            and raised.stage == "verify"
            and raised.captcha_type == "slide"
            and raised.challenge_expired is True
            and raised.solver == "playwright"
            and "drag mismatch" in str(raised)
            and client.last_slide_result is not None
            and client.last_slide_result.get("stage") == "verify_failed"
            and client.last_slide_result.get("distance") == 150.0
            and client.last_slide_result.get("slider_moved") == 150.0
            and client.last_slide_result.get("matchScore") == 0.998,
            f"{raised!r} slide={client.last_slide_result}",
        )
    finally:
        slide_browser.solve_v3_with_playwright = orig_solve


async def case_browser_nine_and_space():
    orig_solve = slide_browser.solve_v3_with_playwright
    try:
        slide_browser.solve_v3_with_playwright = lambda gt, challenge, solver=None: {
            "success": True,
            "validate": "nine-validate",
            "challenge": challenge,
            "captcha_type": "nine",
            "stage": "success",
            "pic_type": "nine",
            "pic": "pic/nine.jpg",
            "coords": [[34.0, 123.0], [204.0, 123.0]],
            "grid_indices": [0, 4],
        }
        async with NineAwareClient(click_solver=RecordingSolver(), max_attempts=1, verify_delay=0) as client:
            result = await client.solve("gt-n", "ch-n")
            pic_type = client.pic_type
            pic_path = client.pic_path
            answer = client.last_answer
        check(
            "九宫格成功时记录题型/图片/1 基 col_row 答案",
            result.captcha_type == "nine"
            and pic_type == "nine"
            and pic_path == "pic/nine.jpg"
            and answer == nine_answer([0, 4]),
            f"{result!r} {pic_type} {pic_path} {answer}",
        )

        slide_browser.solve_v3_with_playwright = lambda gt, challenge, solver=None: {
            "success": False,
            "stage": "unsupported",
            "captcha_type": "space",
            "error": "unsupported space",
        }
        async with NineAwareClient(click_solver=RecordingSolver(), max_attempts=1, verify_delay=0) as client:
            raised = None
            try:
                await client.solve("gt-s", "ch-s")
            except SpaceCaptchaUnsupportedError as exc:
                raised = exc
            attrs = (
                client.last_stage,
                client.last_captcha_type,
                client.last_solver,
                client.last_challenge_expired,
            )
        check(
            "space 题型快速报不支持且不消耗 challenge",
            raised is not None and attrs == ("unsupported", "space", "none", False),
            f"{raised!r} attrs={attrs}",
        )
    finally:
        slide_browser.solve_v3_with_playwright = orig_solve


async def run_async():
    await case_direct_pass()
    await case_slide_playwright()
    await case_browser_nine_and_space()


def run():
    asyncio.run(run_async())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


run()
