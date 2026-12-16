"""Per-fetch timings carried into the Earth Engine worker thread."""

from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

tile_timings: ContextVar[dict[str, float] | None] = ContextVar("tile_timings", default=None)


@contextmanager
def tile_stage(name: str):
    timings = tile_timings.get()
    if timings is None:
        yield
        return
    started = perf_counter()
    init_before = timings.get("gee_init", 0)
    try:
        yield
    finally:
        elapsed = (perf_counter() - started) * 1000
        if name == "map_ref":
            elapsed -= timings.get("gee_init", 0) - init_before
        timings[name] = timings.get(name, 0) + max(0, elapsed)
