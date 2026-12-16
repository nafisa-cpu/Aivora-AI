"""Persistent background asyncio event loop bridge for Streamlit."""

from __future__ import annotations

import asyncio
from concurrent.futures import Future
import threading
from typing import Coroutine, Optional, TypeVar

T = TypeVar("T")


class AsyncLoopBridge:
    """
    Runs all async backend coroutines on a single dedicated daemon asyncio event loop.

    Why: Streamlit scripts execute synchronously inside Tornado worker threads where
    `asyncio.run()` either raises `RuntimeError` or tears down the loop underneath cached
    `httpx.AsyncClient` singletons. A single long-lived loop avoids closed-loop errors.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and not self._loop.is_closed() and self._thread and self._thread.is_alive():
                return self._loop

            ready = threading.Event()
            loop_holder: list[asyncio.AbstractEventLoop] = []

            def _runner() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                loop_holder.append(loop)
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    pending = asyncio.all_tasks(loop)
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                    loop.run_until_complete(loop.shutdown_asyncgens())
                    loop.close()

            thread = threading.Thread(target=_runner, name="aivora-st-async-loop", daemon=True)
            thread.start()
            ready.wait(timeout=5.0)
            if not loop_holder:
                raise RuntimeError("Failed to initialize background asyncio loop.")
            self._loop = loop_holder[0]
            self._thread = thread
            return self._loop

    def run(self, coro: Coroutine[object, object, T], timeout: Optional[float] = 180.0) -> T:
        """Execute a coroutine on the persistent background loop and return its result."""
        loop = self._ensure_loop()
        future: Future[T] = asyncio.run_coroutine_threadsafe(coro, loop)
        try:
            return future.result(timeout=timeout)
        except Exception:
            if not future.done():
                future.cancel()
            raise

    def iter_async(self, async_gen, timeout_per_item: Optional[float] = 120.0):
        """Synchronously yield items from an async generator on the shared background loop."""
        loop = self._ensure_loop()
        iterator = async_gen.__aiter__()

        async def _next_item():
            return await iterator.__anext__()

        async def _close_gen():
            aclose = getattr(async_gen, "aclose", None)
            if aclose is not None:
                await aclose()

        try:
            while True:
                future = asyncio.run_coroutine_threadsafe(_next_item(), loop)
                try:
                    yield future.result(timeout=timeout_per_item)
                except StopAsyncIteration:
                    break
        finally:
            try:
                close_fut = asyncio.run_coroutine_threadsafe(_close_gen(), loop)
                close_fut.result(timeout=5.0)
            except Exception:
                pass

    def close(self) -> None:
        """Stop the background loop cleanly (primarily for test teardown)."""
        with self._lock:
            loop = self._loop
            thread = self._thread
            self._loop = None
            self._thread = None
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)


_BRIDGE_SINGLETON = AsyncLoopBridge()


def get_async_bridge() -> AsyncLoopBridge:
    return _BRIDGE_SINGLETON


def run_async(coro: Coroutine[object, object, T], timeout: Optional[float] = 180.0) -> T:
    """Convenience helper to run a coroutine via the singleton AsyncLoopBridge."""
    return _BRIDGE_SINGLETON.run(coro, timeout=timeout)


def iter_async_stream(async_gen, timeout_per_item: Optional[float] = 120.0):
    """Convenience helper to stream tokens from an AsyncGenerator cleanly in Streamlit."""
    return _BRIDGE_SINGLETON.iter_async(async_gen, timeout_per_item=timeout_per_item)
