"""集中解析并校验运行配置，非法值在启动时立即报错。"""

from __future__ import annotations

import math
import os


class ConfigError(RuntimeError):
    """环境变量配置非法。"""


def _env_int(
    name: str,
    default: int,
    *,
    min_value: int | None = None,
    max_value: int | None = None,
    strict_min: bool = False,
    strict_max: bool = False,
) -> int:
    raw = os.getenv(name)
    if raw is None:
        value = default
    else:
        try:
            value = int(raw.strip())
        except (ValueError, OverflowError) as exc:
            raise ConfigError(f"{name} 必须是整数，当前值: {raw!r}") from exc
    if min_value is not None and (value <= min_value if strict_min else value < min_value):
        op = ">" if strict_min else ">="
        raise ConfigError(f"{name} 必须 {op} {min_value}，当前值: {value}")
    if max_value is not None:
        if strict_max and value >= max_value:
            raise ConfigError(f"{name} 必须 < {max_value}，当前值: {value}")
        if not strict_max and value > max_value:
            raise ConfigError(f"{name} 必须 <= {max_value}，当前值: {value}")
    return value


def _env_float(
    name: str,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    strict_min: bool = False,
    strict_max: bool = False,
) -> float:
    raw = os.getenv(name)
    if raw is None:
        value = default
    else:
        try:
            value = float(raw.strip())
        except (ValueError, OverflowError) as exc:
            raise ConfigError(f"{name} 必须是数字，当前值: {raw!r}") from exc
    if not math.isfinite(value):
        raise ConfigError(f"{name} 必须是有限数字，当前值: {raw!r}")
    if min_value is not None and (value <= min_value if strict_min else value < min_value):
        op = ">" if strict_min else ">="
        raise ConfigError(f"{name} 必须 {op} {min_value}，当前值: {value}")
    if max_value is not None:
        if strict_max and value >= max_value:
            raise ConfigError(f"{name} 必须 < {max_value}，当前值: {value}")
        if not strict_max and value > max_value:
            raise ConfigError(f"{name} 必须 <= {max_value}，当前值: {value}")
    return value


# v3 每个 worker 独占一个线程、Xvfb 虚拟显示和 Chromium 进程，可配置多 worker 并发。
V3_WORKERS = _env_int("V3_WORKERS", 1, min_value=1, max_value=4)
V3_CONCURRENCY = V3_WORKERS

if "V4_MAX_CONCURRENCY" in os.environ:
    V4_MAX_CONCURRENCY = _env_int("V4_MAX_CONCURRENCY", 2, min_value=1, max_value=16)
    V4_CONCURRENCY_SOURCE = "V4_MAX_CONCURRENCY"
elif "MAX_CONCURRENCY" in os.environ:
    # 兼容旧配置：MAX_CONCURRENCY 现在作为 v4 并发上限的旧别名。
    V4_MAX_CONCURRENCY = _env_int("MAX_CONCURRENCY", 2, min_value=1, max_value=16)
    V4_CONCURRENCY_SOURCE = "MAX_CONCURRENCY"
else:
    V4_MAX_CONCURRENCY = 2
    V4_CONCURRENCY_SOURCE = "default"

QUEUE_TIMEOUT = _env_float("QUEUE_TIMEOUT", 10.0, min_value=0.0, max_value=120.0)
SOLVE_TIMEOUT = _env_float(
    "SOLVE_TIMEOUT", 100.0, min_value=0.0, max_value=120.0,
    strict_min=True, strict_max=True,
)
PLAYWRIGHT_TIMEOUT = _env_float(
    "PLAYWRIGHT_TIMEOUT", 30.0, min_value=0.0, max_value=120.0,
    strict_min=True, strict_max=True,
)
RETRY_AFTER = _env_int("RETRY_AFTER", 5, min_value=0, max_value=3600)
RATE_LIMIT_RPM = _env_int("RATE_LIMIT_RPM", 0, min_value=0, max_value=100000)
AUTH_FAIL_MAX = _env_int("AUTH_FAIL_MAX", 60, min_value=0, max_value=10000)
AUTH_FAIL_WINDOW = _env_int("AUTH_FAIL_WINDOW", 60, min_value=1, max_value=86400)
INVALID_PARAM_MAX = _env_int("INVALID_PARAM_MAX", 60, min_value=0, max_value=10000)
INVALID_PARAM_WINDOW = _env_int("INVALID_PARAM_WINDOW", 60, min_value=1, max_value=86400)
MOCK_DELAY = _env_float("MOCK_DELAY", 0.0, min_value=0.0)