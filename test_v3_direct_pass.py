"""v3 登录验证码分支回归测试：不加载模型、不发真实网络请求。

覆盖：
- ajax.php 返回 result="success" 时直接返回 validate（不再抛不支持的题型）；
- result="success" 但缺少 validate 时报协议错误；
- result="click" 且图片为 pic_type="space" 时快速报错，不调用求解器；
- click 分支按 gtlv 原流程委派；
- slide 分支开启 Playwright 时直接走浏览器，关闭时才委派 gtlv；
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

from gt_nine import NineAwareClient, SpaceCaptchaUnsupportedError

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
    orig_solve = slide_browser.solve_slide_with_playwright
    os.environ["SLIDE_PLAYWRIGHT_FALLBACK"] = "1"
    try:
        pw_calls = []
        gtlv_calls = []

        def fake_pw_ok(gt, challenge):
            pw_calls.append((gt, challenge))
            return {
                "success": True,
                "validate": "pw-validate",
                "challenge": "pw-challenge-new",
                "stage": "success",
                "solver": "playwright",
            }

        slide_browser.solve_slide_with_playwright = fake_pw_ok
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
        check(
            "开启 Playwright 时 slide 直接走浏览器，不调用 gtlv",
            result.challenge == "pw-challenge-new"
            and result.validate == "pw-validate"
            and result.captcha_type == "slide"
            and solver_label == "playwright"
            and pw_calls == [("gt-abc", "challenge-4b")]
            and gtlv_calls == [],
            f"{result!r} pw={pw_calls} gtlv={gtlv_calls}",
        )

        # Playwright 失败时不回退 gtlv，并保留结构化阶段
        slide_browser.solve_slide_with_playwright = lambda gt, challenge: {
            "success": False,
            "stage": "verify_failed",
            "error": "drag mismatch",
            "challenge_expired": True,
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
            and gtlv_calls == [],
            repr(raised),
        )
    finally:
        slide_browser.solve_slide_with_playwright = orig_solve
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
    await case_unknown_type()


def run():
    asyncio.run(run_async())
    print(f"\n结果: {PASS} 通过, {FAIL} 失败")
    sys.exit(1 if FAIL else 0)


run()