"""Task submission, polling and result retrieval for the shared workbench UI."""

import csv
import io

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status

from backend.app.agents.workbench import execute_run, new_run
from backend.app.api.workbench_io import run_remote
from backend.app.api.workbench_tiles import fetch_png, tile_response
from backend.app.core.errors import WorkflowError
from backend.app.core.tile_timing import tile_stage
from backend.app.models.workbench import ConversationPage, RasterOutputRef, RunSummary, WorkbenchRequest, WorkbenchRun
from backend.app.services import lab2, layer_styles
from backend.app.services.analysis_engine import tile_fetcher
from backend.app.services.workbench_store import WorkbenchStore, summarize

router = APIRouter(prefix="/api/workbench", tags=["workbench"])


def workbench_store(request: Request) -> WorkbenchStore:
    return WorkbenchStore(getattr(request.state, "workspace_data", None))


@router.post("/runs", response_model=RunSummary, status_code=status.HTTP_202_ACCEPTED)
def submit(request: WorkbenchRequest, background: BackgroundTasks, store: WorkbenchStore = Depends(workbench_store)):
    if request.parent_run_id and store.conversation_deleted(request.parent_run_id):
        raise _conversation_deleted()
    run = new_run(request, store)
    background.add_task(execute_run, run, store)
    return RunSummary.model_validate(run.model_dump())


@router.get("/runs", response_model=list[RunSummary])
def recent(store: WorkbenchStore = Depends(workbench_store)):
    return store.recent()


@router.get("/conversations", response_model=ConversationPage)
def conversations(store: WorkbenchStore = Depends(workbench_store),
                  before: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
                  limit: int = Query(20, ge=1, le=50)):
    return store.conversations(before, limit)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, store: WorkbenchStore = Depends(workbench_store)):
    if not store.delete_conversation(conversation_id):
        raise HTTPException(404, detail={"message": "找不到这个对话。"})
    return {"id": conversation_id}


def _conversation_deleted() -> HTTPException:
    return HTTPException(410, detail={"code": "conversation_deleted", "message": "这条对话已删除。"})


@router.get("/regions/hong-kong")
def hong_kong_regions():
    return lab2.districts_geojson()


@router.get("/runs/{run_id}", response_model=WorkbenchRun)
def details(run_id: str, store: WorkbenchStore = Depends(workbench_store)):
    run = store.get(run_id)
    if run is None:
        raise HTTPException(404, detail={"message": "找不到这个任务。"})
    return _run_details(run, store)


@router.get("/runs/{run_id}/ancestors", response_model=list[WorkbenchRun])
def ancestors(run_id: str, store: WorkbenchStore = Depends(workbench_store), limit: int = Query(8, ge=1, le=30)):
    if store.conversation_deleted(run_id):
        raise _conversation_deleted()
    run = store.get(run_id)
    if run is None:
        raise HTTPException(404, detail={"message": "找不到这个任务。"})
    return [_run_details(parent, store) for parent in store.ancestors(run, limit)]


def _run_details(run: WorkbenchRun, store: WorkbenchStore) -> WorkbenchRun:
    for layer in run.layers:
        if layer.url.startswith("/api/lab2/products/") and layer.url.endswith("/layer"):
            layer.url = layer.url.replace("/api/lab2/products/", "/api/workbench/evi/", 1)
        if (ref := RasterOutputRef.from_url(layer.url)) and ref.run_id == run.id:
            raster = store.get_raster(ref.run_id, ref.artifact_id)
            if raster and raster.visualization:
                layer.metadata.update(dataset=raster.dataset, bands=raster.visualization.get("bands", raster.bands),
                                      visualization=raster.visualization, categorical=bool(raster.classes))
    run.outputs = summarize(run.model_dump()).outputs
    return run


@router.get("/runs/{run_id}/points")
def points(run_id: str, store: WorkbenchStore = Depends(workbench_store)):
    artifact = store.get_points(run_id)
    if artifact is None:
        raise HTTPException(404, detail={"message": "这个任务没有已保存的样本点。"})
    return artifact.data


