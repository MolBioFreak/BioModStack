"""Shared cancellation-safe async thread-join helpers."""
from __future__ import annotations

import asyncio
from typing import Any, Callable, TypeVar

T = TypeVar("T")


async def join_mutation(task: asyncio.Task[Any]) -> None:
    """Wait for a thread-backed mutation to finish before releasing guards or sessions."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    if not task.cancelled():
        task.exception()  # Consume a failed writer only on the cancellation path.


async def joined_thread(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run ``fn`` in a worker thread while guaranteeing completion before cancellation unwinds."""
    task: asyncio.Task[T] = asyncio.create_task(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await join_mutation(task)
        raise
