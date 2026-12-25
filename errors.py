"""识别失败的结构化阶段信息。"""

from __future__ import annotations

STAGES = ("load", "recognize", "verify", "timeout", "unsupported", "unknown")


class SolveFailure(RuntimeError):
    """带阶段信息的识别失败异常，便于日志和调用方判断是否值得重试。"""

    def __init__(
        self,
        message: str,
        *,
        stage: str = "unknown",
        captcha_type: str | None = None,
        challenge_expired: bool = False,
        solver: str | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage if stage in STAGES else "unknown"
        self.captcha_type = captcha_type
        self.challenge_expired = bool(challenge_expired)
        self.solver = solver

    def meta(self) -> dict:
        return {
            "error_stage": self.stage,
            "captcha_type": self.captcha_type,
            "challenge_expired": self.challenge_expired,
            "solver": self.solver,
        }