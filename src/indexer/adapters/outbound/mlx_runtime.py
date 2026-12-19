"""The one thread on which all MLX work runs.

An MLX array and a GPU stream belong to the thread that made them. The service calls the models
from many threads (each job worker has its own event loop), so the MLX adapters send all loading
and inference to this one thread. It also stops the two models from using the GPU at the same
time.
"""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx")


async def run[**P, T](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run a function on the MLX thread, and wait for it without blocking the event loop."""
    return await asyncio.wrap_future(_EXECUTOR.submit(function, *args, **kwargs))


def run_and_wait[**P, T](function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run a function on the MLX thread, and block. Do not call it from that thread."""
    return _EXECUTOR.submit(function, *args, **kwargs).result()
