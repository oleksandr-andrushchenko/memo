"""Reuse Lambda workers without allowing their work to escape an invocation."""

import asyncio
from concurrent.futures import Executor, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial


class _InvocationExecutor(Executor):
    def __init__(self, pool: ThreadPoolExecutor):
        self.pool = pool
        self.futures = []

    def submit(self, func, *args, **kwargs):
        future = self.pool.submit(func, *args, **kwargs)
        self.futures.append(future)
        return future


_invocation_executor = ContextVar("invocation_executor", default=None)


@contextmanager
def invocation_workers(pool: ThreadPoolExecutor):
    executor = _InvocationExecutor(pool)
    token = _invocation_executor.set(executor)
    try:
        yield
    finally:
        _invocation_executor.reset(token)
        # Cancellation of an asyncio future cannot stop a running thread. Drain
        # this invocation's work even after an application error or cancellation.
        wait(executor.futures)


def to_thread(func, *args, **kwargs):
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(_invocation_executor.get(), partial(func, *args, **kwargs))
