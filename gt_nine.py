"""极验 v3 浏览器统一求解适配层。

v3 请求固定由 Playwright 加载极验官方页面，在浏览器内完成直通/滑块/图标点选/
文字点选/九宫格等题型的判别与提交；本模块负责把浏览器结果适配为
``gtlv.Validation``，并记录题型、图片、答案和失败阶段等诊断信息。
"""

from __future__ import annotations

from typing import Sequence

from gtlv.client import Validation
from gtlv.crypto import _click_key

from blocking import run_blocking
from errors import SolveFailure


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


class NineAwareClient:
    """调用 Playwright 统一求解，并记录 v3 题型/答案与失败阶段。"""

    def __init__(self, *, click_solver=None, **_: object):
        self._click_solver = click_solver
        self.pic_path = ""
        self.pic_type = ""
        self.last_answer = ""
        self.last_stage = "load"
        self.last_captcha_type: str | None = None
        self.last_solver: str | None = None
        self.last_challenge_expired = False
        self.last_slide_result: dict | None = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return None

    async def solve(self, gt: str, challenge: str) -> Validation:
        """在浏览器内完成题型判别与求解，不发起 gtlv HTTP 预检。"""
        if not gt or not challenge:
            raise ValueError("gt and challenge must not be empty")
        from slide_browser import map_result_stage, solve_v3_with_playwright

        solver = getattr(self, "_click_solver", None)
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
