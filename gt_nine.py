"""极验 v3 点选（含「九宫格 nine」）协议适配。

gtlv 0.1.6 的 ``click_w`` 只按图标点选/文字点选的 ``x_y``（0~10000 归一化）
格式编码 ``a``，且不携带 ``pic`` 字段；而真实 v3 九宫格返回
``pic_type="nine"``，答案 ``a`` 必须是 1 基的 ``col_row``（例如 ``2_1,3_3``），
且当前 click.3.1.2 载荷还要求带上 ``get.php`` 返回的 ``pic`` 路径。

本模块在 gtlv.Client 上做最小扩展：
- 支持 ``ajax.php`` 直接返回 ``result="success"`` 的「免识别直接通过」分支；
- 记录每次 get.php / refresh.php 返回的 ``pic`` 与 ``pic_type``；
- 九宫格使用 GridSolver 给出的格子索引编码 ``col_row``；
- 其余题型（icon/icon1/文字点选）继续使用原来的 ``x_y`` 坐标编码；
- 遇到 ``pic_type="space"``（3D 空间点选）立即报错，避免白跑本地求解器；
- 统一使用完整 challenge 计算 ``rp``（gt + challenge + passtime）。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any, Sequence

from gtlv.client import Client, Validation, _LOCAL_SOLVE_ERRORS, _RetryableSolveError
from gtlv.crypto import _click_key, _environment, _encrypt_payload
from gtlv.exceptions import ProtocolError, SolverRequiredError, UnsupportedCaptchaTypeError

from blocking import run_blocking
from errors import SolveFailure


def _solver_label(solver: Any) -> str:
    inner = getattr(solver, "_solver", None)
    if inner is None:
        inner = getattr(solver, "solver", None)
    if inner is None:
        inner = solver
    if type(inner).__name__ == "RoutingClickSolver":
        inner = getattr(inner, "_fallback", inner)
    name = type(inner).__name__
    if "Grid" in name or "Hybrid" in name:
        return "grid"
    return "gtlv"


def _classify_slide_protocol_error(exc: Exception) -> str:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "timeout"
    text = str(exc).lower()
    if any(word in text for word in ("verify", "fail", "expired", "challenge", "validate")):
        return "verify"
    return "load"


class SpaceCaptchaUnsupportedError(RuntimeError):
    """极验 v3 下发的 space（3D 场景空间点选）题型，当前求解器不支持。"""


def nine_answer(cells: Sequence[int]) -> str:
    """把 0 基九宫格索引（行优先 0..8）编码为 nine 题型的 1 基 `col_row`。"""
    if not cells:
        raise ValueError("cells must not be empty")
    points = []
    for index in cells:
        index = int(index)
        if not 0 <= index < 9:
            raise ValueError(f"grid index out of range: {index}")
        col = index % 3 + 1
        row = index // 3 + 1
        points.append(f"{col}_{row}")
    return ",".join(points)


def build_click_payload(
    *,
    a: str,
    pic: str,
    gt: str,
    challenge: str,
    pass_time: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """构造点选 ajax.php 的明文载荷（字段顺序对齐 click.3.1.2）。"""
    if not a:
        raise ValueError("a must not be empty")
    if not pic:
        raise ValueError("pic must not be empty")
    if not gt or not challenge:
        raise ValueError("gt and challenge must not be empty")
    if pass_time is None:
        pass_time = 1300 + time.time_ns() % 700
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    rp = hashlib.md5(f"{gt}{challenge}{pass_time}".encode()).hexdigest()
    return {
        "lang": "zh-cn",
        "passtime": pass_time,
        "a": a,
        "pic": pic,
        "tt": "",
        "ep": _environment(now_ms),
        "h9s9": "1816378497",
        "rp": rp,
    }


def click_w(
    *,
    result: Any,
    pic: str,
    pic_type: str,
    gt: str,
    challenge: str,
) -> str:
    """按题型生成点选验证码的 ``w``。"""
    if pic_type == "nine":
        cells = getattr(result, "grid_indices", None)
        if not cells:
            raise ValueError("nine captcha result is missing grid_indices")
        a = nine_answer(cells)
    else:
        a = _click_key(list(result.coords))
    payload = build_click_payload(a=a, pic=pic, gt=gt, challenge=challenge)
    return _encrypt_payload(payload)


class NineAwareClient(Client):
    """记录 pic/pic_type 并按题型正确编码答案的 gtlv.Client。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.pic_path = ""
        self.pic_type = ""
        self.last_answer = ""
        self.last_stage = "load"
        self.last_captcha_type: str | None = None
        self.last_solver: str | None = None
        self.last_challenge_expired = False
        self.last_slide_result: dict | None = None

    def _remember_pic(self, data: dict) -> None:
        pic = data.get("pic")
        if isinstance(pic, str) and pic:
            self.pic_path = pic
        pic_type = data.get("pic_type")
        if isinstance(pic_type, str) and pic_type:
            self.pic_type = pic_type

    def _reject_unsupported_pic_type(self) -> None:
        if self.pic_type == "space":
            self.last_captcha_type = "space"
            self.last_stage = "unsupported"
            self.last_solver = "none"
            self.last_challenge_expired = False
            raise SpaceCaptchaUnsupportedError(
                "不支持的验证码题型 pic_type=space（3D 空间点选），请重新获取验证码"
            )

    async def _solve_v3_browser(self, gt: str, challenge: str) -> Validation:
        """开启 Playwright 时完全在浏览器内完成题型判别与求解。

        不再调用 get.php/ajax.php 预检，避免提前消费同一 challenge。
        """
        from slide_browser import map_result_stage, solve_v3_with_playwright

        solver = getattr(self, "_click_solver", None)
        if solver is None and getattr(self, "_lazy_click_solver", False):
            try:
                solver = await self._get_click_solver()
            except AttributeError:
                solver = None
        self.last_solver = "playwright"
        self.last_stage = "load"
        self.last_challenge_expired = False
        self.last_slide_result = None
        result = await run_blocking(
            solve_v3_with_playwright, gt, challenge, solver
        )
        captcha_type = str(result.get("captcha_type") or "")
        if captcha_type == "slide":
            detect = result.get("detect")
            detect = detect if isinstance(detect, dict) else {}
            self.last_slide_result = {
                "success": bool(result.get("success")),
                "stage": result.get("stage"),
                "error": str(result.get("error") or ""),
                "distance": result.get("distance"),
                "slider_moved": result.get("slider_moved"),
                "matchScore": detect.get("matchScore"),
                "mouse_backend": result.get("mouse_backend"),
                "challenge_expired": bool(result.get("challenge_expired")),
                "captcha_type": "slide",
                "detect": detect,
            }
        if captcha_type == "space" or result.get("stage") == "unsupported":
            self.last_captcha_type = captcha_type or "space"
            self.last_stage = "unsupported"
            self.last_solver = "none"
            self.last_challenge_expired = False
            raise SpaceCaptchaUnsupportedError(
                "不支持的验证码题型 pic_type=space（3D 空间点选），请重新获取验证码"
            )
        pic_type = str(result.get("pic_type") or "")
        if pic_type:
            self.pic_type = pic_type
        pic = str(result.get("pic") or "")
        if pic:
            self.pic_path = pic
        coords = result.get("coords") or []
        if coords:
            if captcha_type == "nine" and result.get("grid_indices"):
                try:
                    self.last_answer = nine_answer(result["grid_indices"])
                except Exception:
                    self.last_answer = ""
            if not self.last_answer:
                try:
                    self.last_answer = _click_key(
                        [(float(c[0]), float(c[1])) for c in coords]
                    )
                except Exception:
                    self.last_answer = ""
        if result.get("success") and result.get("validate"):
            self.last_stage = "verify"
            self.last_solver = "playwright"
            self.last_challenge_expired = False
            final_type = captcha_type or "slide"
            self.last_captcha_type = None if final_type == "success" else final_type
            return Validation(
                gt,
                result.get("challenge") or challenge,
                result["validate"],
                final_type,
            )
        stage, expired = map_result_stage(str(result.get("stage") or "unknown"))
        if result.get("challenge_expired") is True:
            expired = True
        self.last_stage = stage
        self.last_challenge_expired = expired
        self.last_captcha_type = captcha_type or "slide"
        self.last_solver = "playwright"
        detail = result.get("error") or "unknown error"
        label = (
            "slide"
            if self.last_captcha_type == "slide"
            else self.last_captcha_type
        )
        raise SolveFailure(
            f"playwright {label} failed: {detail}",
            stage=stage,
            captcha_type=self.last_captcha_type,
            challenge_expired=expired,
            solver="playwright",
        )

    async def solve(self, gt: str, challenge: str) -> Validation:
        """求解一组 v3 challenge。

        开启 Playwright 时在浏览器内直接区分直通/滑块/点选/文字点选/九宫格，
        不提前请求 get.php/ajax.php；关闭时保留 gtlv 原有协议流程。
        """
        if not gt or not challenge:
            raise ValueError("gt and challenge must not be empty")
        from slide_browser import slide_fallback_enabled

        if slide_fallback_enabled():
            return await self._solve_v3_browser(gt, challenge)
        self.last_stage = "load"
        self.last_captcha_type = None
        self.last_solver = "gtlv"
        self.last_challenge_expired = False
        await self._get_cs(gt, challenge)
        data = await self._get_jsonp(
            self.visit_base_url + "/ajax.php",
            {"gt": gt, "challenge": challenge},
        )
        captcha_type = data.get("result")
        if captcha_type == "success":
            validate = data.get("validate")
            if not isinstance(validate, str) or not validate:
                self.last_stage = "verify"
                self.last_captcha_type = "v3"
                raise ProtocolError("ajax.php returned result=success without validate")
            return Validation(gt, challenge, validate, "success")
        if captcha_type == "click":
            self.last_captcha_type = "nine" if self.pic_type == "nine" else "click"
            solver = await self._get_click_solver()
            if solver is None:
                self.last_stage = "unknown"
                self.last_solver = "none"
                raise SolverRequiredError("click captcha requires a Solver")
            validate = await self._click_validate(gt, challenge, solver)
            self.last_stage = "verify"
            return Validation(gt, challenge, validate, "click")
        if captcha_type == "slide":
            self.last_captcha_type = "slide"
            from slide_browser import (
                map_result_stage,
                slide_fallback_enabled,
                solve_slide_with_playwright,
            )

            # 开启 Playwright 时直接作为 v3 滑块首选：gtlv 先走 _slide_validate
            # 会在失败时消耗 challenge，随后浏览器回退只能拿到 old challenge。
            if slide_fallback_enabled():
                self.last_solver = "playwright"
                self.last_stage = "load"
                self.last_challenge_expired = False
                result = await run_blocking(
                    solve_slide_with_playwright, gt, challenge
                )
                if result.get("success") and result.get("validate"):
                    self.last_stage = "verify"
                    self.last_solver = "playwright"
                    return Validation(
                        gt,
                        result.get("challenge") or challenge,
                        result["validate"],
                        "slide",
                    )
                stage, expired = map_result_stage(
                    str(result.get("stage") or "unknown")
                )
                self.last_stage = stage
                self.last_challenge_expired = expired
                detail = result.get("error") or "unknown error"
                raise SolveFailure(
                    f"playwright slide failed: {detail}",
                    stage=stage,
                    captcha_type="slide",
                    challenge_expired=expired,
                    solver="playwright",
                )

            self.last_solver = "gtlv"
            self.last_stage = "load"
            try:
                final_challenge, validate = await self._slide_validate(gt, challenge)
            except Exception as protocol_exc:
                self.last_stage = _classify_slide_protocol_error(protocol_exc)
                self.last_challenge_expired = self.last_stage == "verify"
                raise
            self.last_stage = "verify"
            return Validation(gt, final_challenge, validate, "slide")
        self.last_captcha_type = str(captcha_type) if captcha_type else None
        self.last_stage = "unsupported"
        self.last_solver = "none"
        raise UnsupportedCaptchaTypeError(str(captcha_type))

    async def _get_click_image(self, gt: str, challenge: str) -> str:
        self.last_stage = "load"
        self.last_challenge_expired = False
        data = await self._get_jsonp(
            self.visit_base_url + "/get.php",
            self._image_params(gt, challenge, "click"),
        )
        self._remember_pic(data)
        self._reject_unsupported_pic_type()
        return self._image_url(data, "static_servers", "pic")

    async def _refresh_click(self, gt: str, challenge: str) -> str:
        self.last_stage = "load"
        self.last_challenge_expired = False
        data = await self._get_jsonp(
            self.visit_base_url + "/refresh.php",
            {"gt": gt, "challenge": challenge},
        )
        self._remember_pic(data)
        self._reject_unsupported_pic_type()
        return self._image_url(data, "image_servers", "pic")

    async def _click_attempt(
        self, gt: str, challenge: str, image_url: str, solver: Any
    ) -> str:
        issued = time.monotonic()
        self.last_captcha_type = "nine" if self.pic_type == "nine" else "click"
        self.last_solver = _solver_label(solver)
        self.last_stage = "load"
        self.last_challenge_expired = False
        image = await self._download(image_url)
        self.last_stage = "recognize"
        try:
            if getattr(solver, "supports_pic_type", False):
                result = await run_blocking(solver.solve, image, pic_type=self.pic_type)
            else:
                result = await run_blocking(solver.solve, image)
        except _LOCAL_SOLVE_ERRORS as exc:
            raise _RetryableSolveError() from exc
        coords = list(result.coords)
        if not coords:
            raise _RetryableSolveError() from RuntimeError("solver returned no matches")
        if self.min_margin > 0.0:
            margin = getattr(result, "margin", None)
            if margin is not None and margin < self.min_margin:
                from gtlv.exceptions import UnsolvableImageError

                raise _RetryableSolveError() from UnsolvableImageError(
                    "assignment margin {:.4f} below min_margin {:.4f}".format(
                        margin, self.min_margin
                    )
                )
        try:
            w = click_w(
                result=result,
                pic=self.pic_path,
                pic_type=self.pic_type,
                gt=gt,
                challenge=challenge,
            )
        except ValueError as exc:
            raise _RetryableSolveError() from exc
        if self.pic_type == "nine":
            cells = getattr(result, "grid_indices", None) or []
            self.last_answer = nine_answer(cells)
        else:
            self.last_answer = _click_key(coords)
        await self._sleep_until(issued)
        self.last_stage = "verify"
        try:
            return await self._verify(gt, challenge, w)
        except Exception:
            self.last_challenge_expired = True
            raise
