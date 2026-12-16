"""Find an observed spatiotemporal event and resolve a covering comparison scene."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from math import ceil, cos, radians

import ee

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import Region, ShowRasterStep
from backend.app.models.event_search import BandMask, ComparisonStyle, EventMethod, EventMethodChoice, EventSearchRequest
from backend.app.models.workbench import TaskLayer
from backend.app.services import analysis_engine as engine
from backend.app.services.earth_engine import submit_with_earth_context
from backend.app.services.region_resolution import resolve_named
from backend.app.services.public_catalog import CollectionProfile

_RECENT_OBSERVATIONS = 60
_CANDIDATE_LIMIT = 16
_SCENE_LIMIT = 6
_VISIBLE_FRACTION = .6


@dataclass(frozen=True)
class Candidate:
    score: float
    lon: float
    lat: float
    observed: tuple[date, ...]
    end: date
    values: tuple[float, ...] = ()


@dataclass(frozen=True)
class Scene:
    dataset: str
    index: str
    acquired: str
    valid_fraction: float
    gap_days: float


class EventMethodError(WorkflowError):
    def __init__(self, message, **feedback):
        super().__init__("event_invalid_method", message)
        self.feedback = feedback


def _resolve_masks(choices, profile: CollectionProfile, path: str):
    fields = profile.quality_fields()
    masks = []
    for index, choice in enumerate(choices):
        field = fields.get(choice.field)
        location = f"{path}.{index}"
        if field is None:
            raise EventMethodError(f"{profile.id} 的质量字段无法核实。", dataset=profile.id,
                                   path=f"{location}.field", received=choice.field, allowed=list(fields))
        if not set(choice.values) <= field.values.keys():
            raise EventMethodError(f"{field.band} 的质量值无法核实。", dataset=profile.id,
                                   path=f"{location}.values", received=choice.values, field=field.id,
                                   allowed=field.values)
        masks.append(BandMask(band=field.band, encoding="classes" if field.offset is None else "bits",
                              offset=field.offset or 0, width=field.width, values=list(dict.fromkeys(choice.values)),
                              mode=choice.mode))
    return masks


def resolve_method(method: EventMethodChoice, source: CollectionProfile, targets: list[CollectionProfile]) -> EventMethod:
    offered = {target.id: target for target in targets}
    comparisons = {item.dataset: item for item in method.comparison}
    if set(comparisons) != set(offered) or len(comparisons) != len(method.comparison):
        raise EventMethodError("对照渲染必须覆盖请求中的影像集。", path="comparison", received=list(comparisons),
                               required=list(offered))
    signals = [band.name for band in source.bands.values() if not band.is_quality]
    if method.band not in signals:
        raise EventMethodError("请使用目录中有数值意义的信号波段。", dataset=source.id, path="band",
                               received=method.band, allowed=signals)
    masks = _resolve_masks(method.masks, source, "masks")
    styles = []
    for index, item in enumerate(method.comparison):
        profile = offered[item.dataset]
        allowed = [band.name for band in profile.bands.values() if not band.is_quality]
        if not set(item.bands) <= set(allowed):
            raise EventMethodError("对照影像的显示波段无法核实。", dataset=item.dataset, path=f"comparison.{index}.bands",
                                   received=item.bands, allowed=allowed)
        styles.append(ComparisonStyle(dataset=item.dataset, bands=item.bands,
                                      masks=_resolve_masks(item.masks, profile, f"comparison.{index}.masks")))
    return EventMethod(band=method.band, masks=masks, threshold=method.threshold, comparison=styles)


def _masked(image, masks: list[BandMask]):
    for mask in masks:
        field = image.select(mask.band).int()
        if mask.encoding == "bits":
            field = field.rightShift(mask.offset).bitwiseAnd((1 << mask.width) - 1)
        match = field.remap(mask.values, [1] * len(mask.values), 0)
        image = image.updateMask(match if mask.mode == "keep" else match.Not())
    return image


def _scaled(image, profile: CollectionProfile, names):
    bands = [image.select(name).multiply(profile.bands[name].scale).add(profile.bands[name].offset) for name in names]
    return ee.Image.cat(*bands).rename(list(names)).toFloat()


def _observations(collection, start: date, end: date):
    # Use server-side date filtering and distinct acquisition days before transferring the small timeline.
    dates = collection.filterDate(start.isoformat(), end.isoformat()).map(
        lambda image: image.set("_observation_day", image.date().format("yyyy-MM-dd"))
    ).aggregate_array("_observation_day").distinct().sort().getInfo()
    return [date.fromisoformat(item) for item in dates]


def _windows(days: list[date], count: int, cadence: int):
    for index in range(len(days) - count, -1, -1):
        window = tuple(days[index:index + count])
        if all(1 <= (right - left).days <= max(cadence, int(cadence * 1.25))
               for left, right in zip(window, window[1:])):
            yield window


def _slot(collection, day, method, profile, projection, direction):
    images = collection.filterDate(day.isoformat(), (day + timedelta(days=1)).isoformat())
    signal = images.map(lambda image: _scaled(_masked(image, method.masks), profile, [method.band]))
    image = signal.mosaic().setDefaultProjection(projection)
    if method.threshold is not None:
        test = image.gte(method.threshold) if direction == "high" else image.lte(method.threshold)
        image = image.updateMask(test)
    return image.rename("signal")


def _rank(slots, days, direction, projection):
    values = ee.ImageCollection.fromImages([slots[day] for day in days])
    worst = values.min() if direction == "high" else values.max().multiply(-1)
    return worst.updateMask(values.count().eq(len(days))).rename("rank").setDefaultProjection(projection)


def _intersector(bounds):
    west, south, east, north = bounds
    return ee.Geometry.Rectangle([west, south, east, north], "EPSG:4326", False)


def _tiles(bounds, roi):
    west, south, east, north = bounds
    # Regular cells prevent one strong neighborhood from taking every candidate slot.
    columns = 6 if east - west > 60 else 3
    rows = 3
    return ee.FeatureCollection([
        ee.Feature(_intersector((
            west + (east - west) * x / columns, south + (north - south) * y / rows,
            west + (east - west) * (x + 1) / columns, south + (north - south) * (y + 1) / rows,
        )).intersection(roi, 100))
        for x in range(columns) for y in range(rows)
    ])


def _shortlist(windows, slots, direction, projection, roi, bounds, scan_scale, cadence, search_end):
    ranks = []
    for index, days in enumerate(windows):
        rank = _rank(slots, days, direction, projection)
        ranks.append(rank.addBands(ee.Image.constant(index).toInt16().rename("window").updateMask(rank.mask())))
    strongest = ee.ImageCollection.fromImages(ranks).qualityMosaic("rank")
    coordinates = ee.Image.pixelLonLat().updateMask(strongest.select("rank").mask())
    image = strongest.select("rank").addBands(coordinates).addBands(strongest.select("window"))
    reducer = ee.Reducer.max(4).setOutputs(["score", "lon", "lat", "window"])
    rows = image.reduceRegions(collection=_tiles(bounds, roi), reducer=reducer, scale=scan_scale,
                               crs="EPSG:4326", tileScale=4, maxPixelsPerRegion=6_000_000)
    results = rows.filter(ee.Filter.notNull(["score", "lon", "lat", "window"])).getInfo()["features"]
    candidates = []
    for item in results:
        row = item["properties"]
        days = windows[int(row["window"])]
        score = row["score"] if direction == "high" else -row["score"]
        candidates.append(Candidate(score, row["lon"], row["lat"], days, min(search_end, days[-1] + timedelta(days=cadence))))
    return sorted(candidates, key=lambda item: item.score, reverse=direction == "high")[:_CANDIDATE_LIMIT]


def _native_values(candidate, slots, projection):
    point = ee.Geometry.Point([candidate.lon, candidate.lat])
    values = ee.List([
        slots[day].reduceRegion(ee.Reducer.first(), point, crs=projection,
                                scale=projection.nominalScale(), maxPixels=64).get("signal")
        for day in candidate.observed
    ]).getInfo()
    return tuple(float(value) for value in values) if all(value is not None for value in values) else ()


def _refine(candidate, slots, direction, projection, scan_scale, roi):
    footprint = _intersector(_candidate_bounds(candidate, scan_scale / 3)).intersection(roi, 100)
    rank = _rank(slots, candidate.observed, direction, projection)
    coordinates = ee.Image.pixelLonLat().updateMask(rank.mask())
    nearest = rank.addBands(coordinates).reduceRegion(
        ee.Reducer.max(3).setOutputs(["score", "lon", "lat"]), footprint,
        crs=projection, scale=projection.nominalScale(), maxPixels=200_000, tileScale=4,
    ).getInfo()
    if any(nearest.get(key) is None for key in ("score", "lon", "lat")):
        return None
    return Candidate(candidate.score, nearest["lon"], nearest["lat"], candidate.observed, candidate.end)


def _candidate_bounds(candidate, nominal_scale):
    # Include surrounding scene context while keeping the event as the scene-search anchor.
    radius = max(3500, nominal_scale * 3)
    latitude = radius / 111_320
    longitude = latitude / max(.25, cos(radians(candidate.lat)))
    return (max(-180, candidate.lon - longitude), max(-85, candidate.lat - latitude),
            min(180, candidate.lon + longitude), min(85, candidate.lat + latitude))


def _comparison_scenes(candidate, bound, profiles, styles, tolerance):
    roi = _intersector(bound)
    point = ee.Geometry.Point([candidate.lon, candidate.lat])
    first = candidate.observed[0] - timedelta(days=tolerance)
    last = candidate.end + timedelta(days=tolerance)
    center = ee.Date(candidate.observed[len(candidate.observed) // 2].isoformat())
    options = []
    for profile, style in zip(profiles, styles):
        collection = ee.ImageCollection(profile.id).filterBounds(point).filterDate(first.isoformat(), last.isoformat())
        images = collection.map(lambda image: image.set("_gap", image.date().difference(center, "day").abs()))
        images = images.sort("_gap").limit(_SCENE_LIMIT)

        def summarize(item):
            image = ee.Image(item)
            valid = _masked(image, style.masks).select(style.bands).mask().reduce(ee.Reducer.min()).unmask(0, False)
            fraction = valid.rename("valid").reduceRegion(
                ee.Reducer.mean(), roi, scale=120, bestEffort=True, maxPixels=30_000,
            ).get("valid")
            return ee.Feature(None, {"dataset": profile.id, "index": image.get("system:index"),
                                     "acquired": image.date().format("yyyy-MM-dd'T'HH:mm:ss"),
                                     "valid_fraction": fraction, "gap_days": image.get("_gap")})

        options.append(ee.FeatureCollection(images.toList(_SCENE_LIMIT).map(summarize)))
    matches = ee.FeatureCollection(options).flatten().filter(ee.Filter.gte("valid_fraction", _VISIBLE_FRACTION))
    matches = matches.sort("gap_days").limit(4).getInfo()["features"]
    scenes = [Scene(**item["properties"]) for item in matches]
    return min(scenes, key=lambda item: (item.gap_days, -item.valid_fraction), default=None)


def _scope(ctx, request: EventSearchRequest, source: CollectionProfile):
    if request.scope == "region":
        region = resolve_named(ctx, request.region)
        ctx.run.resolved_regions = [region]
        roi = engine._geometry(region, ctx.store)
        return roi, tuple(engine.assets._bounds(roi)), region.name
    if request.scope == "viewport":
        if not ctx.run.viewport:
            raise WorkflowError("region_required", "当前地图没有可用的视野范围。")
        try:
            selected = Region(name="当前地图范围", bbox=ctx.run.viewport)
        except ValueError as exc:
            raise WorkflowError("region_required", "当前视野过大，请放大地图后搜索。") from exc
        return _intersector(selected.bbox), selected.bbox, selected.name
    west, south, east, north = source.bounds
    bounds = (max(west, -179.9), max(south, -60), min(east, 179.9), min(north, 72))
    return _intersector(bounds), bounds, "公共覆盖范围内的分格搜索"


def _publish(ctx, request, source, method, targets, styles, candidate, scene, bounds, slots, projection, search):
    match_profile, style = next((profile, style) for profile, style in zip(targets, styles) if profile.id == scene.dataset)
    reference = f"{scene.dataset}/{scene.index}"
    image = ee.Image(reference)
    visual = _scaled(_masked(image, style.masks), match_profile, style.bands)
    region = Region(name="观测位置周边", bbox=bounds)
    actual_gap_days = (date.fromisoformat(scene.acquired[:10]) - candidate.observed[0]).days
    observed = [day.isoformat() for day in candidate.observed]
    evidence = {"source": source.id, "metric": method.band, "unit": source.bands[method.band].unit,
                "coordinates": [candidate.lon, candidate.lat], "observed": observed, "values": list(candidate.values),
                "scene": reference, "acquired": scene.acquired + "Z", "days_from_event_start": actual_gap_days,
                "valid_fraction": scene.valid_fraction, "scope": search}
    processing = ("按候选事件的位置与时段匹配实际单景", f"有效像元覆盖 {scene.valid_fraction:.0%}",
                  f"采集时间 {scene.acquired}Z")
    collection_raster = engine.Raster(scene.dataset, tuple(style.bands), (region,),
                                      ((scene.acquired + "Z", visual),), image.select(style.bands[0]).projection(),
                                      processing=processing)
    persistent = _rank(slots, candidate.observed, request.direction, projection)
    if request.direction == "low":
        persistent = persistent.multiply(-1)
    event = engine.Raster(source.id, (method.band,), (region,),
                          ((f"{observed[0]} / {candidate.end.isoformat()}", persistent.rename(method.band)),),
                          projection, processing=(f"同一像元连续 {len(observed)} 次有效观测", "显示窗口内最弱的有效信号"))
    layers, records = [], []
    for identity, title, raster, visible in (
        ("comparison", f"对照影像 · {scene.acquired[:10]}", collection_raster, True),
        ("event", f"候选事件 · {method.band}", event, False),
    ):
        bands = style.bands if identity == "comparison" else []
        rendered, fitted, legend = engine._map_raster(ShowRasterStep(id=identity, op="show_raster", raster="source", bands=bands),
                                                    raster, (region,), ctx.store, common_stretch=len(bands) == 3)
        record = engine._record(identity, rendered)
        ctx.store.save_raster(ctx.run.id, record)
        engine.tile_fetcher(ctx.store, ctx.run.id, identity)
        records.append(record.summary())
        metadata = engine.map_metadata(rendered, fitted)
        metadata["event_match"] = evidence
        if identity == "comparison":
            metadata["scene_style"] = style.model_dump(mode="json")
        layers.append(TaskLayer(
            kind="raster", title=title, url=f"/api/workbench/runs/{ctx.run.id}/rasters/{identity}",
            legend=legend, bounds=fitted, focus=visible, visible=visible,
            metadata=metadata,
        ))
    ctx.run.layers.extend(layers)
    ctx.run.rasters.extend(records)
    return evidence


def execute_event_search(ctx, request, source, targets, method):
    engine._retry_transient(engine.initialize_gee)
    styles = [next(style for style in method.comparison if style.dataset == profile.id) for profile in targets]
    cadence = source.cadence_days
    if not cadence or not 1 <= cadence <= 32:
        raise WorkflowError("event_cadence_unknown", "该数据集的固定观测周期尚无法验证，无法判断连续性。")
    roi, bounds, scope = _scope(ctx, request, source)
    end = request.end or min(source.end, max(profile.end for profile in targets)) + timedelta(days=1)
    start = request.start or max(source.start, min(profile.start for profile in targets),
                                 end - timedelta(days=min(180, _RECENT_OBSERVATIONS * cadence)))
    if start >= end:
        raise WorkflowError("event_no_observations", "搜索时间与数据可用范围没有交集。")
    search = {"name": scope, "bounds": bounds, "from": str(start), "until_exclusive": str(end), "cadence_days": cadence}
    collection = ee.ImageCollection(source.id).filterBounds(roi)
    step, timer = ctx.start_step("查找连续有效观测的候选")
    try:
        days = _observations(collection, start, end)
        windows = list(_windows(days, request.observations, cadence))
        if not windows:
            raise WorkflowError("event_no_observations", "搜索范围内没有足够连续的观测日期。")
        first = ee.Image(collection.filterDate(days[-1].isoformat(), (days[-1] + timedelta(days=1)).isoformat()).first())
        projection = first.select(method.band).projection()
        nominal_scale = float(projection.nominalScale().getInfo())
        span = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
        scan_scale = max(nominal_scale, 6000 if span > 60 else span * 550)
        # Interleave recent windows so a bounded scan includes multiple parts of the search horizon.
        indices = {0, len(windows) - 1, *[round(i * (len(windows) - 1) / 8) for i in range(9)]}
        selected = [windows[index] for index in sorted(indices)]
        slots = {day: _slot(collection, day, method, source, projection, request.direction)
                 for day in sorted({day for window in selected for day in window})}
        candidates = engine._retry_transient(
            lambda: _shortlist(selected, slots, request.direction, projection, roi, bounds, scan_scale, cadence, end))
        if not candidates:
            raise WorkflowError("event_no_candidates", "有界搜索中没有找到符合条件的连续有效像元。")
        step.parameters.update(search, band=method.band, direction=request.direction, scan_scale_m=scan_scale,
                               candidates=len(candidates), windows=len(selected), minimum_observations=request.observations,
                               searched_windows=[f"{days[0]} / {days[-1]}" for days in selected])
    except Exception as exc:
        ctx.finish_step(step, timer, exc)
        raise
    ctx.finish_step(step, timer)
    step, timer = ctx.start_step("核对候选观测并匹配同期影像")

    def match(candidate):
        candidate = _refine(candidate, slots, request.direction, projection, scan_scale, roi)
        if candidate is None:
            return None, None
        values = _native_values(candidate, slots, projection)
        if not values:
            return None, None
        score = min(values) if request.direction == "high" else max(values)
        verified = Candidate(score, candidate.lon, candidate.lat, candidate.observed, candidate.end, values)
        bound = _candidate_bounds(verified, nominal_scale)
        scene = engine._retry_transient(lambda: _comparison_scenes(verified, bound, targets, styles, request.tolerance_days))
        return verified, (verified, scene, bound) if scene else None

    try:
        matches = []
        verified_candidates = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            for offset in range(0, len(candidates), 3):
                futures = [submit_with_earth_context(pool, match, item) for item in candidates[offset:offset + 3]]
                checked = [future.result() for future in futures]
                verified_candidates.extend(item for item, _ in checked if item)
                matches = [item for _, item in checked if item]
                if matches:
                    break
        step.parameters.update(verified_candidates=len(verified_candidates), comparison_candidates=len(matches),
                               tolerance_days=request.tolerance_days)
        rank = max if request.direction == "high" else min
        if not matches:
            if not verified_candidates:
                raise WorkflowError("event_no_candidates", "粗筛候选没有通过原生像元的连续观测复核。")
            candidate = rank(verified_candidates, key=lambda item: item.score)
            step.parameters.update(coordinates=[candidate.lon, candidate.lat], observations=[str(day) for day in candidate.observed],
                                   values=list(candidate.values), metric=method.band, unit=source.bands[method.band].unit)
            raise WorkflowError("event_no_matching_scene",
                                f"已核实连续观测，例如经度 {candidate.lon:.4f}、纬度 {candidate.lat:.4f} 在 "
                                f"{candidate.observed[0]} 至 {candidate.observed[-1]} 的观测。"
                                "在已核查的位置和允许的时段内，未找到覆盖足够的对照影像。")
        candidate, scene, bound = rank(matches, key=lambda item: item[0].score)
        step.parameters.update(scene=f"{scene.dataset}/{scene.index}", acquired=scene.acquired + "Z",
                               observations=[str(day) for day in candidate.observed], values=list(candidate.values),
                               valid_fraction=scene.valid_fraction, longitude=candidate.lon, latitude=candidate.lat)
    except Exception as exc:
        ctx.finish_step(step, timer, exc)
        raise
    ctx.finish_step(step, timer)
    evidence = ctx.step("发布对照影像和事件图层", lambda: _publish(
        ctx, request, source, method, targets, styles, candidate, scene, bound, slots, projection, search))
    return (f"已加载 {scene.acquired[:10]} 的对照影像。候选位置为 {candidate.lon:.4f}, {candidate.lat:.4f}，"
            f"从 {candidate.observed[0]} 开始有连续 {len(candidate.observed)} 次有效观测。"
            f"影像在该范围内的有效像元覆盖约 {evidence['valid_fraction']:.0%}。可在图层列表开启候选事件图层。")
