"""Running one exchange's independent checks at the same time."""

from __future__ import annotations

import asyncio
from typing import Any


async def first(stage: "asyncio.Future[tuple[Any, ...]]") -> Any:
    """The result half of a ``(result, ...)`` stage."""
    return (await stage)[0]


async def gather_or_cancel(coros: list[Any]) -> list[Any]:
    """``asyncio.gather`` that cancels the sibling stages if one raises, so a
    failed stage doesn't leave the others running unobserved."""
    tasks = [asyncio.ensure_future(coro) for coro in coros]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        raise


__all__ = ["first", "gather_or_cancel"]
