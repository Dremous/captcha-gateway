"""v3 Playwright 浏览器统一求解适配回归测试（不加载模型、不发真实网络请求）。

覆盖：
- 直通、滑块、九宫格、space 题型均通过浏览器结果适配；
- 滑块成功/失败阶段映射和诊断信息（last_slide_result）；
- 九宫格保存 pic/pic_type/1 基 col_row 答案；
- Playwright 失败不回退 gtlv，不发起 gtlv HTTP 预检。
"""

import asyncio
import io
import sys
from types import SimpleNamespace

from PIL import Image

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


class FakeClickMouse:
    def __init__(self):
        self.down_positions = []
        self.up_count = 0
        self.move_count = 0

    def move(self, x, y, steps=1):
        self.move_count += 1
        self.last = (float(x), float(y))

    def down(self):
        self.down_positions.append(self.last)

    def up(self):
        self.up_count += 1


class FakeCellLocator:
    def __init__(self, page, index):
        self.page = page
        self.index = index

    def bounding_box(self):
        return self.page.cell_boxes[self.index]


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    @property
    def first(self):
        return self

    def count(self):
        if self.selector == ".geetest_item_wrap":
            return len(self.page.cell_boxes)
        return 1

    def nth(self, index):
        return FakeCellLocator(self.page, index)

    def bounding_box(self):
        if self.selector == ".geetest_item_wrap":
            return self.page.cell_boxes[0]
        if self.selector == ".geetest_commit":
            return self.page.commit_box
        return None

    def click(self, timeout=None):
        self.page.commit_clicks += 1

    def inner_text(self, timeout=None):
        return ""


