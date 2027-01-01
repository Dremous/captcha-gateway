"""线程安全、带过期清理和容量上限的滑动时间窗计数缓存。"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from typing import Callable


def _validated_window(window_seconds: float) -> float:
    try:
        value = float(window_seconds)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("window_seconds 必须是有限数字") from None
    if not math.isfinite(value):
        raise ValueError("window_seconds 必须是有限数字")
    return max(0.001, value)


class SlidingWindowLimiter:
    """按 key 统计滑动时间窗内的事件次数。

    - 每个 key 只保留时间窗内的事件；
    - 周期性清理过期 key，并对活跃 key 数量设置硬上限（超出时淘汰最久未使用的 key）；
    - 所有操作在锁内完成，可安全用于多线程 FastAPI 服务。
    """

    def __init__(
        self,
        window_seconds: float,
        max_keys: int = 2048,
        *,
        sweep_interval: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.window = _validated_window(window_seconds)
        self.max_keys = max(1, int(max_keys))
        if sweep_interval is None:
            sweep_interval = min(max(self.window, 1.0), 60.0)
        self._sweep_interval = max(0.001, float(sweep_interval))
        self._clock = clock or time.monotonic
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._next_sweep = float("-inf")

    def _prune_deque(self, dq: deque[float], now: float) -> None:
        while dq and now - dq[0] >= self.window:
            dq.popleft()

    def _sweep_locked(self, now: float) -> None:
        if now < self._next_sweep:
            return
        for key in list(self._events):
            dq = self._events[key]
            self._prune_deque(dq, now)
            if not dq:
                self._events.pop(key, None)
        self._next_sweep = now + self._sweep_interval
        self._evict_locked()

    def _evict_locked(self) -> None:
        while len(self._events) > self.max_keys:
            self._events.popitem(last=False)

    def _prune_key_locked(self, key: str, now: float) -> deque[float] | None:
        dq = self._events.get(key)
        if dq is None:
            return None
        self._prune_deque(dq, now)
        if not dq:
            self._events.pop(key, None)
            return None
        self._events.move_to_end(key)
        return dq

    def retry_after(self, key: str, limit: int) -> int | None:
        """事件数达到上限时返回建议等待秒数，否则返回 None（不记录事件）。"""
        if limit <= 0:
            return None
        now = self._clock()
        with self._lock:
            self._sweep_locked(now)
            dq = self._prune_key_locked(key, now)
            if dq is not None and len(dq) >= limit:
                return max(1, math.ceil(self.window - (now - dq[0])))
        return None

    def record(self, key: str) -> None:
        """给 key 记录一次事件。"""
        now = self._clock()
        with self._lock:
            self._sweep_locked(now)
            dq = self._prune_key_locked(key, now)
            if dq is None:
                dq = deque()
                self._events[key] = dq
            self._events.move_to_end(key)
            dq.append(now)
            self._evict_locked()

    def consume(self, key: str, limit: int) -> int | None:
        """原子检查并记录一次事件；超限时不记录并返回建议等待秒数。"""
        if limit <= 0:
            return None
        now = self._clock()
        with self._lock:
            self._sweep_locked(now)
            dq = self._prune_key_locked(key, now)
            if dq is not None and len(dq) >= limit:
                return max(1, math.ceil(self.window - (now - dq[0])))
            if dq is None:
                dq = deque()
                self._events[key] = dq
            self._events.move_to_end(key)
            dq.append(now)
            self._evict_locked()
        return None

    def set_window(self, window_seconds: float) -> None:
        """动态调整统计窗口；窗口变化时清空已有计数，避免旧窗口数据残留。"""
        new_window = _validated_window(window_seconds)
        if abs(new_window - self.window) < 1e-9:
            return
        now = self._clock()
        with self._lock:
            self.window = new_window
            self._sweep_interval = min(max(self.window, 1.0), 60.0)
            self._events.clear()
            self._next_sweep = now + self._sweep_interval

    def clear(self, key: str) -> None:
        """清除某个 key 的计数。"""
        with self._lock:
            self._events.pop(key, None)

    def sweep(self) -> int:
        """主动清理过期 key，返回清理后保留的 key 数量。"""
        now = self._clock()
        with self._lock:
            self._sweep_locked(now)
            return len(self._events)

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)