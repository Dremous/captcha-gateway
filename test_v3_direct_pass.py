"""v3 登录验证码分支回归测试：不加载模型、不发真实网络请求。

覆盖：
- ajax.php 返回 result="success" 时直接返回 validate（不再抛不支持的题型）；
- result="success" 但缺少 validate 时报协议错误；
- result="click" 且图片为 pic_type="space" 时快速报错，不调用求解器；
- click 分支按 gtlv 原流程委派；
- slide 分支开启 Playwright 时直接走浏览器，关闭时才委派 gtlv；
- 开启 Playwright 时直通 / 九宫格 / space 均由浏览器分支统一处理且零 HTTP 预检；
- 未知 result 仍抛 UnsupportedCaptchaTypeError。
"""

import asyncio
import json
import os
import sys
from urllib.parse import urlsplit

import slide_browser
from errors import SolveFailure
from gtlv import ProtocolError, UnsupportedCaptchaTypeError
from gtlv.client import Validation

from gt_nine import NineAwareClient, SpaceCaptchaUnsupportedError, nine_answer

# 本文件前半部分验证关闭浏览器时的 gtlv 协议适配；浏览器分支用例内部再显式开启。
os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "0"

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


class FakeResponse:
    def __init__(self, callback: str, payload: dict):
        self.status_code = 200
        self.text = f"{callback}({json.dumps(payload)})"

    def raise_for_status(self):
        return None


class FakeHttp:
    """按完整 URL 路由返回预设 JSONP data 的假异步 HTTP 客户端。"""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[tuple[str, dict]] = []

    async def get(self, url: str, params=None):
        params = dict(params or {})
        self.calls.append((url, params))
        handler = self.routes[url]
        data = handler(params) if callable(handler) else handler
        return FakeResponse(params["callback"], {"status": "success", "data": data})


class RecordingSolver:
    def __init__(self):
        self.called = False

    def solve(self, image: bytes):
        self.called = True
        raise RuntimeError("solver should not be called")


CS_URL = "https://api.geetest.com/get.php"
AJAX_URL = "http://api.geevisit.com/ajax.php"
IMAGE_URL = "http://api.geevisit.com/get.php"
CS_DATA = {"c": [1, 2, 3, 4], "s": "abcd"}


def paths(http: FakeHttp) -> list[str]:
    return [urlsplit(url).path for url, _ in http.calls]


async def case_direct_pass():
    http = FakeHttp(
        {
            CS_URL: CS_DATA,
            AJAX_URL: {"result": "success", "validate": "auto-validate-123", "score": 1},
        }
    )
    solver = RecordingSolver()
    async with NineAwareClient(
        click_solver=solver, http_client=http, max_attempts=1, verify_delay=0
    ) as client:
        result = await client.solve("gt-abc", "challenge-1")
    check(
        "result=success 直接返回 validate",
        isinstance(result, Validation)
        and result.validate == "auto-validate-123"
        and result.challenge == "challenge-1"
        and result.captcha_type == "success",
        str(result),
    )
    check("直接通过时不调用求解器", not solver.called)
    check(
        "直接通过只请求 c/s 与 ajax.php",
        paths(http) == ["/get.php", "/ajax.php"],
        str(http.calls),
    )


async def case_success_without_validate():
    http = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "success"}})
    raised = None
    async with NineAwareClient(
        click_solver=RecordingSolver(), http_client=http, max_attempts=1, verify_delay=0
    ) as client:
        try:
            await client.solve("gt-abc", "challenge-1b")
        except ProtocolError as exc:
            raised = exc
    check(
        "result=success 缺少 validate 报 ProtocolError",
        raised is not None and "validate" in str(raised),
        repr(raised),
    )


async def case_space_fast_fail():
    http = FakeHttp(
        {
            CS_URL: CS_DATA,
            AJAX_URL: {"result": "click"},
            IMAGE_URL: {
                "pic_type": "space",
                "pic": "/nerualpic/space/demo.jpg",
                "static_servers": ["static.geetest.com/"],
                "sign": "请_点击_在小尺寸灰色多面体后面的圆柱体。",
            },
        }
    )
    solver = RecordingSolver()
    raised = None
    async with NineAwareClient(
        click_solver=solver, http_client=http, max_attempts=1, verify_delay=0
    ) as client:
        try:
            await client.solve("gt-abc", "challenge-2")
        except SpaceCaptchaUnsupportedError as exc:
            raised = exc
    check(
        "pic_type=space 快速失败并给出明确原因",
        raised is not None and "space" in str(raised) and "空间点选" in str(raised),
        repr(raised),
    )
    check("space 不调用求解器", not solver.called)
    check(
        "space 只请求 c/s、ajax、图片配置三次",
        paths(http) == ["/get.php", "/ajax.php", "/get.php"],
        str(paths(http)),
    )


