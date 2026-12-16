"""Keep slow upstream work out of the API's default thread pool."""

from anyio import CapacityLimiter, to_thread
from anyio.lowlevel import RunVar

_tile_slots = RunVar("workbench_tile_slots", default=None)
_remote_slots = RunVar("workbench_remote_slots", default=None)


async def run_remote(operation, *args, tile=False):
    slots = _tile_slots if tile else _remote_slots
    limiter = slots.get()
    if limiter is None:
        limiter = CapacityLimiter(4 if tile else 6)
        slots.set(limiter)
    return await to_thread.run_sync(operation, *args, limiter=limiter)
