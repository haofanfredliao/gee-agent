"""HTTP endpoints for the workbench asset library and map tools."""

import os
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from backend.app.api.routes_workbench import workbench_store
from backend.app.api.workbench_io import run_remote
from backend.app.api.workbench_tiles import fetch_png, tile_response
from backend.app.services.earth_engine import current_project
from backend.app.core.errors import WorkflowError
from backend.app.core.tile_timing import tile_stage
from backend.app.models.workspace_assets import AssetEdit, AssetId, GeeId, Inspection, NewAsset
from backend.app.services import layer_styles, workspace_assets as assets
from backend.app.services.workbench_store import WorkbenchStore


class AssetRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except WorkflowError as exc:
                raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc

        return handle


router = APIRouter(prefix="/api/workbench", tags=["workspace-assets"], route_class=AssetRoute)


@router.get("/workspace")
def workspace(response: Response):
    # CARTO's browser tile key is sent to CARTO as part of the tile URL.
    key = os.getenv("WORKBENCH_CARTO_BASEMAP_KEY", "").strip()
    carto_url = f"https://basemaps.cartocdn.com/light_all/{{z}}/{{x}}/{{y}}{{r}}.png?key={quote(key, safe='')}" if key else None
    response.headers["Cache-Control"] = "no-store"
    return {"name": "地理分析工作区", "project": current_project(), "carto_basemap_url": carto_url}


@router.get("/catalog")
async def catalog(q: str = Query(default="", max_length=200)):
    return await run_remote(assets.catalog, q)


@router.get("/gee-assets")
async def gee_assets(parent: GeeId | None = None, page: str | None = None, refresh: bool = False):
    return await run_remote(assets.project_assets, parent, page, refresh)


@router.get("/assets")
def list_assets(store: WorkbenchStore = Depends(workbench_store)):
    return assets.asset_list(store)


@router.post("/assets")
async def add_asset(request: NewAsset, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(assets.asset_add, store, request)


@router.patch("/assets/{asset_id}")
def edit_asset(asset_id: AssetId, request: AssetEdit, store: WorkbenchStore = Depends(workbench_store)):
    return assets.asset_edit(store, asset_id, request)


@router.get("/assets/{asset_id}")
async def describe(asset_id: AssetId, map_only: bool = False, store: WorkbenchStore = Depends(workbench_store)):
    if map_only:
        return await run_in_threadpool(assets.describe_asset, store, asset_id, True)
    return await run_remote(assets.describe_asset, store, asset_id)


@router.get("/assets/{asset_id}/reference")
def reference(asset_id: AssetId, store: WorkbenchStore = Depends(workbench_store)):
    return assets.asset_get(store, asset_id)


@router.get("/assets/{asset_id}/layer")
async def layer(asset_id: AssetId, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(_layer, asset_id, store)


def _layer(asset_id, store):
    asset = assets.asset_get(store, asset_id)
    url = layer_styles.asset_url(asset_id)
    tile_url = url + "/tiles/{z}/{x}/{y}.png"
    if asset.kind == "vector":
        vgt = asset.metadata.get("vector_geom_type")
        if not vgt:
            try:
                vgt = layer_styles.detect_vector_geom_type(store, layer_styles.Source(url, asset=asset))
            except WorkflowError:
                vgt = None
        return {
            **layer_styles.current(store, url, tile_url),
            "style_url": url + "/style",
            "layer_kind": "vector",
            "asset_type": "FeatureCollection",
            **({"vector_geom_type": vgt} if vgt else {}),
        }
    if asset.kind not in {"raster", "collection"}:
        return {"tile_url": tile_url}
    layer_styles.default_class_style(store, asset)
    bands = asset.metadata.get("bands") or []
    layer_kind = asset.metadata.get("layer_kind") or ("raster_multiband" if len(bands) >= 3 else "raster_singleband")
    return {
        **layer_styles.current(store, url, tile_url),
        "style_url": url + "/style",
        "layer_kind": layer_kind,
        "asset_type": "ImageCollection" if asset.kind == "collection" else "Image",
    }


@router.get("/assets/{asset_id}/unique-values")
async def asset_unique_values(asset_id: AssetId, band: str | None = None,
    sampling_bounds: list[float] | None = Query(None, min_length=4, max_length=4),
    store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(lambda: layer_styles.discover_unique_values(
        store, layer_styles.source_for(store, layer_styles.asset_url(asset_id)), band, sampling_bounds))


@router.get("/assets/{asset_id}/style")
async def asset_style_profile(asset_id: AssetId, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(lambda: layer_styles.profile(store, layer_styles.source_for(store, layer_styles.asset_url(asset_id))))


@router.post("/assets/{asset_id}/style")
async def asset_style_apply(asset_id: AssetId, style: layer_styles.StyleRequest, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(lambda: layer_styles.apply(store, layer_styles.source_for(store, layer_styles.asset_url(asset_id)), style))


@router.get("/assets/{asset_id}/tiles/{z}/{x}/{y}.png")
async def tile(request: Request, asset_id: AssetId, z: int, x: int, y: int,
               display: str | None = Query(default=None, pattern="^[a-f0-9]{32}$"),
               store: WorkbenchStore = Depends(workbench_store)):
    if not (0 <= z <= 18 and 0 <= x < 2**z and 0 <= y < 2**z):
        raise HTTPException(404, "Tile outside supported view")
    return await tile_response(request, store, display, _tile, asset_id, z, x, y, display, store, kind="asset", zoom=z)


def _tile(asset_id, z, x, y, display, store):
    assets.asset_get(store, asset_id)
    with tile_stage("map_ref"):
        fetcher = (layer_styles.tile_fetcher(store, layer_styles.asset_url(asset_id), display)
                   if display else assets.tiles(store, asset_id))
    return fetch_png(fetcher, x, y, z)


@router.post("/assets/{asset_id}/inspect")
async def inspect(asset_id: AssetId, point: Inspection, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(assets.inspect_asset, store, asset_id, point.lon, point.lat)
