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
import threading
import weakref
from typing import Any, Callable, TypeVar

from config import V3_WORKERS, V4_MAX_CONCURRENCY

T = TypeVar("T")


class BlockingPool:
    """固定线程数的阻塞任务池，支持多个事件循环顺序复用。"""

    def __init__(
        self,
        max_workers: int = 2,
        *,
        thread_name_prefix: str = "captcha-blocking",
    ):
        self.max_workers = max(1, int(max_workers))
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix=thread_name_prefix,
        )
        self._semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._guard = threading.Lock()
        self._closed = False

    def _semaphore_for(self, loop: asyncio.AbstractEventLoop) -> asyncio.Semaphore:
        with self._guard:
            semaphore = self._semaphores.get(loop)
            if semaphore is None:
                semaphore = asyncio.Semaphore(self.max_workers)
                self._semaphores[loop] = semaphore
            return semaphore

    async def run(self, func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        if self._closed:
            raise RuntimeError("blocking pool is shut down")
        loop = asyncio.get_running_loop()
        semaphore = self._semaphore_for(loop)
        await semaphore.acquire()
        ctx = contextvars.copy_context()
        try:
            future = self._executor.submit(ctx.run, func, *args, **kwargs)
        except Exception:
            semaphore.release()
            raise

        def _release(_done: concurrent.futures.Future) -> None:
            try:
                loop.call_soon_threadsafe(semaphore.release)
            except RuntimeError:
                # 事件循环已关闭，无需再归还名额
                pass

        future.add_done_callback(_release)
        return await asyncio.wrap_future(future, loop=loop)

    def shutdown(self, wait: bool = False) -> None:
        self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=True)


_default_pool = BlockingPool(V3_WORKERS, thread_name_prefix="captcha-v3-blocking")
_v4_pool = BlockingPool(V4_MAX_CONCURRENCY, thread_name_prefix="captcha-v4-blocking")


async def run_blocking(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """在共享的 v3 有界阻塞任务池中执行同步函数。"""
    return await _default_pool.run(func, *args, **kwargs)


async def run_v4_blocking(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """在独立的有界 v4 阻塞任务池中执行同步函数。"""
    return await _v4_pool.run(func, *args, **kwargs)


def shutdown_pools(wait: bool = False) -> None:
    """关闭 v3/v4 阻塞任务池；应用退出时调用。"""
    _default_pool.shutdown(wait=wait)
    _v4_pool.shutdown(wait=wait)