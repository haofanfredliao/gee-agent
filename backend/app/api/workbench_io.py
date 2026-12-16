"""Keep slow upstream work out of the API's default thread pool."""

from anyio import CapacityLimiter, create_task_group, to_thread
from anyio.lowlevel import RunVar
from starlette.requests import Request

_tile_slots = RunVar("workbench_tile_slots", default=None)
_remote_slots = RunVar("workbench_remote_slots", default=None)


async def run_remote(operation, *args, tile=False):
    slots = _tile_slots if tile else _remote_slots
    limiter = slots.get()
    if limiter is None:
        limiter = CapacityLimiter(4 if tile else 6)
        slots.set(limiter)
    return await to_thread.run_sync(operation, *args, limiter=limiter)


async def run_tile(request: Request, operation, *args):
    result = failure = None
    async with create_task_group() as tasks:
        async def watch_disconnect():
            while (await request.receive())["type"] != "http.disconnect":
                pass
            tasks.cancel_scope.cancel()

        tasks.start_soon(watch_disconnect)
        try:
            result = await run_remote(operation, *args, tile=True)
        except Exception as exc:
            failure = exc
        finally:
            tasks.cancel_scope.cancel()
    if failure is not None:
        raise failure
    return result
