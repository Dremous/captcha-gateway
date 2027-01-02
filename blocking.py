"""有界阻塞任务池。

求解器推理、求解器构建和 Playwright 兜底都是同步阻塞任务；如果直接使用
asyncio 的默认线程池，请求超时后后台线程仍会继续运行并绕过并发配额。
本模块提供固定大小线程池 + 每事件循环信号量；v3 与 v4 使用各自独立的
有界线程池，线程池大小分别与 v3 worker 数量和 v4 并发上限保持一致：

- 同时运行的阻塞任务不超过 max_workers，排队数量也受信号量限制；
- 信号量挂在 concurrent.futures.Future 的完成回调上释放：
  运行中的任务即使协程已取消/超时，仍占用名额直到线程真正结束；
  尚未启动的排队任务被取消时可立即释放名额。
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import logging
import threading
import time
import weakref
from typing import Any, Callable, TypeVar

from config import V3_WORKERS, V4_MAX_CONCURRENCY

T = TypeVar("T")
log = logging.getLogger("captcha-server")


class BlockingPool:
    """固定线程数的阻塞任务池，支持多个事件循环顺序复用。"""

    def __init__(
        self,
        max_workers: int = 2,
        *,
        thread_name_prefix: str = "captcha-blocking",
    ):
        self.max_workers = max(1, int(max_workers))
        self._thread_name_prefix = thread_name_prefix
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self._semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._guard = threading.Lock()
        self._closed = False
        self._active: set[concurrent.futures.Future] = set()

    def is_closed(self) -> bool:
        with self._guard:
            return self._closed

    def active_count(self) -> int:
        with self._guard:
            return sum(1 for future in self._active if not future.done())

    def _semaphore_for(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        with self._guard:
            semaphore = self._semaphores.get(loop)
            if semaphore is None:
                semaphore = asyncio.Semaphore(self.max_workers)
                self._semaphores[loop] = semaphore
            return semaphore

    async def run(self, func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if self.is_closed():
            raise RuntimeError("blocking pool is shut down")
        loop = asyncio.get_running_loop()
        semaphore = self._semaphore_for(loop)
        await semaphore.acquire()
        ctx = contextvars.copy_context()
        try:
            with self._guard:
                if self._closed:
                    raise RuntimeError("blocking pool is shut down")
                future = self._executor.submit(ctx.run, func, *args, **kwargs)
                self._active.add(future)
        except Exception:
            semaphore.release()
            raise

        def _release(_done: concurrent.futures.Future) -> None:
            with self._guard:
                self._active.discard(_done)
            try:
                loop.call_soon_threadsafe(semaphore.release)
            except RuntimeError:
                # 事件循环已关闭，无需再归还名额
                pass

        future.add_done_callback(_release)
        return await asyncio.wrap_future(future, loop=loop)

    def wait_idle(self, timeout: float | None = None) -> bool:
        """等待已提交任务结束；超时返回 False，未运行完的任务仍会继续执行。"""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._guard:
                pending = [future for future in self._active if not future.done()]
            if not pending:
                return True
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            _, not_done = concurrent.futures.wait(pending, timeout=remaining)
            if not_done:
                return False

    def reopen(self) -> bool:
        """为已关闭的池创建新执行器；保留旧活动任务与信号量配额。"""
        with self._guard:
            if not self._closed:
                return False
            self._executor = concurrent.futures.ThreadPoolExecutor(
                max_workers=self.max_workers,
                thread_name_prefix=self._thread_name_prefix,
            )
            self._closed = False
        return True

    def shutdown(self, wait: bool = False) -> None:
        with self._guard:
            self._closed = True
            executor = self._executor
        executor.shutdown(wait=wait, cancel_futures=True)


_default_pool = BlockingPool(V3_WORKERS, thread_name_prefix="captcha-v3-blocking")
_v4_pool = BlockingPool(V4_MAX_CONCURRENCY, thread_name_prefix="captcha-v4-blocking")
_pools_lock = threading.Lock()


async def run_blocking(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """在共享的 v3 有界阻塞任务池中执行同步函数。"""
    return await _default_pool.run(func, *args, **kwargs)


async def run_v4_blocking(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """在独立的有界 v4 阻塞任务池中执行同步函数。"""
    return await _v4_pool.run(func, *args, **kwargs)


def reset_pools() -> None:
    """重新打开已关闭的阻塞任务池；旧活动任务继续被跟踪。"""
    with _pools_lock:
        for name, pool in (("v3", _default_pool), ("v4", _v4_pool)):
            is_closed = getattr(pool, "is_closed", None)
            reopen = getattr(pool, "reopen", None)
            if not callable(is_closed) or not is_closed() or not callable(reopen):
                continue
            active_getter = getattr(pool, "active_count", None)
            try:
                active = int(active_getter()) if callable(active_getter) else 0
            except Exception:
                active = 0
            if reopen() and active:
                log.warning(
                    "重新打开 %s 阻塞任务池时仍有 %d 个旧任务运行中", name, active
                )


def shutdown_pools(wait: bool = False, timeout: float | None = None) -> None:
    """关闭 v3/v4 阻塞任务池；timeout 给定时在期限内等待运行中的任务结束。"""
    pools = (("v3", _default_pool), ("v4", _v4_pool))
    for name, pool in pools:
        try:
            pool.shutdown(wait=wait)
        except Exception:
            log.exception("关闭 %s 阻塞任务池失败", name)
    if wait or timeout is None:
        return
    deadline = time.monotonic() + max(0.0, float(timeout))
    for name, pool in pools:
        waiter = getattr(pool, "wait_idle", None)
        if not callable(waiter):
            continue
        remaining = max(0.0, deadline - time.monotonic())
        try:
            drained = bool(waiter(remaining))
        except Exception:
            log.exception("等待 %s 阻塞任务池结束失败", name)
            continue
        if not drained:
            try:
                active = int(pool.active_count())
            except Exception:
                active = -1
            log.warning("关闭 %s 阻塞任务池超时，仍有 %s 个任务运行中", name, active)