@router.get("/runs/{run_id}/rasters/{artifact_id}")
async def raster_layer(run_id: str, artifact_id: str, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(_raster_layer, run_id, artifact_id, store)


def _raster_layer(run_id, artifact_id, store):
    source_id = f"/api/workbench/runs/{run_id}/rasters/{artifact_id}"
    display = layer_styles.current(store, source_id, source_id + "/tiles/{z}/{x}/{y}.png")
    try:
        if "display" not in display:
            tile_fetcher(store, run_id, artifact_id)
    except WorkflowError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc
    return {**display, "style_url": source_id + "/style"}


@router.get("/runs/{run_id}/rasters/{artifact_id}/style")
async def raster_style_profile(run_id: str, artifact_id: str, store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(raster_style, run_id, artifact_id, None, store)


@router.post("/runs/{run_id}/rasters/{artifact_id}/style")
async def raster_style_apply(run_id: str, artifact_id: str, style: layer_styles.StyleRequest,
                             store: WorkbenchStore = Depends(workbench_store)):
    return await run_remote(raster_style, run_id, artifact_id, style, store)


def raster_style(run_id, artifact_id, style, store):
    source = layer_styles.source_for(store, f"/api/workbench/runs/{run_id}/rasters/{artifact_id}")
    return layer_styles.apply(store, source, style) if style else layer_styles.profile(store, source)


@router.get("/runs/{run_id}/rasters/{artifact_id}/tiles/{z}/{x}/{y}.png")
async def raster_tile(request: Request, run_id: str, artifact_id: str, z: int, x: int, y: int,
                      display: str | None = Query(default=None, pattern="^[a-f0-9]{32}$"),
                      store: WorkbenchStore = Depends(workbench_store)):
    if not (0 <= z <= 18 and 0 <= x < 2**z and 0 <= y < 2**z):
        raise HTTPException(404, "Tile outside supported view")
    return await tile_response(request, store, display, _raster_tile, run_id, artifact_id, z, x, y, display, store,
                               kind="analysis", zoom=z)


def _raster_tile(run_id, artifact_id, z, x, y, display, store):
    try:
        with tile_stage("map_ref"):
            fetcher = (layer_styles.tile_fetcher(store, f"/api/workbench/runs/{run_id}/rasters/{artifact_id}", display)
                       if display else tile_fetcher(store, run_id, artifact_id))
        return fetch_png(fetcher, x, y, z)
    except WorkflowError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc


def _evi_fetcher(store: WorkbenchStore, product_id: str):
    try:
        return lab2.tile_fetcher(lab2.get_product(lab2.Lab2Store(store.path), product_id))
    except WorkflowError as exc:
        raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc


@router.get("/evi/{product_id}/layer")
async def evi_layer(product_id: str, store: WorkbenchStore = Depends(workbench_store)):
    await run_remote(_evi_fetcher, store, product_id)
    return {"tile_url": f"/api/workbench/evi/{product_id}/tiles/{{z}}/{{x}}/{{y}}.png"}


@router.get("/evi/{product_id}/tiles/{z}/{x}/{y}.png")
async def evi_tile(request: Request, product_id: str, z: int, x: int, y: int,
                   store: WorkbenchStore = Depends(workbench_store)):
    if not (0 <= z <= 18 and 0 <= x < 2**z and 0 <= y < 2**z):
        raise HTTPException(404, "Tile outside supported view")
    def fetch():
        with tile_stage("map_ref"):
            fetcher = _evi_fetcher(store, product_id)
        return fetch_png(fetcher, x, y, z)
    return await tile_response(request, store, None, fetch, kind="evi", zoom=z)


@router.get("/runs/{run_id}/tables/{table_id}.csv")
def result_csv(run_id: str, table_id: str, store: WorkbenchStore = Depends(workbench_store)):
    run = details(run_id, store)
    table = next((table for table in run.tables if table.id == table_id), None)
    if table is None:
        raise HTTPException(404, detail={"message": "找不到这张结果表。"})
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(table.headers)
    writer.writerows(table.rows)
    return Response(output.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="gee-{run.id}-{table.id}.csv"'})
