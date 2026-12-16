"""Private tile byte cache, request coalescing and timing."""

import asyncio
import json
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic, perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

import ee
import httpx
from anyio import create_task_group
from anyio.lowlevel import RunVar
from fastapi import HTTPException, Request, Response
from google.auth.exceptions import RefreshError

from backend.app.api.workbench_io import run_remote
from backend.app.core.errors import WorkflowError
from backend.app.core.tile_timing import tile_stage, tile_timings
from backend.app.services.earth_engine import current_project, scoped_tile_headers

_PNG = b"\x89PNG\r\n\x1a\n"
_TTL = 120
_MAX_BYTES = 16 * 1024 * 1024
_gee_tiles = httpx.Client(timeout=httpx.Timeout(22, connect=5), limits=httpx.Limits(max_connections=8),
                         follow_redirects=False)


@dataclass
class TileFlight:
    task: asyncio.Task | None = None
    waiters: int = 0
    abandoned: bool = False
    timings: dict[str, float] = field(default_factory=dict)
    start_lock: Lock = field(default_factory=Lock)


class TileCache:
    def __init__(self):
        self.entries = OrderedDict()
        self.flights = {}
        self.size = 0

    def get(self, key):
        entry = self.entries.get(key)
        if entry is None:
            return None
        expiry, data = entry
        if expiry <= monotonic():
            self.size -= len(self.entries.pop(key)[1])
            return None
        self.entries.move_to_end(key)
        return data

    def put(self, key, data):
        if len(data) > _MAX_BYTES:
            return
        previous = self.entries.pop(key, None)
        if previous:
            self.size -= len(previous[1])
        self.entries[key] = (monotonic() + _TTL, data)
        self.size += len(data)
        while self.size > _MAX_BYTES or len(self.entries) > 512:
            self.size -= len(self.entries.popitem(last=False)[1][1])


_cache = RunVar("workbench_tile_cache", default=None)


def _failure(exc):
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, WorkflowError):
        return HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)})
    if isinstance(exc, RefreshError):
        return HTTPException(401, detail={"code": "gee_auth_required", "message": "Earth Engine 授权已失效。"})
    if isinstance(exc, ee.EEException):
        upstream = getattr(exc.__cause__ or exc.__context__, "resp", None)
        status = getattr(upstream, "status", None)
        if status in {401, 403, 404, 429, 500, 502, 503, 504}:
            code = {401: "gee_auth_required", 403: "gee_access_denied", 404: "gee_tile_not_found"}.get(status, "gee_tile_upstream")
            return HTTPException(status if status < 500 else 503, detail={"code": code, "message": "Earth Engine 瓦片请求未完成。"})
        return HTTPException(422, detail={"code": "gee_tile_failed", "message": "Earth Engine 无法生成这张瓦片。"})
    if isinstance(exc, OSError):
        return HTTPException(503, detail={"code": "gee_tile_connection", "message": "Earth Engine 瓦片连接暂不可用。"})
    return HTTPException(500, detail={"code": "tile_internal", "message": "瓦片服务暂不可用。"})


async def tile_response(request: Request, store, display, operation, *args, kind: str, zoom: int):
    # Hosted requests reach here only after the middleware authenticates the workspace.
    key = (store.path, current_project(), request.url.path, display)
    cache = _cache.get()
    if cache is None:
        cache = TileCache()
        _cache.set(cache)
    started = perf_counter()
    data = cache.get(key)
    timings = {}
    state = "hit"
    failure = None
    if data is None:
        flight = cache.flights.get(key)
        state = "shared" if flight is not None else "miss"
        if flight is None:
            flight = TileFlight()
            cache.flights[key] = flight

            def fetch():
                with flight.start_lock:
                    if flight.abandoned:
                        return None
                    flight.timings["queue"] = (perf_counter() - started) * 1000
                token = tile_timings.set(flight.timings)
                try:
                    return operation(*args)
                finally:
                    tile_timings.reset(token)

            async def fill():
                try:
                    result = await run_remote(fetch, tile=True)
                    if result is not None and result.startswith(_PNG):
                        cache.put(key, result)
                        return result, None
                    if result is not None:
                        raise HTTPException(502, detail={"code": "invalid_tile", "message": "瓦片响应不是 PNG。"})
                    return None, None
                except Exception as exc:
                    return None, exc
                finally:
                    if cache.flights.get(key) is flight:
                        del cache.flights[key]

            flight.task = asyncio.create_task(fill())
        flight.waiters += 1
        try:
            async with create_task_group() as tasks:
                async def watch_disconnect():
                    while (await request.receive())["type"] != "http.disconnect":
                        pass
                    tasks.cancel_scope.cancel()

                tasks.start_soon(watch_disconnect)
                try:
                    data, failure = await asyncio.shield(flight.task)
                finally:
                    tasks.cancel_scope.cancel()
        finally:
            flight.waiters -= 1
            if not flight.waiters:
                with flight.start_lock:
                    if "queue" not in flight.timings:
                        flight.abandoned = True
                        if cache.flights.get(key) is flight:
                            del cache.flights[key]
        timings = dict(flight.timings) if state == "miss" else {"shared_wait": (perf_counter() - started) * 1000}
    total = (perf_counter() - started) * 1000
    timings["tile_total"] = total
    request_id = uuid4().hex
    error = _failure(failure) if failure else None
    status = error.status_code if error else (200 if data else 499)
    if status != 200 or total >= 10_000 or request_id.startswith("0"):
        print(json.dumps({"event": "analysis_tile", "tile_request_id": request_id, "kind": kind, "zoom": zoom,
                          "cache": state, "status": status, "timings_ms": {k: round(v, 1) for k, v in timings.items()},
                          **({"error_type": type(failure).__name__} if failure else {})}), flush=True)
    headers = {
        "Cache-Control": "private, no-store", "X-Tile-Request-Id": request_id, "X-Tile-Cache": state,
        "Server-Timing": ", ".join(f"{name};dur={ms:.1f}" for name, ms in timings.items()),
    }
    if error:
        error.headers = {**(error.headers or {}), **headers}
        raise error from (failure if error is not failure else None)
    return Response(data, status_code=status, media_type="image/png", headers=headers)


def fetch_png(fetcher, x, y, z):
    headers = scoped_tile_headers()
    if headers is None:
        with tile_stage("gee_tile"):
            return fetcher.fetch_tile(x, y, z)

    url = fetcher.format_tile_url(x, y, z)
    endpoint = urlsplit(url)
    if endpoint.scheme != "https" or endpoint.netloc != "earthengine.googleapis.com":
        raise WorkflowError("gee_tile_endpoint", "Earth Engine 返回了无效的瓦片地址。", 502)
    with tile_stage("gee_tile"):
        try:
            response = _gee_tiles.get(url, headers=headers)
        except httpx.RequestError as exc:
            raise WorkflowError("gee_tile_connection", "Earth Engine 瓦片连接暂不可用。", 503) from exc
    if response.status_code == 200:
        return response.content
    status = response.status_code
    code = {401: "gee_auth_required", 403: "gee_access_denied", 404: "gee_tile_not_found"}.get(status, "gee_tile_upstream")
    if status >= 500:
        status = 503
    elif status not in {401, 403, 404, 429}:
        status = 422
    raise WorkflowError(code, "Earth Engine 瓦片请求未完成。", status)