async def case_click_delegates():
    http = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "click"}})
    calls = []
    async with NineAwareClient(
        click_solver=object(), http_client=http, max_attempts=1, verify_delay=0
    ) as client:

        async def fake_click_validate(gt, challenge, solver):
            calls.append((gt, challenge, solver))
            return "click-validate"

        client._click_validate = fake_click_validate
        result = await client.solve("gt-abc", "challenge-3")
    check(
        "click 分支复用 _click_validate",
        result.validate == "click-validate"
        and result.captcha_type == "click"
        and len(calls) == 1
        and calls[0][0] == "gt-abc"
        and calls[0][1] == "challenge-3",
        str(result),
    )


async def case_slide_delegates():
    old_fallback = os.environ.get("SLIDE_PLAYWRIGHT_FALLBACK")
    os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "0"
    try:
        http = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "slide"}})
        calls = []
        async with NineAwareClient(
            click_solver=object(), http_client=http, max_attempts=1, verify_delay=0
        ) as client:

            async def fake_slide_validate(gt, challenge):
                calls.append((gt, challenge))
                return "slide-challenge-new", "slide-validate"

            client._slide_validate = fake_slide_validate
            result = await client.solve("gt-abc", "challenge-4")
        check(
            "关闭 Playwright 时 slide 分支复用 _slide_validate 并保留新 challenge",
            result.challenge == "slide-challenge-new"
            and result.validate == "slide-validate"
            and result.captcha_type == "slide"
            and len(calls) == 1,
            str(result),
        )
    finally:
        if old_fallback is None:
            os.environ.pop("SLIDE_PLAYWRIGHT_FALLBACK", None)
        else:
            os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = old_fallback


async def case_slide_playwright_primary():
    old_fallback = os.environ.get("SLIDE_PLAYWRIGHT_FALLBACK")
    orig_solve = slide_browser.solve_v3_with_playwright
    os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "1"
    try:
        pw_calls = []
        gtlv_calls = []

        def fake_pw_ok(gt, challenge, solver=None):
            pw_calls.append((gt, challenge))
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
        http = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "slide"}})
        async with NineAwareClient(
            click_solver=object(), http_client=http, max_attempts=1, verify_delay=0
        ) as client:

            async def fake_slide_validate(gt, challenge):
                gtlv_calls.append((gt, challenge))
                return "gtlv-challenge", "gtlv-validate"

            client._slide_validate = fake_slide_validate
            result = await client.solve("gt-abc", "challenge-4b")
            solver_label = client.last_solver
            slide_summary = client.last_slide_result
        check(
            "开启 Playwright 时由浏览器统一求解，不做 gtlv HTTP 预检",
            result.challenge == "pw-challenge-new"
            and result.validate == "pw-validate"
            and result.captcha_type == "slide"
            and solver_label == "playwright"
            and pw_calls == [("gt-abc", "challenge-4b")]
            and gtlv_calls == []
            and http.calls == [],
            f"{result!r} pw={pw_calls} gtlv={gtlv_calls} http={http.calls}",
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

        # Playwright 失败时不回退 gtlv，并保留结构化阶段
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
        http2 = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "slide"}})
        async with NineAwareClient(
            click_solver=object(), http_client=http2, max_attempts=1, verify_delay=0
        ) as client:
            client._slide_validate = fake_slide_validate
            raised = None
            try:
                await client.solve("gt-abc", "challenge-4c")
            except SolveFailure as exc:
                raised = exc
        check(
            "Playwright 失败抛 SolveFailure 且不回退 gtlv",
            raised is not None
            and raised.stage == "verify"
            and raised.captcha_type == "slide"
            and raised.challenge_expired is True
            and raised.solver == "playwright"
            and "drag mismatch" in str(raised)
            and gtlv_calls == []
            and http2.calls == [],
            repr(raised),
        )
        check(
            "Playwright 滑块失败时保留诊断信息",
            client.last_slide_result is not None
            and client.last_slide_result.get("stage") == "verify_failed"
            and client.last_slide_result.get("distance") == 150.0
            and client.last_slide_result.get("slider_moved") == 150.0
            and client.last_slide_result.get("matchScore") == 0.998
            and "drag mismatch" in client.last_slide_result.get("error", ""),
            str(client.last_slide_result),
        )
    finally:
        slide_browser.solve_v3_with_playwright = orig_solve
        if old_fallback is None:
            os.environ.pop("SLIDE_PLAYWRIGHT_FALLBACK", None)
        else:
            os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = old_fallback