class FakePage:
    def __init__(self, image_info):
        self.image_info = image_info
        self.cell_boxes = [
            {"x": 100.0 + (i % 3) * 120.0, "y": 80.0 + (i // 3) * 120.0, "width": 100.0, "height": 100.0}
            for i in range(9)
        ]
        self.commit_box = {"x": 280.0, "y": 430.0, "width": 120.0, "height": 40.0}
        self.commit_clicks = 0
        self.evaluated = []

    def evaluate(self, script):
        self.evaluated.append(script)
        if script == slide_browser._CLICK_IMAGE_JS:
            return self.image_info
        if script == "window.__result":
            return {"geetest_validate": "nine-validate", "geetest_challenge": "ch-nine"}
        if script == "window.__error":
            return None
        return None

    def locator(self, selector):
        return FakeLocator(self, selector)

    def wait_for_function(self, script, timeout=None):
        return True


class FakeResponse:
    def __init__(self, body):
        self.status = 200
        self._body = body

    def body(self):
        return self._body


class FakeRequest:
    def __init__(self, body):
        self.body_bytes = body
        self.urls = []

    def get(self, url, timeout=None):
        self.urls.append(url)
        return FakeResponse(self.body_bytes)


class FakeContext:
    def __init__(self, body):
        self.request = FakeRequest(body)


class NineFakeSolver:
    supports_pic_type = True

    def __init__(self):
        self.calls = []

    def solve(self, image, pic_type=None):
        self.calls.append((image, pic_type))
        return SimpleNamespace(
            coords=[(56.0, 56.0), (169.0, 169.0)],
            grid_indices=[0, 4],
        )


async def case_browser_nine_click():
    png = io.BytesIO()
    Image.new("RGB", (344, 384), (255, 255, 255)).save(png, format="PNG")
    image_bytes = png.getvalue()

    page = FakePage(
        {
            "url": "https://static.geetest.com/captcha_v3/batch/v3/x/nine/a.jpg",
            "source": "img",
            "count": 9,
        }
    )
    ctx = FakeContext(image_bytes)
    mouse = FakeClickMouse()
    solver = NineFakeSolver()
    result = slide_browser._empty_result()
    captured = {"click_config": {"pic_type": "nine", "pic": "/captcha_v3/nine/a.jpg"}}
    session = slide_browser._BrowserSession()
    out = session._solve_click_page(
        page, ctx, mouse, result, solver, captured, "ch-nine", 8000
    )
    check(
        "九宫格从子元素 img.src 取图并按 pic_type=nine 求解",
        out["success"] is True
        and out["validate"] == "nine-validate"
        and out["captcha_type"] == "nine"
        and out["pic_type"] == "nine"
        and out["pic"] == "/captcha_v3/nine/a.jpg"
        and solver.calls
        and solver.calls[0][1] == "nine"
        and solver.calls[0][0] == image_bytes
        and ctx.request.urls == [page.image_info["url"]],
        f"{out!r} calls={solver.calls!r} urls={ctx.request.urls!r}",
    )
    check(
        "九宫格按 grid_indices 点击对应格中心后再点击确认",
        len(mouse.down_positions) == 3
        and abs(mouse.down_positions[0][0] - 150.0) <= 2.0
        and abs(mouse.down_positions[0][1] - 130.0) <= 2.0
        and abs(mouse.down_positions[1][0] - 270.0) <= 2.0
        and abs(mouse.down_positions[1][1] - 250.0) <= 2.0
        and abs(mouse.down_positions[2][0] - 340.0) <= 2.0
        and abs(mouse.down_positions[2][1] - 450.0) <= 2.0,
        f"downs={mouse.down_positions!r}",
    )

    probe_mouse = FakeClickMouse()
    slide_browser._click_grid_cell_human(
        probe_mouse, {"x": 100.0, "y": 80.0, "width": 100.0, "height": 100.0}
    )
    check(
        "九宫格单格轻量点击保留短轨迹、抖动和按压间隔",
        7 <= probe_mouse.move_count <= 11
        and len(probe_mouse.down_positions) == 1
        and probe_mouse.up_count == 1
        and abs(probe_mouse.down_positions[0][0] - 150.0) <= 1.5
        and abs(probe_mouse.down_positions[0][1] - 130.0) <= 1.5,
        f"moves={probe_mouse.move_count} downs={probe_mouse.down_positions!r}",
    )

    # 取不到图片时错误阶段应为 load，题型保持 nine，不再误报成 slide
    fail_page = FakePage({})
    fail_result = slide_browser._empty_result()
    fail_out = session._solve_click_page(
        fail_page,
        FakeContext(image_bytes),
        FakeClickMouse(),
        fail_result,
        solver,
        {"click_config": {"pic_type": "nine", "pic": "/captcha_v3/nine/a.jpg"}},
        "ch-nine-fail",
        1,
    )
    check(
        "九宫格取图失败标为 load/nine 并保留原始错误",
        fail_out["success"] is False
        and fail_out["stage"] == "load"
        and fail_out["captcha_type"] == "nine"
        and fail_out["error"] == "未获取到点选图片",
        f"{fail_out!r}",
    )

    orig_solve = slide_browser.solve_v3_with_playwright
    try:
        slide_browser.solve_v3_with_playwright = lambda gt, challenge, solver=None: dict(
            fail_out
        )
        async with NineAwareClient(
            click_solver=RecordingSolver(), max_attempts=1, verify_delay=0
        ) as client:
            raised = None
            try:
                await client.solve("gt-nine", "ch-nine-fail")
            except SolveFailure as exc:
                raised = exc
        check(
            "九宫格取图失败错误文案使用 nine 且阶段为 load",
            raised is not None
            and raised.stage == "load"
            and raised.captcha_type == "nine"
            and "playwright nine failed: 未获取到点选图片" in str(raised),
            f"{raised!r}",
        )
    finally:
        slide_browser.solve_v3_with_playwright = orig_solve


async def run_async():
    await case_direct_pass()
    await case_slide_playwright()
    await case_browser_nine_and_space()
    await case_browser_nine_click()


def run():
    asyncio.run(run_async())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


run()
