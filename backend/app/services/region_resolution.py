"""Resolve the geometry selected by an analysis plan."""

from functools import lru_cache
from http.client import IncompleteRead
import re
from time import monotonic
from urllib.error import URLError

import ee
from pydantic import ValidationError

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import ImportPointsStep, PointsStep, Region, ReuseRasterStep
from backend.app.models.workbench import PlaceChoice
from backend.app.services.annual_evi import DISTRICT_ASSET
from backend.app.services.earth_engine import scope_key
from backend.app.services.geocoding import search_map_locations


def _district_key(name: str) -> str:
    return re.sub(r"(?:\s+district|行政[区區]|[区區])$", "", name.strip().casefold())


@lru_cache(maxsize=4)
def _district_names(asset_id: str, _window: int, _workspace: str | None) -> list[dict]:
    fields = ["NAME_EN", "NAME_TC"]
    features = ee.FeatureCollection(asset_id).select(fields, retainGeometry=False).getInfo()["features"]
    return [item["properties"] for item in features]


def _resolve_district(region: Region) -> str:
    names = _district_names(DISTRICT_ASSET, int(monotonic() // 1800), scope_key())
    key = _district_key(region.district)
    candidates = {row["NAME_EN"] for row in names
                  if row.get("NAME_EN") and any(_district_key(str(value)) == key for value in row.values())}
    if len(candidates) > 1:
        raise WorkflowError("region_required", f"「{region.district}」有多个边界，请指定 {'、'.join(sorted(candidates))} 中的一项。")
    if not candidates:
        raise WorkflowError("region_required", f"已连接的边界资产中找不到「{region.district}」。请引用对应的边界资产或绘图。")
    return next(iter(candidates))


def resolve_named(ctx, region: Region) -> Region:
    if not (region.place or region.district):
        return region
    name = region.district or region.place
    if region.district:
        step, timer = ctx.start_step(f"查找行政边界 · {name}")
        try:
            identity = _resolve_district(region)
            item = region.model_copy(update={"district": identity})
            step.parameters.update(scope_method="实际行政边界", scope_source=DISTRICT_ASSET, scope_id=identity)
        except Exception as exc:
            ctx.finish_step(step, timer, exc)
            raise
        ctx.finish_step(step, timer)
        return item

    step, timer = ctx.start_step(f"查找地图范围 · {name}")
    try:
        try:
            locations = search_map_locations(name)
        except (IncompleteRead, URLError, TimeoutError, ValueError) as exc:
            raise WorkflowError("region_required", "地点查询暂不可用。可直接提供坐标，或在地图绘制并引用选区。") from exc
        candidates = []
        for label, bounds, source in locations:
            try:
                item = Region(name=region.name, bbox=bounds)
            except ValidationError:
                continue
            candidates.append((item, PlaceChoice(label=label, bounds=bounds, source=source)))
        if not candidates:
            raise WorkflowError("region_required", f"没有找到「{name}」的合适视野。可补充上级地区或直接提供地图选区。")
        if len(candidates) > 1:
            ctx.run.place_choices = [choice for _, choice in candidates]
            raise WorkflowError("region_required", f"「{name}」匹配了多个地点，请选一个范围。")
        item, choice = candidates[0]
        step.parameters.update(scope_method="近似地图视野", scope_source=choice.source, scope_id=choice.label, bounds=choice.bounds)
    except Exception as exc:
        ctx.finish_step(step, timer, exc)
        raise
    ctx.finish_step(step, timer)
    return item


def point_regions(store, source) -> tuple[Region, ...]:
    if not source:
        return ()
    artifact = store.get_points(source.id)
    if artifact and artifact.regions:
        return tuple(artifact.regions)
    if source.resolved_regions:
        return tuple(source.resolved_regions)
    if source.selected_district:
        return (Region(name=source.selected_district, district=source.selected_district),)
    return tuple(item for item in (source.analysis_plan.regions if source.analysis_plan else ())
                 if not (item.place or item.saved))


def reuses_import(step: ImportPointsStep, artifact) -> bool:
    return bool(artifact and not step.replace and artifact.label_source == step.asset_id
                and artifact.label_field == step.label_field and step.label_year in {None, artifact.label_year})


def referenced_regions(store, plan, current_sample, raster_run) -> dict[tuple[str, str | None], tuple[Region, ...]]:
    result = {}
    for step in plan.steps:
        if isinstance(step, ReuseRasterStep) and raster_run:
            artifact = store.get_raster(raster_run.id, step.artifact)
            if artifact and artifact.regions:
                result[("raster", artifact.id)] = tuple(artifact.regions)
    saved_points = store.get_points(current_sample.id) if current_sample else None
    if any(isinstance(step, PointsStep) and step.source == "current"
           or isinstance(step, ImportPointsStep) and reuses_import(step, saved_points) for step in plan.steps):
        areas = point_regions(store, current_sample)
        if areas:
            result[("points", None)] = areas
    return result