async def case_browser_unified_dispatch():
    old_fallback = os.environ.get("SLIDE_PLAYWRIGHT_FALLBACK")
    orig_solve = slide_browser.solve_v3_with_playwright
    os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "1"
    try:
        # 1) 浏览器直通：不做任何 HTTP 预检、不加载求解器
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
        http = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "slide"}})
        solver = RecordingSolver()
        async with NineAwareClient(
            click_solver=solver, http_client=http, max_attempts=1, verify_delay=0
        ) as client:
            result = await client.solve("gt-b", "ch-b")
        check(
            "浏览器直通返回 validate 且零 HTTP 预检",
            result.validate == "browser-direct"
            and result.captcha_type == "success"
            and calls == [("gt-b", "ch-b", solver)]
            and http.calls == []
            and not solver.called,
            f"{result!r} calls={calls} http={http.calls}",
        )

        # 2) 浏览器九宫格：保存 pic/pic_type/答案，供失败样本捕获使用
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
        http2 = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "slide"}})
        async with NineAwareClient(
            click_solver=RecordingSolver(), http_client=http2, max_attempts=1, verify_delay=0
        ) as client:
            result = await client.solve("gt-n", "ch-n")
            pic_type = client.pic_type
            pic_path = client.pic_path
            answer = client.last_answer
        check(
            "浏览器九宫格成功时记录题型/图片/九宫格答案",
            result.captcha_type == "nine"
            and pic_type == "nine"
            and pic_path == "pic/nine.jpg"
            and answer == nine_answer([0, 4])
            and http2.calls == [],
            f"{result!r} {pic_type} {pic_path} {answer} {http2.calls}",
        )

        # 3) 浏览器遇到 space 题型快速报不支持
        slide_browser.solve_v3_with_playwright = lambda gt, challenge, solver=None: {
            "success": False,
            "stage": "unsupported",
            "captcha_type": "space",
            "error": "unsupported space",
        }
        http3 = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "slide"}})
        raised = None
        async with NineAwareClient(
            click_solver=RecordingSolver(), http_client=http3, max_attempts=1, verify_delay=0
        ) as client:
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
            "浏览器识别 space 题型时快速报不支持且不消耗 challenge",
            raised is not None
            and attrs == ("unsupported", "space", "none", False)
            and http3.calls == [],
            f"{raised!r} attrs={attrs} http={http3.calls}",
        )
    finally:
        slide_browser.solve_v3_with_playwright = orig_solve
        if old_fallback is None:
            os.environ.pop("SLIDE_PLAYWRIGHT_FALLBACK", None)
        else:
            os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = old_fallback


async def case_unknown_type():
    http = FakeHttp({CS_URL: CS_DATA, AJAX_URL: {"result": "maze"}})
    raised = None
    async with NineAwareClient(
        click_solver=object(), http_client=http, max_attempts=1, verify_delay=0
    ) as client:
        try:
            await client.solve("gt-abc", "challenge-5")
        except UnsupportedCaptchaTypeError as exc:
            raised = exc
    check(
        "未知 result 仍抛 UnsupportedCaptchaTypeError",
        raised is not None and raised.captcha_type == "maze",
        repr(raised),
    )


async def run_async():
    await case_direct_pass()
    await case_success_without_validate()
    await case_space_fast_fail()
    await case_click_delegates()
    await case_slide_delegates()
    await case_slide_playwright_primary()
    await case_browser_unified_dispatch()
    await case_unknown_type()


def run():
    asyncio.run(run_async())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


run()