"""Earth Engine operations and dependency execution for typed analysis plans."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
import logging
from math import isfinite
from time import perf_counter, sleep
from typing import TYPE_CHECKING

import ee
from google.auth.exceptions import RefreshError

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import (
    AnalysisPlan, AnalysisStep, AnnualEviStep, AssetRasterStep, AssetTableStep, AssessStep, ClassifyStep, FeaturesStep, ReadPointStep,
    CompareLabelsStep, ExtractRasterValuesStep, GroupStatsStep, ImportPointsStep, PointsStep, ReadFeatureRowsStep,
    MapPlan, RasterArtifact, RasterPartRecord, RasterStep, Region, ReuseRasterStep, SampleRasterPointsStep, ShowRasterStep, StatsStep, TrainStep,
    SelectZoneStep, StratifiedSampleStep, TransformStep, ZonalClassStatsStep, dependencies,
)
from backend.app.models.lab2 import AnnualEviProduct, AnnualEviSpec
from backend.app.models.workbench import ClassificationQuality, ClassSupport, PointsArtifact, TaskLayer, WorkbenchRun
from backend.app.services import feature_rows, lab2, region_resolution, workspace_assets as assets, zonal_sampling
from backend.app.services.analysis_quality import assess_quality
from backend.app.services.annual_evi import DISTRICT_ASSET, LAND_USE_ASSET, RECIPE, _annual_image
from backend.app.services.earth_engine import current_project, initialize_gee, submit_with_earth_context
from backend.app.services.grouped_raster import grouped_mean_counts, rows_from_groups
from backend.app.services.label_points import SampleCounts, import_labels
from backend.app.services.read_cache import ReadCache
from backend.app.services.workbench_store import WorkbenchStore

if TYPE_CHECKING:
    from backend.app.agents.workbench import RunContext

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Dataset:
    id: str
    aliases: tuple[str, ...]
    bands: tuple[str, ...]
    spectral: dict[str, str] | None = None
    kind: str = "collection"
    grid: str = "regional"


DATASETS = (
    Dataset("USGS/SRTMGL1_003", ("srtm", "srtm dem"), ("elevation",), kind="image"),
    Dataset("MODIS/061/MOD13Q1", ("mod13q1", "modis mod13q1", "modis"),
            ("NDVI", "EVI"), grid="dataset"),
    Dataset("COPERNICUS/S2_SR_HARMONIZED", ("sentinel-2", "sentinel-2 l2a", "sentinel-2 sr"),
            ("B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B8A", "B9", "B11", "B12"),
            {"blue": "B2", "green": "B3", "red": "B4", "nir": "B8", "swir1": "B11", "swir2": "B12"}),
    Dataset("LANDSAT/LC08/C02/T1_L2", ("landsat 8", "landsat 8 c2 l2", "landsat 8 l2"),
            tuple(f"SR_B{i}" for i in range(1, 8)),
            {"blue": "SR_B2", "green": "SR_B3", "red": "SR_B4", "nir": "SR_B5", "swir1": "SR_B6", "swir2": "SR_B7"}),
    Dataset("LANDSAT/LC09/C02/T1_L2", ("landsat 9", "landsat 9 c2 l2", "landsat 9 l2"),
            tuple(f"SR_B{i}" for i in range(1, 8)),
            {"blue": "SR_B2", "green": "SR_B3", "red": "SR_B4", "nir": "SR_B5", "swir1": "SR_B6", "swir2": "SR_B7"}),
    Dataset("ESA/WorldCover/v200", ("worldcover", "esa worldcover 2021"), ("Map",), kind="tile_mosaic"),
)
WORKSPACE_DATASET = Dataset(LAND_USE_ASSET, ("hong kong 2021 land use", "hk land use", "land_use"), ("land_use",), kind="image")
DATASET_LOOKUP = {key.casefold(): dataset for dataset in (*DATASETS, WORKSPACE_DATASET) for key in (dataset.id, *dataset.aliases)}
TITLES = {
    "raster": "读取影像并合成", "reuse_raster": "恢复已保存的栅格", "derive": "计算派生波段",
    "stats": "分区域统计", "points": "读取已保存的样本点", "sample_features": "为样本提取影像特征",
    "train_rf": "训练随机森林", "classify": "生成分类图层", "assess": "用留出样本评估",
    "asset_raster": "读取已引用的影像", "asset_table": "读取已保存的统计表", "read_point": "查询指定位置的图层值",
    "sample_raster_points": "按点采样栅格像元",
    "read_feature_rows": "读取引用样本和字段", "extract_raster_values": "按样本位置提取栅格值",
    "compare_labels": "比较两列类别并计算精度",
    "zonal_class_stats": "逐要素统计面积和地类数", "select_zone": "排序并选定研究区",
    "stratified_sample": "分层抽样并划分训练集与留出集",
    "show_raster": "生成地图图层",
    "annual_evi": "生成或复用年度 EVI", "group_stats": "按分类栅格计算分组统计", "import_points": "导入地类标签点",
}
PALETTE = (
    "#28774a", "#ef9d3c", "#517ca8", "#b94f7a", "#aeab38", "#6952a0", "#519a92", "#963929",
    "#f2c583", "#286270", "#8f5c3f", "#d0729b", "#749340", "#534632", "#5c6dcc", "#d66744",
    "#2e9b5d", "#a39869", "#6e95bc", "#9b3e4d", "#b9c56b", "#744a82", "#2e8698", "#ce8649",
    "#8d6771", "#433d78", "#7b9c9b", "#724525", "#eac969", "#c25157", "#61743d", "#a97fc4",
)


@dataclass(frozen=True)
class Raster:
    dataset: str
    bands: tuple[str, ...]
    regions: tuple[Region, ...]
    parts: tuple[tuple[str, ee.Image], ...]
    projection: ee.Projection
    visualization: dict | None = None
    classes: tuple[int, ...] = ()
    processing: tuple[str, ...] = ()
    recipe: str | None = None
    legacy_product_id: str | None = None

    def single(self) -> ee.Image:
        if len(self.parts) != 1:
            raise WorkflowError("one_raster_required", "此步骤需要一幅栅格。请指定单个影像时段。")
        return self.parts[0][1]


@dataclass(frozen=True)
class SamplePoints:
    source: WorkbenchRun
    artifact: PointsArtifact
    counts: tuple[SampleCounts, ...] = ()


@dataclass(frozen=True)
class SampleData:
    dataset: str
    bands: tuple[str, ...]
    codes: tuple[int, ...]
    training: ee.FeatureCollection
    validation: ee.FeatureCollection
    counts: dict
    scale: int
    quality: ClassificationQuality


@dataclass(frozen=True)
class Fit:
    classifier: ee.Classifier
    samples: SampleData
    trees: int
    seed: int


@dataclass(frozen=True)
class TableData:
    title: str
    headers: list[str]
    rows: list[list]
    sources: list[str]
    merge_key: tuple | None = None
    audit: dict | None = None


@dataclass(frozen=True)
class Assessment:
    tables: list[TableData]
    quality: ClassificationQuality


def _dataset(name: str) -> Dataset:
    dataset = DATASET_LOOKUP.get(name.casefold())
    if dataset is None:
        raise WorkflowError("dataset_unsupported", f"工作台还没有 {name} 的数据与波段定义。")
    return dataset


def _bands(names: list[str], available: tuple[str, ...], dataset: Dataset) -> tuple[str, ...]:
    aliases = {band.casefold(): band for band in available}
    aliases.update({band.removeprefix("SR_").casefold(): band for band in available if band.startswith("SR_")})
    for label, band in (dataset.spectral or {}).items():
        if band in available:
            aliases[label] = band
    resolved = []
    for name in names:
        band = aliases.get(name.casefold())
        if band is None:
            raise WorkflowError("unsupported_band", f"{dataset.id} 在当前栅格中没有波段 {name}。可用波段为 {', '.join(available)}。")
        if band not in resolved:
            resolved.append(band)
    return tuple(resolved)


_INDEX_INPUTS = {"NDVI": ("nir", "red"), "NDWI": ("green", "nir"), "EVI": ("nir", "red", "blue"),
                 "slope": ("elevation",)}


def complete_raster_inputs(plan: AnalysisPlan) -> AnalysisPlan:
    """Include source bands required by explicit derived-index and display steps."""
    steps = {step.id: step for step in plan.steps}
    for step in plan.steps:
        if not isinstance(step, (TransformStep, ShowRasterStep)):
            continue
        source = steps[step.raster]
        derived_bands = set()
        while isinstance(source, TransformStep):
            derived_bands.add(source.index.casefold())
            source = steps[source.raster]
        if not isinstance(source, RasterStep) or not (dataset := DATASET_LOOKUP.get(source.dataset.casefold())):
            continue
        if isinstance(step, TransformStep):
            required = (step.index,) if step.index in dataset.bands else _INDEX_INPUTS[step.index]
        else:
            required = [band for band in step.bands if band.casefold() not in derived_bands]
        try:
            original = _bands(source.bands, dataset.bands, dataset)
            bands = _bands([*source.bands, *required], dataset.bands, dataset)
        except WorkflowError:
            continue  # Preserve the existing error for unsupported selections or sensors.
        if original != bands and len(bands) <= 10:
            steps[source.id] = source.model_copy(update={"bands": list(bands)})
    return plan.model_copy(update={"steps": list(steps.values())})


def bind_monthly_lookback(plan: AnalysisPlan, months: int) -> AnalysisPlan:
    steps = {step.id: step for step in plan.steps}

    def source_of(step):
        source = steps[step.raster]
        while isinstance(source, TransformStep):
            source = steps[source.raster]
        return source.id

    sources = {source_of(step) for step in plan.steps if isinstance(step, StatsStep)}
    if len(sources) != 1:
        return plan
    source = steps[next(iter(sources))]
    if not isinstance(source, RasterStep):
        return plan
    if any(isinstance(step, ShowRasterStep) and source_of(step) == source.id for step in plan.steps):
        raise WorkflowError("plan_invalid", "Use separate raster sources for a single map image and a monthly chart.")
    steps[source.id] = source.model_copy(update={"start": None, "end": None, "date_policy": None,
                                                "lookback_months": months, "period": "monthly"})
    return plan.model_copy(update={"steps": list(steps.values())})


def _geometry(region: Region, store=None) -> ee.Geometry:
    if region.asset:
        asset = assets.asset_get(store, region.asset)
        if region.cloud_feature:
            if asset.ref != "gee" or asset.kind != "vector":
                raise WorkflowError("asset_region_required", "请选择已引用的 Earth Engine 矢量资产。")
            return ee.FeatureCollection(asset.gee_id).filter(ee.Filter.eq("system:index", region.cloud_feature)).geometry(1)
        return assets.asset_geometry(asset, region.feature)
    if region.bbox:
        return ee.Geometry.Rectangle(list(region.bbox), geodesic=False)
    district = region.district
    matches = ee.FeatureCollection(DISTRICT_ASSET).filter(ee.Filter.Or(
        ee.Filter.inList("NAME_EN", [district, f"{district} District"]), ee.Filter.eq("NAME_TC", district),
    ))
    if not matches.size().getInfo():
        raise WorkflowError("district_not_found", f"找不到行政区 {district}。")
    return matches.geometry()


def _union(regions: tuple[Region, ...], store=None) -> ee.Geometry | None:
    if len(regions) == 1:
        return _geometry(regions[0], store)
    if regions:
        shapes = [_geometry(region, store) for region in regions]
        if any(region.feature for region in regions):
            shapes = [shape.transform("EPSG:4326", 1) for shape in shapes]
        return ee.FeatureCollection([ee.Feature(shape) for shape in shapes]).geometry(1)
    return None


def _month_start(month: int) -> date:
    year, offset = divmod(month, 12)
    return date(year, offset + 1, 1)


def _month_number(day: date) -> int:
    return day.year * 12 + day.month - 1


def _periods(args: RasterStep, today: date | None = None) -> list[tuple[str, date, date]]:
    start, end = args.start, args.end
    if args.lookback_months:
        current = _month_number(today or datetime.now(timezone.utc).date())
        start, end = _month_start(current - args.lookback_months), _month_start(current)
    if args.period == "single":
        return [(f"{start} / {end}", start, end)]
    if args.period == "monthly":
        return [(f"{_month_start(month):%Y-%m}", max(start, _month_start(month)), min(end, _month_start(month + 1)))
                for month in range(_month_number(start), _month_number(end - timedelta(days=1)) + 1)]
    return [(str(year), max(start, date(year, 1, 1)), min(end, date(year + 1, 1, 1)))
            for year in range(start.year, end.year + 1) if date(year, 1, 1) < end]


def validate_plan_datasets(plan: AnalysisPlan, message: str = "") -> None:
    """Reject hallucinated GEE collection IDs before execution while preserving explicit user selectors."""
    supported = ", ".join(item.id for item in DATASETS)
    lowered_message = message.casefold()
    for step in plan.steps:
        if (isinstance(step, RasterStep) and "/" in step.dataset
                and step.dataset.casefold() not in DATASET_LOOKUP
                and step.dataset.casefold() not in lowered_message):
            raise WorkflowError(
                "plan_invalid",
                f"{step.id}: 不支持的数据集 {step.dataset}。请从受支持的公开数据集中选择：{supported}。",
            )


def validate_map_periods(plan: AnalysisPlan, raster_run: WorkbenchRun | None = None) -> None:
    """Reject statically identifiable multi-period map inputs before execution."""
    steps = {step.id: step for step in plan.steps}
    saved_periods = {item.id: len(item.periods) for item in raster_run.rasters} if raster_run else {}
    for step in plan.steps:
        if not isinstance(step, ShowRasterStep):
            continue
        source = steps[step.raster]
        while isinstance(source, TransformStep):
            source = steps[source.raster]
        if isinstance(source, RasterStep) and source.period != "single" and (source.start or source.lookback_months):
            count = len(_periods(source))
        elif isinstance(source, ReuseRasterStep):
            count = saved_periods.get(source.artifact, 1)
        else:
            count = 1
        if count > 1:
            raise WorkflowError("plan_invalid", f"{step.id}: show_raster accepts a single period, but {source.id} has {count}. "
                                "Keep the time series for statistics. Omit the map if not requested; use a separate single-period raster if requested.")


def _prepared(image: ee.Image, dataset: Dataset, bands: tuple[str, ...]) -> ee.Image:
    raw = image.select(list(bands))
    if dataset.id == "COPERNICUS/S2_SR_HARMONIZED":
        valid = image.select("SCL").remap([0, 1, 3, 8, 9, 10, 11], [0] * 7, 1)
        return raw.multiply(0.0001).updateMask(valid)
    if dataset.id in {"LANDSAT/LC08/C02/T1_L2", "LANDSAT/LC09/C02/T1_L2"}:
        clear = image.select("QA_PIXEL").bitwiseAnd(63).eq(0).And(image.select("QA_RADSAT").eq(0))
        return raw.multiply(0.0000275).add(-0.2).updateMask(clear)
    return raw.multiply(0.0001)  # MOD13Q1 NDVI and EVI


def _available_window(collection, roi, prepare, reducer, projection):
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    windows = [(end - timedelta(days=90 * (i + 1)), end - timedelta(days=90 * i)) for i in range(4)]
    subsets = [collection.filterDate(start.isoformat(), stop.isoformat()) for start, stop in windows]
    counts = ee.List([subset.size() for subset in subsets]).getInfo()
    for (start, stop), subset, count in zip(windows, subsets, counts):
        if not count:
            continue
        grid = projection(subset)
        image = getattr(prepare(subset), reducer)()
        valid = image.reduceRegion(ee.Reducer.count(), roi, grid.nominalScale(), grid,
                                   bestEffort=True, maxPixels=150_000, tileScale=4).getInfo()
        if valid and all(valid.values()):
            return f"{start} / {stop}", image, grid
    raise WorkflowError("no_scenes", "最近约一年内未找到覆盖该范围且有有效像元的时段。请调整范围或手动指定时段。")


def _raster(args: RasterStep, regions: tuple[Region, ...], store=None) -> Raster:
    dataset = _dataset(args.dataset)
    bands = _bands(args.bands, dataset.bands, dataset)
    if dataset.kind == "image":
        image = (ee.Image(dataset.id).select([0]).rename("land_use") if dataset.id == LAND_USE_ASSET
                 else ee.Image(dataset.id).select(list(bands)))
        return Raster(dataset.id, bands, regions, (("静态", image),), image.select([0]).projection())
    if dataset.kind == "tile_mosaic":
        if not regions:
            raise WorkflowError("region_required", "请提供要分析的区域。")
        tiles = ee.ImageCollection(dataset.id).filterBounds(_union(regions, store)).select(list(bands))
        if not tiles.size().getInfo():
            raise WorkflowError("no_scenes", f"{dataset.id} 未覆盖指定区域。")
        return Raster(dataset.id, bands, regions, (("静态", tiles.mosaic()),), ee.Image(tiles.first()).select([0]).projection())
    if not (args.start or args.date_policy or args.lookback_months):
        raise WorkflowError("dates_required", f"请为 {dataset.id} 指定开始和结束日期。")
    if not regions:
        raise WorkflowError("region_required", "请提供分析区域，或指定带区域的样本任务。")
    roi = _union(regions, store)
    catalog_collection = ee.ImageCollection(dataset.id)
    collection = catalog_collection.filterBounds(roi)
    preparation = {"COPERNICUS/S2_SR_HARMONIZED": "SCL 云、阴影等类别掩膜，反射率缩放 ×0.0001",
                   "LANDSAT/LC08/C02/T1_L2": "QA_PIXEL / QA_RADSAT 掩膜，反射率 ×0.0000275 −0.2",
                   "LANDSAT/LC09/C02/T1_L2": "QA_PIXEL / QA_RADSAT 掩膜，反射率 ×0.0000275 −0.2",
                   "MODIS/061/MOD13Q1": "指数缩放 ×0.0001"}[dataset.id]

    def grid(window):
        source = catalog_collection if dataset.grid == "dataset" else window
        return ee.Image(source.first()).select(bands[0]).projection()

    if args.date_policy:
        label, image, projection = _available_window(collection, roi,
            lambda window: window.map(lambda scene: _prepared(scene, dataset, bands)), args.reducer, grid)
        return Raster(dataset.id, bands, regions, ((label, image),), projection,
                      processing=("自动回查近期有有效像元的时段", f"时间聚合 {args.reducer}", preparation))
    periods = _periods(args)
    windows = [(label, collection.filterDate(start.isoformat(), end.isoformat())) for label, start, end in periods]
    counts = ee.Dictionary({label: window.size() for label, window in windows}).getInfo()
    missing = [label for label, count in counts.items() if not count]
    if missing and (args.period != "monthly" or len(missing) == len(windows)):
        raise WorkflowError("no_scenes", f"{dataset.id} 在这些指定时段与区域没有可用影像：{', '.join(missing)}。")
    # Fixed-grid collections use the catalog grid origin across different dates
    # and subsets. Regional sensors can require a scene in the local UTM zone.
    projection = grid(next(window for label, window in windows if counts[label]))
    parts = []
    for label, window in windows:
        if not counts[label]:
            empty = ee.Image.constant([0] * len(bands)).rename(list(bands)).updateMask(ee.Image.constant(0))
            parts.append((label, empty))
            continue
        inputs = window.map(lambda image: _prepared(image, dataset, bands))
        reduced = inputs.mean() if args.reducer == "mean" else inputs.median()
        parts.append((label, reduced))
    # Keep the reduction grid separate. Setting it on a collection composite can
    # introduce an intermediate resampling when the caller selects a new scale.
    return Raster(dataset.id, bands, regions, tuple(parts), projection,
                  processing=(f"{periods[0][1]} 至 {periods[-1][2]}（结束日不含）", f"时间聚合 {args.reducer}",
                              preparation,
                              *(("无可用影像的月份保留为空值",) if missing else ()),
                              "数据集参考网格" if dataset.grid == "dataset" else "区域首景参考网格"))


def _annual_evi(args: AnnualEviStep, current_id: str | None, store, regions: tuple[Region, ...]) -> Raster:
    existing = store.get(AnnualEviProduct, current_id) if current_id and args.source != "new" else None
    inputs = args.model_dump(include={"year", "max_scene_cloud"}, exclude_none=True)
    matches = existing and all(getattr(existing.spec, name) == value for name, value in inputs.items())
    if args.source == "current" and not matches:
        raise WorkflowError("evi_reference_missing", "请选中符合条件的年度 EVI，或明确要求生成新影像。")
    if not matches and not args.year:
        raise WorkflowError("dates_required", "请指定年度 EVI 的年份。")
    product = existing if matches else lab2.create_annual_evi(AnnualEviSpec(**inputs), store)
    image = _annual_image(product)
    return Raster(lab2.DATASET, ("EVI",), regions, ((str(product.spec.year), image),), image.projection(),
                  processing=(product.recipe, f"场景云量 < {product.spec.max_scene_cloud}%"), recipe=product.recipe,
                  legacy_product_id=product.id)


def _raster_profile(raster: Raster) -> Dataset:
    return DATASET_LOOKUP.get(raster.dataset.casefold()) or Dataset(raster.dataset, (), raster.bands)


def _attached_raster(step, asset, regions, store) -> Raster:
    if asset.ref == "run_raster":
        artifact = store.get_raster(asset.run_id, asset.output_id)
        if not artifact:
            raise WorkflowError("raster_reference_missing", "没有找到可复用的影像。")
        raster = _restore(artifact)
        bands = _bands(list(step.bands or raster.bands), raster.bands, _raster_profile(raster))
        return replace(raster, bands=bands, regions=regions or raster.regions,
                       parts=tuple((label, image.select(list(bands))) for label, image in raster.parts),
                       visualization=raster.visualization if bands == raster.bands else None)
    if asset.kind == "collection":
        if (not step.start and not step.date_policy) or not regions:
            raise WorkflowError("dates_required", "请给影像集指定开始时间、结束时间和分析范围。")
        known = DATASET_LOOKUP.get(asset.gee_id.casefold())
        if known and known.kind == "collection" and step.reducer != "mosaic":
            return _raster(RasterStep(id=step.id, op="raster", dataset=known.id, bands=step.bands or list(known.bands),
                                      start=step.start, end=step.end, date_policy=step.date_policy, reducer=step.reducer), regions, store)
        roi = _union(regions, store)
        collection = ee.ImageCollection(asset.gee_id).filterBounds(roi)
        if step.date_policy:
            offered = tuple(asset.metadata.get("bands") or ee.Image(ee.ImageCollection(asset.gee_id).first()).bandNames().getInfo())
            bands = _bands(list(step.bands or offered), offered, Dataset(asset.gee_id, (), offered))
            label, image, grid = _available_window(collection, roi, lambda subset: subset.select(list(bands)),
                step.reducer, lambda subset: ee.Image(subset.first()).select(bands[0]).projection())
            return Raster(asset.gee_id, bands, regions, ((label, image),), grid,
                          processing=("自动回查近期有有效像元的时段", f"原始波段值，时间聚合 {step.reducer}"))
        collection = collection.filterDate(step.start.isoformat(), step.end.isoformat())
        if not collection.size().getInfo():
            raise WorkflowError("no_scenes", "所选影像集在这个区域和时段没有影像。")
        first = ee.Image(collection.first())
        bands = tuple(step.bands or first.bandNames().getInfo())
        _bands(list(bands), tuple(first.bandNames().getInfo()), Dataset(asset.gee_id, (), bands))
        grid = first.select(bands[0]).projection()
        reduced = getattr(collection.select(list(bands)), step.reducer)()
        return Raster(asset.gee_id, bands, regions, ((f"{step.start} / {step.end}", reduced),), grid,
                      processing=(f"原始波段值，时间聚合 {step.reducer}",))
    parts = assets.asset_images(store, asset)
    image = parts[0][1]
    available = tuple(asset.metadata.get("bands") or image.bandNames().getInfo())
    dataset = asset.gee_id or asset.metadata.get("dataset") or asset.title
    profile = DATASET_LOOKUP.get(dataset.casefold()) or Dataset(dataset, (), available)
    bands = _bands(list(step.bands or available), available, profile)
    return Raster(dataset, bands, regions, tuple((label, part.select(list(bands))) for label, part in parts),
                  image.select(bands[0]).projection(), processing=(f"资产 {asset.title}",),
                  recipe=asset.metadata.get("recipe"))


def _transform(args: TransformStep, raster: Raster) -> Raster:
    if args.index in raster.bands:
        return raster
    dataset = _raster_profile(raster)
    method = f"派生 {args.index}"
    if args.index == "slope":
        _bands(list(_INDEX_INPUTS[args.index]), raster.bands, dataset)
        parts = [(label, image.addBands(ee.Terrain.slope(image.select("elevation")))) for label, image in raster.parts]
    else:
        bands = _bands(list(_INDEX_INPUTS[args.index]), raster.bands, dataset)
        if args.index != "EVI":
            method += "（掩膜负反射率及零分母）"
        parts = []
        for label, image in raster.parts:
            if args.index == "EVI":
                values = {key: image.select(band) for key, band in zip(("a", "b", "c"), bands)}
                derived = image.expression("2.5 * (a - b) / (a + 6 * b - 7.5 * c + 1)", values)
            else:
                total = image.select(bands[0]).add(image.select(bands[1]))
                derived = image.normalizedDifference(list(bands)).updateMask(total.gt(0))
            parts.append((label, image.addBands(derived.rename(args.index))))
    return replace(raster, bands=(*raster.bands, args.index), parts=tuple(parts),
                   processing=(*raster.processing, method))


def _statistics(args: StatsStep, raster: Raster, regions: tuple[Region, ...], store=None) -> TableData:
    if not regions:
        raise WorkflowError("region_required", "请提供要统计的矩形或行政区。")
    bands = _bands(args.bands, raster.bands, _raster_profile(raster))
    metrics = list(dict.fromkeys(args.metrics))
    reducers = {metric: getattr(ee.Reducer, metric)() for metric in metrics}
    features = []
    for region in regions:
        geometry = _geometry(region, store)
        for period, image in raster.parts:
            for band in bands:
                source = image.select(band).rename("value")
                # Shared-input weighted/unweighted reducers can change which
                # boundary pixels participate. Keep each metric invariant.
                values = {metric: source.reduceRegion(
                    reducer=reducer, geometry=geometry, scale=args.scale, crs=raster.projection,
                    maxPixels=25_000_000, tileScale=4,
                ).get("value") for metric, reducer in reducers.items()}
                features.append(ee.Feature(None, values).set({"region": region.name, "period": _table_period(period), "band": band}))
    # Avoid submitting an unbounded collection of concurrent reductions in a
    # single interactive request. Each batch preserves the same pixel reducers.
    batch_size = max(1, 12 // len(metrics))
    values = []
    crs = None
    for offset in range(0, len(features), batch_size):
        batch = features[offset:offset + batch_size]
        request = ee.Dictionary({"rows": ee.FeatureCollection(batch).toList(len(batch)),
                                 "crs": raster.projection.crs()})
        started = perf_counter()
        try:
            result = _retry_transient(request.getInfo)
        except Exception:
            log.warning("Regional reduction batch failed: rows=%d-%d/%d metrics=%d elapsed=%.2fs",
                        offset + 1, offset + len(batch), len(features), len(metrics), perf_counter() - started)
            raise
        values.extend(feature["properties"] for feature in result["rows"])
        crs = result["crs"]
    rows = [[value["region"], value["period"], value["band"], *[value.get(metric) for metric in metrics]] for value in values]
    if all(all(cell is None for cell in row[3:]) for row in rows):
        raise WorkflowError("no_valid_pixels", "指定区域没有可用像元。")
    technique = tuple(item for item in raster.processing if not item.endswith("（结束日不含）"))
    monthly = all(len(period) == 7 and period[4] == "-" for period, _ in raster.parts)
    title = f"{'、'.join(bands)} 月度区域统计" if monthly else "区域统计"
    return TableData(title, ["区域", "时段", "波段", *metrics], rows,
                     [raster.dataset, *raster.processing, f"统计尺度 {args.scale} m"],
                     merge_key=(raster.dataset, technique, bands, tuple(metrics), args.scale),
                     audit={"crs": crs, "bands": bands, "metrics": metrics})


def _point_samples(step: SampleRasterPointsStep, raster: Raster, points) -> tuple[TableData, dict]:
    bands = _bands(list(step.bands or raster.bands), raster.bands, _raster_profile(raster))
    scale = step.scale or raster.projection.nominalScale()
    features = []
    for name, coordinates in points:
        for period, image in raster.parts:
            values = image.select(list(bands)).reduceRegion(
                ee.Reducer.first(), ee.Geometry.Point(list(coordinates)), scale, raster.projection, maxPixels=4096,
            )
            features.append(ee.Feature(None, {"name": name, "period": _table_period(period),
                                             "location": list(coordinates), "values": values}))
    result = ee.Dictionary({"rows": ee.FeatureCollection(features).toList(len(features)),
                            "scale_m": scale, "crs": raster.projection.crs()}).getInfo()
    rows = []
    for feature in result.pop("rows"):
        values = feature["properties"]
        rows.append([values["name"], *values["location"], values["period"], *[values["values"].get(band) for band in bands]])
    return TableData("点位采样", ["点位", "经度", "纬度", "时段", *bands], rows,
                     [raster.dataset, *raster.processing, f"采样尺度 {result['scale_m']:.4g} m"]), {
        **result, "dataset": raster.dataset, "bands": bands, "periods": [label for label, _ in raster.parts],
        "processing": raster.processing,
    }


def _table_period(period: str) -> str:
    ends = period.split(" / ")
    if len(ends) == 2:
        start, end = (date.fromisoformat(value) for value in ends)
        if start == date(start.year, 1, 1) and end == date(start.year + 1, 1, 1):
            return str(start.year)
    return period


def _compare_labels(step: CompareLabelsStep, rows: feature_rows.FeatureRows) -> list[TableData]:
    result = feature_rows.compare_labels(rows, step.reference_field, step.prediction_field)
    labels, matrix, accuracy, kappa, by_class = feature_rows.confusion(result)
    sources = [*rows.sources, f"参考字段 {step.reference_field}，预测字段 {step.prediction_field}"]
    metrics = [
        ["输入记录数", result["provided"]], ["范围内记录数", result["in_scope"]],
        ["排除范围外", result["provided"] - result["in_scope"]],
        ["缺预测值", result["in_scope"] - result["with_prediction"]],
        ["有预测值但缺参考值或有效像元", result["with_prediction"] - result["paired"]],
        ["两列有值但类别无效", result["paired"] - result["valid"]],
        ["有效配对数", result["valid"]], ["总体精度", accuracy], ["Kappa", kappa],
    ]
    return [
        TableData("精度验证汇总", ["指标", "数值"], metrics, sources,
                  audit={"valid_pairs": result["valid"], "in_scope": result["in_scope"], "input_rows": result["provided"]}),
        TableData("混淆矩阵", ["参考 ↓ / 预测 →", *map(str, labels)],
                  [[label, *line] for label, line in zip(labels, matrix)], sources),
        TableData("各地类精度", ["类别", "生产者精度", "用户精度", "参考样本数", "预测样本数"], by_class, sources),
    ]


def _store_table(ctx: RunContext, table: TableData, merged: dict[tuple, int]) -> None:
    if table.merge_key and table.merge_key in merged:
        target = ctx.run.tables[merged[table.merge_key]]
        target.rows.extend(table.rows)
        target.rows.sort(key=lambda row: tuple(row[:3]))
        target.sources = list(dict.fromkeys([*target.sources, *table.sources]))
        ctx.save()
        return
    if table.merge_key:
        merged[table.merge_key] = len(ctx.run.tables)
    ctx.table(table.title, table.headers, table.rows, table.sources)


def _group_statistics(args: GroupStatsStep, raster: Raster, categories: Raster, regions: tuple[Region, ...], store=None) -> list[TableData]:
    if not regions:
        raise WorkflowError("region_required", "请提供分组统计的区域。")
    [band] = _bands([args.band], raster.bands, _raster_profile(raster))
    [class_band] = _bands([args.class_band], categories.bands, _raster_profile(categories))
    classes = categories.single().select(class_band)
    course_pair = raster.recipe == RECIPE and categories.dataset == LAND_USE_ASSET
    excluded = {*args.exclude_codes, *({0} if course_pair else set())}
    for code in sorted(excluded):
        classes = classes.updateMask(classes.neq(code))
    crs = None if course_pair else categories.projection if args.grid == "classes" else raster.projection
    lookup = lab2.LAND_USE_NAMES if categories.dataset == LAND_USE_ASSET else {}
    groups = []
    for region in regions:
        geometry = _geometry(region, store)
        groups.extend(ee.Feature(None, grouped_mean_counts(image.select(band), classes, geometry,
                                                          scale=args.scale, crs=crs, paired=course_pair))
                      .set({"region": region.name, "period": period}) for period, image in raster.parts)
    result = ee.FeatureCollection(groups).getInfo()["features"]
    rows = []
    for item in result:
        value = item["properties"]
        for row in rows_from_groups(value):
            code = int(row["code"])
            if not course_pair or (row["count"] and row["mean"] is not None):
                rows.append([value["region"], value["period"], code, lookup.get(code, str(code)), row["mean"], row["count"]])
    if not rows:
        raise WorkflowError("no_valid_pixels", "指定区内没有可用于分组统计的重叠像元。")
    sources = [raster.dataset, categories.dataset, *raster.processing, f"统计尺度 {args.scale} m"]
    tables = [TableData("按地类分组统计", ["区域", "时段", "地类代码", "地类", "均值", "有效像元"], rows, sources)]
    if args.layout == "compare" and len(regions) > 1:
        means = {(name, period, code): mean for name, period, code, label, mean, count in rows}
        keys = sorted({(period, code, label) for name, period, code, label, mean, count in rows})
        names = [region.name for region in regions]
        tables.append(TableData("区域地类对照", ["时段", "地类代码", "地类", *names],
                                [[period, code, label, *[means.get((name, period, code)) for name in names]]
                                 for period, code, label in keys], sources))
    return tables


def _features(args: FeaturesStep, raster: Raster, points: SamplePoints) -> SampleData:
    bands = _bands(args.bands, raster.bands, _raster_profile(raster))
    image = raster.single().select(list(bands))
    features = points.artifact.data["features"]
    collection = ee.FeatureCollection([
        ee.Feature(ee.Geometry(feature["geometry"]), {
            "__code": feature["properties"]["code"], "__split": feature["properties"]["split"],
        }) for feature in features
    ])
    grid = raster.projection.atScale(args.scale)
    sampled = image.addBands(ee.Image.pixelCoordinates(grid).rename(["pixel_x", "pixel_y"])).sampleRegions(
        collection=collection, properties=["__code", "__split"], projection=grid, scale=args.scale, tileScale=4,
    )
    training = sampled.filter(ee.Filter.eq("__split", "training"))
    validation = sampled.filter(ee.Filter.eq("__split", "validation"))
    same_pixel = ee.Filter.And(*(ee.Filter.equals(leftField=field, rightField=field) for field in ("pixel_x", "pixel_y")))
    held_out = ee.FeatureCollection(ee.Join.inverted().apply(validation, training, same_pixel))
    counts = ee.Dictionary({
        "train_classes": training.aggregate_histogram("__code"),
        "validation_classes": held_out.aggregate_histogram("__code"),
        "sampled_train": training.size(), "sampled_validation": validation.size(),
        "held_out": held_out.size(),
    }).getInfo()
    codes = tuple(sorted(int(code) for code in counts["train_classes"]))
    if len(codes) < 2:
        raise WorkflowError("insufficient_classes", "提取特征后不足两个地类有有效训练样本。请检查特征影像覆盖和掩膜。")
    known = held_out.filter(ee.Filter.inList("__code", list(codes)))
    counts["evaluated"] = sum(value for code, value in counts["validation_classes"].items() if int(code) in codes)
    counts["input_train"] = sum(item["properties"]["split"] == "training" for item in features)
    counts["input_validation"] = len(features) - counts["input_train"]
    indices = list(range(len(codes)))
    labels = {point["properties"]["code"] for point in features}
    artifact = points.artifact
    course_source = points.source.action == "rank_and_sample_district"
    label_year = artifact.label_year if artifact.label_year else (2021 if course_source else None)
    period, _ = raster.parts[0]
    findings = []
    ends = period.split(" / ")
    if label_year and len(ends) == 2:
        first, last = (date.fromisoformat(value) for value in ends)
        if not (first < date(label_year + 1, 1, 1) and last > date(label_year, 1, 1)):
            findings.append("标签年份和影像时段不重叠。")
    quality = ClassificationQuality(
        status="unassessed", label_source=artifact.label_source or (LAND_USE_ASSET if course_source else None),
        label_year=label_year, image_period=period, findings=findings,
        class_support=[ClassSupport(code=code, training=counts["train_classes"].get(str(code), 0),
                                    held_out=counts["validation_classes"].get(str(code), 0) if code in codes else 0)
                       for code in sorted(labels)],
    )
    return SampleData(raster.dataset, bands, codes,
                      training.remap(list(codes), indices, "__code"),
                      known.remap(list(codes), indices, "__code"),
                      counts, args.scale, quality)


def _train(args: TrainStep, samples: SampleData) -> Fit:
    classifier = ee.Classifier.smileRandomForest(numberOfTrees=args.trees, seed=args.seed).train(
        features=samples.training, classProperty="__code", inputProperties=list(samples.bands),
    )
    # Earth Engine is lazy. Force training here so the step surfaces training errors.
    classifier.schema().getInfo()
    return Fit(classifier, samples, args.trees, args.seed)


def _classify(raster: Raster, model: Fit, store=None) -> Raster:
    if model.samples.dataset != raster.dataset:
        raise WorkflowError("predictor_source_mismatch", "分类影像必须沿用训练时的数据源与特征定义。")
    bands = _bands(list(model.samples.bands), raster.bands, _raster_profile(raster))
    geometry = ee.FeatureCollection([ee.Feature(_geometry(region, store)) for region in raster.regions]).geometry()
    grid = raster.projection.atScale(model.samples.scale)
    image = (raster.single().select(list(bands)).classify(model.classifier, "class_index")
             .setDefaultProjection(grid).clip(geometry))
    colors = [PALETTE[index % len(PALETTE)] for index in range(len(model.samples.codes))]
    return replace(raster, bands=("class_index",), parts=((raster.parts[0][0], image),),
                   visualization={"min": 0, "max": len(colors) - 1, "palette": colors},
                   classes=model.samples.codes)


def _assess(args: AssessStep, model: Fit) -> Assessment:
    samples = model.samples
    counts = samples.counts
    if counts["evaluated"]:
        predicted = samples.validation.classify(model.classifier)
        matrix = predicted.errorMatrix("__code", "classification", order=list(range(len(samples.codes))))
        result = ee.Dictionary({"matrix": matrix.array(), "oa": matrix.accuracy(), "kappa": matrix.kappa()}).getInfo()
    else:
        result = {"matrix": [[0] * len(samples.codes) for _ in samples.codes], "oa": None, "kappa": None}
    if sum(map(sum, result["matrix"])) != counts["evaluated"]:
        raise WorkflowError("validation_matrix_inconsistent", "混淆矩阵计数和用于评估的留出样本数量不一致。", 502)
    sources = [samples.dataset, f"特征 {', '.join(samples.bands)}，尺度 {samples.scale} m，{model.trees} 棵树，seed {model.seed}"]
    metrics = [
        ["总体精度", result["oa"]], ["Kappa", result["kappa"]], ["输入训练点", counts["input_train"]],
        ["有效训练点", counts["sampled_train"]], ["输入留出点", counts["input_validation"]],
        ["有特征值的留出点", counts["sampled_validation"]], ["排除训练像元重叠", counts["sampled_validation"] - counts["held_out"]],
        ["排除训练集中未见地类", counts["held_out"] - counts["evaluated"]], ["参与评估的留出点", counts["evaluated"]],
    ]
    quality = assess_quality(samples.quality, args, dict(zip(samples.codes, map(sum, result["matrix"]))), result["oa"], result["kappa"])
    return Assessment([
        TableData("随机森林混淆矩阵", ["实际 ↓ / 预测 →", *map(str, samples.codes)],
                  [[code, *row] for code, row in zip(samples.codes, result["matrix"])], sources),
        TableData("留出样本评估", ["指标", "数值"], metrics, sources),
    ], quality)


def _record(node_id: str, output: Raster) -> RasterArtifact:
    return RasterArtifact(id=node_id, dataset=output.dataset, bands=list(output.bands), regions=list(output.regions),
                          title="随机森林分类" if output.classes else f"{output.dataset} · {', '.join(output.bands)}",
                          parts=[RasterPartRecord(label=label, image=ee.serializer.encode(image)) for label, image in output.parts],
                          projection=ee.serializer.encode(output.projection), classes=list(output.classes),
                          visualization=output.visualization, processing=list(output.processing), recipe=output.recipe)


def _restore(artifact: RasterArtifact) -> Raster:
    return Raster(artifact.dataset, tuple(artifact.bands), tuple(artifact.regions),
                  tuple((part.label, ee.Image(ee.deserializer.decode(part.image))) for part in artifact.parts),
                  ee.Projection(ee.deserializer.decode(artifact.projection)), artifact.visualization,
                  tuple(artifact.classes), tuple(artifact.processing), artifact.recipe)


def _map_raster(step: ShowRasterStep, raster: Raster, regions, store, *, common_stretch=False):
    if len(raster.parts) != 1:
        raise WorkflowError("map_period_missing", "请选择要显示的单个时段，或分别生成每个时段的图层。")
    label, image = raster.parts[0]
    roi = _union(regions, store) if regions else image.geometry()
    bounds = assets._bounds(roi)
    visual = raster.visualization if not step.bands else None
    bands = tuple(visual.get("bands", raster.bands)) if visual else raster.bands
    if not visual:
        bands = _bands(list(step.bands or [raster.bands[0]]), raster.bands, _raster_profile(raster))
        if len(bands) not in {1, 3}:
            raise WorkflowError("map_bands_invalid", "地图显示需要一个波段或三个 RGB 波段。")
        stats = image.select(list(bands)).reduceRegion(ee.Reducer.percentile([5, 95]), roi, raster.projection.nominalScale(),
                                                       raster.projection, bestEffort=True, maxPixels=150_000, tileScale=4).getInfo()
        ranges = [(stats.get(f"{band}_p5"), stats.get(f"{band}_p95")) for band in bands]
        if any(value is None or not isfinite(value) for limits in ranges for value in limits):
            raise WorkflowError("no_valid_pixels", "该范围和时段没有可显示的有效像元。")
        mins, maxs = zip(*[(low, high if high > low else low + 1) for low, high in ranges])
        if common_stretch and len(bands) == 3:
            mins, maxs = (min(mins),) * 3, (max(maxs),) * 3
        visual = {"bands": list(bands), "min": list(mins), "max": list(maxs)}
        if len(bands) == 1:
            visual["palette"] = ["#402873", "#2c7894", "#52ab82", "#f2dd75"]
    if raster.classes and not step.bands:
        legend = dict(zip(map(str, raster.classes), visual["palette"]))
    elif len(bands) == 1 and visual.get("palette"):
        low, high = (values[0] if isinstance(values, list) else values for values in (visual["min"], visual["max"]))
        palette = visual["palette"]
        legend = {f"{low + (high - low) * i / (len(palette) - 1):.6g}": color for i, color in enumerate(palette)}
    else:
        legend = {}
    rendered = replace(raster, regions=regions, parts=((label, image.clip(roi) if regions else image),),
                       visualization=visual)
    return rendered, bounds, legend


def map_metadata(raster: Raster, bounds) -> dict:
    visual = raster.visualization or {}
    return {"dataset": raster.dataset, "bands": list(visual.get("bands", raster.bands)),
            "periods": [label for label, _ in raster.parts], "processing": list(raster.processing),
            "bounds": bounds, "visualization": visual}


_map_handles = ReadCache(ttl=1200, max_entries=24)


def _tile_fetcher(store: WorkbenchStore, run_id: str, artifact_id: str):
    artifact = store.get_raster(run_id, artifact_id)
    if not artifact or artifact.visualization is None:
        raise WorkflowError("layer_not_found", "未找到对应的分析图层。", 404)
    initialize_gee()
    return _restore(artifact).single().getMapId({**artifact.visualization, "format": "png"})["tile_fetcher"]


def tile_fetcher(store: WorkbenchStore, run_id: str, artifact_id: str):
    return _map_handles.read((store.path, current_project(), run_id, artifact_id),
                             lambda: _tile_fetcher(store, run_id, artifact_id))


def _retry_transient(operation):
    for attempt in range(2):
        try:
            return operation()
        except RefreshError as exc:
            raise WorkflowError("gee_auth_required", "Earth Engine 凭据已失效，请完成本机授权后重试。", 401) from exc
        except ee.EEException as exc:
            response = getattr(exc.__cause__ or exc.__context__, "resp", None)
            status = getattr(response, "status", None)
            if status == 401:
                raise WorkflowError("gee_auth_required", "Earth Engine 授权已失效，请重新连接。", 401) from exc
            if status == 403:
                raise WorkflowError("gee_access_denied", "Earth Engine 拒绝访问。请检查当前项目和资产的读权限。", status) from exc
            if status not in {429, 500, 502, 503, 504}:
                raise
            log.warning("Transient Earth Engine response HTTP %s (attempt %d of 2)", status, attempt + 1)
            if attempt:
                raise WorkflowError("gee_temporarily_unavailable", "Earth Engine 暂时无法完成该步骤，重试后仍未恢复。", 503) from exc
            sleep(0.4)


def execute_plan(ctx: RunContext, plan: AnalysisPlan, current_sample: WorkbenchRun | None,
                 latest_sample: WorkbenchRun | None, raster_run: WorkbenchRun | None) -> str:
    _retry_transient(initialize_gee)
    store = ctx.store
    regions = tuple(plan.regions)
    attached = {asset_id: assets.asset_get(store, asset_id) for asset_id in ctx.run.asset_ids}

    def reference(asset_id):
        item = attached.get(asset_id)
        if item is None:
            raise WorkflowError("asset_reference_required", "请先把要使用的资产加入 AI 上下文。")
        return item

    selected_areas = {item.drawing.layer_id for item in attached.values() if item.drawing and
                      item.drawing.scope == "feature" and assets.drawing_features(item, "polygon", "rectangle")}
    saved_scopes = region_resolution.referenced_regions(store, plan, current_sample, raster_run)

    def record_saved_scope(source, areas, artifact=None):
        step, timer = ctx.start_step("复用已保存范围")
        step.parameters.update(scope_method="已保存范围", scope_source=source.id,
                               scope_id=artifact or source.id, regions=[item.name for item in areas])
        ctx.finish_step(step, timer)

    def expand_region(region):
        if region.saved:
            areas = saved_scopes.get((region.saved.source, region.saved.artifact), ())
            chosen = [item for item in areas if not region.saved.area or region.saved.area == item.name]
            if not chosen:
                raise WorkflowError("region_required", "找不到已引用产物的这一范围。")
            owner = raster_run if region.saved.source == "raster" else current_sample
            record_saved_scope(owner, chosen, region.saved.artifact)
            return chosen
        if region.place or region.district:
            return [region_resolution.resolve_named(ctx, region)]
        if not region.asset:
            return [region]
        asset = reference(region.asset)
        if not asset.drawing:
            return [region]
        features = [item for item in assets.drawing_features(asset, "polygon", "rectangle")
                    if not region.feature or item.id == region.feature]
        if not features:
            raise WorkflowError("region_required", "请选择图层中的多边形或矩形作为统计范围。")
        return [Region(name=item.name, asset=asset.id, feature=item.id) for item in features]

    has_raster_point_sampling = any(isinstance(step, SampleRasterPointsStep) for step in plan.steps)
    reads_feature_rows = any(isinstance(step, ReadFeatureRowsStep) for step in plan.steps)
    has_area_output = any(isinstance(step, (StatsStep, GroupStatsStep, ClassifyStep)) for step in plan.steps)
    zone_assets = dict.fromkeys(step.zones for step in plan.steps if isinstance(step, ZonalClassStatsStep))
    if not regions and zone_assets:
        regions = tuple(Region(name=reference(asset_id).title[:80], asset=asset_id) for asset_id in zone_assets)
    elif not regions and not reads_feature_rows and (not has_raster_point_sampling or has_area_output):
        regions = tuple(Region(name=item.title[:80], asset=item.id) for item in attached.values()
                        if (not item.drawing and item.kind in {"region", "vector"}) or
                        (assets.drawing_features(item, "polygon", "rectangle") and
                         (item.drawing.scope == "feature" or item.drawing.layer_id not in selected_areas)))
    used_names = set()
    expanded = []
    for region in (item for source in regions for item in expand_region(source)):
        name, number = region.name, 2
        while name in used_names:
            name = f"{region.name[:74]} ({number})"
            number += 1
        used_names.add(name)
        expanded.append(region.model_copy(update={"name": name}))
    regions = tuple(expanded)
    max_regions = zonal_sampling.MAX_ZONES if zone_assets and not has_area_output else 20
    if len(regions) > max_regions:
        raise WorkflowError("region_required", f"一次最多统计 {max_regions} 个研究区，请选择一个较小的范围。")

    def point_features(step):
        asset = reference(step.points)
        if asset.drawing:
            features = [item for item in assets.drawing_features(asset, "point") if not step.feature or item.id == step.feature]
            return [(item.name, item.geometry.coordinates, item) for item in features]
        if asset.geometry and asset.geometry.type == "point":
            return [(asset.title, asset.geometry.coordinates, None)]
        if asset.ref == "run_points":
            points = store.get_points(asset.run_id)
            return [(f"点 {index}", feature["geometry"]["coordinates"], None)
                    for index, feature in enumerate(points.data["features"], start=1)]
        return []

    point_inputs = {}
    raster_point_scopes = {}
    for step in plan.steps:
        if isinstance(step, SampleRasterPointsStep):
            points = point_features(step)
            if not points or len(points) > 60:
                raise WorkflowError("point_required", "请选择一个点位或含 1 至 60 个点的图层作为采样输入。")
            point_inputs[step.id] = points
            point_regions = [Region(name=name[:80], asset=step.points, feature=item.id) if item else
                             Region(name=name[:80], bbox=(max(-180, x - .000001), max(-85, y - .000001),
                                                          min(180, x + .000001), min(85, y + .000001)))
                             for name, (x, y), item in points]
            raster_point_scopes.setdefault(step.raster, []).extend(point_regions)
    for step in reversed(plan.steps):
        if isinstance(step, TransformStep) and step.id in raster_point_scopes:
            raster_point_scopes.setdefault(step.raster, []).extend(raster_point_scopes[step.id])
    saved_points = ctx.store.get_points(current_sample.id) if current_sample else None

    def reuse_import(step: ImportPointsStep) -> bool:
        return region_resolution.reuses_import(step, saved_points)

    def sample_source(step: PointsStep) -> WorkbenchRun | None:
        if step.source == "asset":
            item = reference(step.asset)
            if item.ref != "run_points":
                raise WorkflowError("sample_reference_missing", "请选择已有训练与留出划分的点集。")
            return store.get(item.run_id)
        return latest_sample if step.source == "latest" else current_sample

    feature_regions = regions if plan.regions else ()
    if not regions and plan.viewport_quote and ctx.run.viewport and any(
        isinstance(step, (RasterStep, AssetRasterStep, ReadFeatureRowsStep)) for step in plan.steps
    ):
        try:
            regions = (Region(name="当前地图范围", bbox=ctx.run.viewport),)
            feature_regions = regions
        except ValueError as exc:
            raise WorkflowError("region_required", "当前地图范围过大。请放大地图或指定具体研究区。") from exc
    if not regions:
        related = [sample_source(step) for step in plan.steps if isinstance(step, PointsStep)]
        related.extend(current_sample for step in plan.steps if isinstance(step, ImportPointsStep) and reuse_import(step))
        sources = {source.id: source for source in related if source}
        if len(sources) == 1:
            source = next(iter(sources.values()))
            regions = region_resolution.point_regions(store, source)
            if regions:
                record_saved_scope(source, regions)
    ctx.run.resolved_regions = list(regions)
    saved_rasters = {artifact: areas for (source, artifact), areas in saved_scopes.items() if source == "raster"}
    if not regions and len(saved_rasters) == 1 and not any(
            isinstance(step, (RasterStep, AssetRasterStep, AnnualEviStep)) for step in plan.steps):
        (artifact, areas), = saved_rasters.items()
        ctx.run.resolved_regions = list(areas)
        record_saved_scope(raster_run, areas, artifact)
    pending = {step.id: step for step in plan.steps}
    consumed = set().union(*(dependencies(step) for step in plan.steps))
    outputs = {}
    merged_tables = {}

    def compute(step: AnalysisStep, inputs):
        scope = (*regions, *raster_point_scopes.get(step.id, ()))
        if isinstance(step, AssetRasterStep):
            return _attached_raster(step, reference(step.asset), scope, store)
        if isinstance(step, AssetTableStep):
            asset = reference(step.asset)
            if asset.kind not in {"table", "chart"}:
                raise WorkflowError("asset_table_required", "请选择统计表或已保存图表。")
            table = assets.task_table(store, asset.run_id, asset.output_id)
            return [TableData(table.title, table.headers, table.rows, [*table.sources, asset.title])]
        if isinstance(step, ReadPointStep):
            asset, point = reference(step.asset), reference(step.point)
            shape = point.drawing.features[0].geometry if point.drawing and len(point.drawing.features) == 1 else point.geometry
            if not shape or shape.type != "point":
                raise WorkflowError("point_required", "请从地图选择一个点位。")
            result = assets.inspect_asset(store, asset.id, *shape.coordinates)
            values = [[key, val if isinstance(val, (str, int, float)) else str(val)]
                      for key, val in result["values"].items() if val is not None]
            return TableData("图层点位读数", ["波段或字段", "值"], values, [asset.title]), {
                "dataset": asset.gee_id or asset.title, "scale_m": result["scale"], "coordinates": shape.coordinates}
        if isinstance(step, SampleRasterPointsStep):
            return _point_samples(step, inputs[step.raster], [(name, coordinates) for name, coordinates, _ in point_inputs[step.id]])
        if isinstance(step, ReadFeatureRowsStep):
            asset = reference(step.asset) if step.asset else None
            samples = store.get_points(asset.run_id) if asset and asset.ref == "run_points" else saved_points if step.source else None
            if (step.source or asset and asset.ref == "run_points") and not samples:
                raise WorkflowError("sample_reference_missing", "请引用要使用的已保存点集。")
            for region in feature_regions:
                if region.asset:
                    geometry = assets.asset_get(store, region.asset).geometry
                    if geometry and geometry.type not in {"polygon", "rectangle"}:
                        raise WorkflowError("region_required", "请选择多边形或矩形作为样本筛选范围。")
            rows = feature_rows.read_rows(store, asset, samples, step.split, _union(feature_regions, store))
            return replace(rows, sources=(*rows.sources, *(f"筛选范围 {region.name}" for region in feature_regions)))
        if isinstance(step, ExtractRasterValuesStep):
            raster = inputs[step.raster]
            if len(raster.bands) != 1 and any(item.band is None for item in step.values):
                raise WorkflowError("raster_band_required", "请指定要提取的栅格波段。")
            bands = [_bands([item.band or raster.bands[0]], raster.bands, _raster_profile(raster))[0]
                     for item in step.values]
            return feature_rows.extract_values(inputs[step.rows], raster.single(), raster.projection,
                                              list(zip(bands, (item.field for item in step.values))), step.scale, raster.dataset)
        if isinstance(step, CompareLabelsStep):
            return _compare_labels(step, inputs[step.rows])
        if isinstance(step, AnnualEviStep):
            return _annual_evi(step, ctx.run.product_id, ctx.analysis, regions)
        if isinstance(step, RasterStep):
            return _raster(step, scope, store) if any(region.asset for region in scope) else _raster(step, scope)
        if isinstance(step, ReuseRasterStep):
            artifact = ctx.store.get_raster(raster_run.id, step.artifact) if raster_run else None
            if not artifact or artifact.classes and not isinstance(plan, MapPlan):
                raise WorkflowError("raster_reference_missing", "没有找到可复用的影像。请选中原始分析任务。")
            return _restore(artifact)
        if isinstance(step, TransformStep):
            return _transform(step, inputs[step.raster])
        if isinstance(step, ShowRasterStep):
            raster = inputs[step.raster]
            return _map_raster(step, raster, regions or raster.regions, store)
        if isinstance(step, StatsStep):
            return [_statistics(step, inputs[step.raster], regions or inputs[step.raster].regions, store)]
        if isinstance(step, GroupStatsStep):
            return _group_statistics(step, inputs[step.raster], inputs[step.categories], regions or inputs[step.raster].regions, store)
        if isinstance(step, ZonalClassStatsStep):
            raster = inputs[step.raster]
            if not step.band and len(raster.bands) != 1:
                raise WorkflowError("class_band_required", "请选择一个用于分区统计的类别波段。")
            [band] = _bands([step.band or raster.bands[0]], raster.bands, _raster_profile(raster))
            return zonal_sampling.statistics(step, reference(step.zones), raster.single().select(band), raster.dataset)
        if isinstance(step, SelectZoneStep):
            return zonal_sampling.select(step, inputs[step.from_stats])
        if isinstance(step, StratifiedSampleStep):
            selected = inputs[step.zone]
            counts, data = zonal_sampling.sample(step, selected)
            artifact = PointsArtifact(id=ctx.run.id, data=data, label_source=selected.statistics.dataset,
                                      label_field="code", regions=[selected.region])
            return SamplePoints(ctx.run, artifact, tuple(counts))
        if isinstance(step, ImportPointsStep):
            if reuse_import(step):
                return SamplePoints(current_sample, saved_points)
            artifact = import_labels(ctx.run.id, step, _union(regions, store))
            return SamplePoints(ctx.run, artifact.model_copy(update={"regions": list(regions)}))
        if isinstance(step, PointsStep):
            source = sample_source(step)
            artifact = ctx.store.get_points(source.id) if source else None
            if not artifact:
                raise WorkflowError("sample_reference_missing", "请在最近任务里选中已有标签和训练／验证划分的点集。")
            return SamplePoints(source, artifact)
        if isinstance(step, FeaturesStep):
            return _features(step, inputs[step.raster], inputs[step.points])
        if isinstance(step, TrainStep):
            return _train(step, inputs[step.samples])
        if isinstance(step, ClassifyStep):
            return _classify(inputs[step.raster], inputs[step.model], store)
        return _assess(step, inputs[step.model])

    with ThreadPoolExecutor(max_workers=3) as executor:
        failed: dict[str, Exception] = {}
        while pending:
            previous = dict(outputs)
            ready = [step for step in pending.values() if dependencies(step) <= previous.keys()]
            if not ready:
                break
            futures = {}
            for step in ready:
                del pending[step.id]
                title = TITLES["points"] if isinstance(step, ImportPointsStep) and reuse_import(step) else TITLES[step.op]
                progress, start = ctx.start_step(title)
                progress.parameters = step.model_dump(mode="json", exclude={"id", "op"}, exclude_none=True)
                if isinstance(step, (AssetRasterStep, AssetTableStep, ReadPointStep)):
                    progress.inputs.append(assets.analysis_source(reference(step.asset)))
                if isinstance(step, ReadPointStep):
                    progress.inputs.append(assets.analysis_source(reference(step.point)))
                if isinstance(step, SampleRasterPointsStep):
                    progress.inputs.extend(assets.analysis_source(reference(step.points), item)
                                           for _, _, item in point_inputs[step.id])
                    progress.inputs = list({(item.asset_id, item.feature_id): item for item in progress.inputs}.values())
                if isinstance(step, ZonalClassStatsStep):
                    progress.inputs.append(assets.analysis_source(reference(step.zones)))
                if isinstance(step, ReadFeatureRowsStep):
                    if step.asset:
                        progress.inputs.append(assets.analysis_source(reference(step.asset)))
                    elif current_sample:
                        progress.parameters["source_run_id"] = current_sample.id
                    for region in feature_regions:
                        if region.asset:
                            asset = assets.asset_get(store, region.asset)
                            feature = next((item for item in assets.drawing_features(asset) if item.id == region.feature), None)
                            progress.inputs.append(assets.analysis_source(asset, feature))
                    if feature_regions:
                        progress.parameters["regions"] = [region.name for region in feature_regions]
                if isinstance(step, (StatsStep, GroupStatsStep)):
                    raster = previous[step.raster]
                    progress.parameters.update(dataset=raster.dataset, periods=[label for label, _ in raster.parts],
                                               processing=raster.processing)
                    for region in regions or raster.regions:
                        if region.asset:
                            asset = assets.asset_get(store, region.asset)
                            feature = next((item for item in assets.drawing_features(asset) if item.id == region.feature), None)
                            progress.inputs.append(assets.analysis_source(asset, feature))
                    progress.parameters["regions"] = [region.name for region in regions or raster.regions]
                ctx.save()
                future = submit_with_earth_context(executor, _retry_transient, lambda node=step: compute(node, previous))
                futures[future] = (step, progress, start)
            for task in as_completed(futures):
                step, progress, start = futures[task]
                try:
                    output = task.result()
                    if isinstance(step, ShowRasterStep):
                        raster, bounds, legend = output
                        artifact = _record(step.id, raster)
                        ctx.store.save_raster(ctx.run.id, artifact)
                        _retry_transient(lambda: tile_fetcher(ctx.store, ctx.run.id, step.id))
                        label = raster.parts[0][0]
                        metadata = map_metadata(raster, bounds)
                        progress.parameters.update(metadata)
                        title = f"{raster.dataset} · {', '.join(metadata['bands'])}"
                        if label not in {"静态", "原始影像"}:
                            title += f" · {label}"
                        ctx.run.layers.append(TaskLayer(kind="raster", title=title, focus=True, bounds=bounds,
                            url=f"/api/workbench/runs/{ctx.run.id}/rasters/{step.id}", legend=legend, metadata=metadata))
                    elif isinstance(output, Raster):
                        artifact = _record(step.id, output)
                        progress.parameters.update(dataset=output.dataset, bands=output.bands,
                                                   periods=[label for label, _ in output.parts], processing=output.processing)
                        if isinstance(step, (RasterStep, AssetRasterStep)) and all(label in {"静态", "原始影像"} for label, _ in output.parts):
                            for key in ("start", "end", "reducer", "period"):
                                progress.parameters.pop(key, None)
                        ctx.store.save_raster(ctx.run.id, artifact)
                        explicitly_shown = any(isinstance(item, ShowRasterStep) and item.raster == step.id for item in plan.steps)
                        if artifact.visualization and not explicitly_shown:
                            route = f"/api/workbench/runs/{ctx.run.id}/rasters/{artifact.id}"
                            legend = dict(zip(map(str, output.classes), artifact.visualization["palette"]))
                            bounds = output.regions[0].bbox if len(output.regions) == 1 else None
                            ctx.run.layers.append(TaskLayer(kind="raster", title=artifact.title, url=route, legend=legend, bounds=bounds))
                        elif not artifact.visualization:
                            ctx.run.rasters.append(artifact.summary())
                        if output.legacy_product_id:
                            ctx.run.product_id = output.legacy_product_id
                            if not explicitly_shown:
                                ctx.run.layers.append(TaskLayer(kind="raster", title=f"{output.parts[0][0]} 年度 EVI",
                                                                url=f"/api/workbench/evi/{output.legacy_product_id}/layer"))
                    elif isinstance(output, zonal_sampling.ZonalStatistics):
                        progress.parameters.update(scale=output.scale, name_field=output.name_field,
                                                   region_count=len(output.zones), dataset=output.dataset)
                        ctx.table("各分区面积与地类数", ["分区", "面积（平方公里）", "地类数"],
                                  [[zone.name, zone.area_km2, zone.class_count] for zone in output.zones],
                                  [output.asset.gee_id or output.asset.title, output.dataset, f"统计尺度 {output.scale:g} m"])
                    elif isinstance(output, zonal_sampling.SelectedZone):
                        progress.parameters.update(regions=[output.zone.name], area_km2=output.zone.area_km2,
                                                   class_count=output.zone.class_count, scope_id=output.zone.key)
                        ctx.table("选中分区", ["分区", "面积（平方公里）", "地类数"],
                                  [[output.zone.name, output.zone.area_km2, output.zone.class_count]],
                                  [output.statistics.asset.gee_id or output.statistics.asset.title])
                    elif isinstance(output, SamplePoints):
                        ctx.run.sample_run_id = output.source.id
                        if isinstance(step, StratifiedSampleStep):
                            ctx.store.save_points(output.artifact)
                            ctx.run.resolved_regions = output.artifact.regions
                            if step.show_points:
                                ctx.run.layers.append(TaskLayer(kind="points", title="分层样本点", focus=True,
                                    url=f"/api/workbench/runs/{ctx.run.id}/points"))
                            ctx.table("分层样本数量", ["地类代码", "训练点", "留出点", "达到配额"],
                                      [[item.code, item.training, item.validation,
                                        "是" if (item.training, item.validation) ==
                                            (step.training_per_class, step.validation_per_class) else "否"] for item in output.counts],
                                      [output.artifact.label_source, f"seed: {step.seed}"])
                        if isinstance(step, ImportPointsStep):
                            if output.source.id == ctx.run.id:
                                ctx.store.save_points(output.artifact)
                            if not any(isinstance(other, FeaturesStep) and other.points == step.id for other in plan.steps):
                                ctx.run.layers.append(TaskLayer(kind="points", title="标签点", url=f"/api/workbench/runs/{output.source.id}/points"))
                                counts = {"training": 0, "validation": 0}
                                for feature in output.artifact.data["features"]:
                                    counts[feature["properties"]["split"]] += 1
                                ctx.table("标签点", ["训练点", "留出点"], [list(counts.values())], [step.asset_id])
                    elif isinstance(output, Fit):
                        ctx.run.quality = output.samples.quality
                    elif isinstance(output, feature_rows.FeatureRows):
                        if isinstance(step, ExtractRasterValuesStep):
                            progress.parameters.update(sources=output.sources, scale_m=output.scale)
                            if step.show_table or step.id not in consumed:
                                headers, values, total = _retry_transient(lambda: feature_rows.value_preview(output))
                                sources = list(output.sources)
                                if len(values) < total:
                                    sources.append(f"预览 {len(values)} / {total} 个点，下载文件包含预览行。")
                                progress.parameters.update(total_points=total, preview_rows=len(values))
                                _store_table(ctx, TableData("逐点栅格读数", headers, values, sources), merged_tables)
                    elif isinstance(output, Assessment):
                        ctx.run.quality = output.quality
                        for table in output.tables:
                            ctx.table(table.title, table.headers, table.rows, table.sources)
                    elif isinstance(step, (SampleRasterPointsStep, ReadPointStep)):
                        table, parameters = output
                        progress.parameters.update(parameters)
                        _store_table(ctx, table, merged_tables)
                    elif isinstance(output, list):
                        for table in output:
                            if table.audit:
                                progress.parameters.update(table.audit)
                            _store_table(ctx, table, merged_tables)
                    outputs[step.id] = output
                except Exception as exc:
                    failed[step.id] = exc
                    ctx.finish_step(progress, start, exc)
                else:
                    ctx.finish_step(progress, start)
        if failed:
            first_failure = next(step.id for step in plan.steps if step.id in failed)
            raise failed[first_failure]
    if plan.chart and not ctx.run.tables:
        raise WorkflowError("chart_data_missing", "没有生成可绘图的数据表。")
    if plan.chart == "line" and any(isinstance(step, RasterStep) and step.period == "monthly" for step in plan.steps):
        if not any(_has_monthly_series(table) for table in ctx.run.tables):
            raise WorkflowError("insufficient_chart_data", "至少需要两个有有效统计值的月份才能绘制时序曲线。已有结果仍可查看。")
    if isinstance(plan, MapPlan):
        return "已生成地图图层。" + "、".join(layer.title for layer in ctx.run.layers) + "。图层详情列出范围、数据和实际时段。"
    if plan.chart and ctx.run.layers:
        return "已加载地图图层，并生成统计图。可在对话里展开图表或下载原始统计值。"
    selected_zones = [value for value in outputs.values() if isinstance(value, zonal_sampling.SelectedZone)]
    comparisons = [outputs[step.id][0] for step in plan.steps if isinstance(step, CompareLabelsStep)]
    if len(comparisons) == 1 and not selected_zones:
        count = comparisons[0].audit["valid_pairs"]
        return (f"有 {count} 条记录同时具备可比较的参考和预测类别。混淆矩阵和各类精度见表格。" if count else
                "范围内没有可比较的参考和预测标签。请查看统计表中的缺失值和筛选计数。")
    if selected_zones:
        selected = selected_zones[-1]
        reply = f"共统计 {len(selected.statistics.zones)} 个分区，按指定规则选中「{selected.zone.name}」。"
        if any(isinstance(step, StratifiedSampleStep) for step in plan.steps):
            reply += "各地类的训练点、留出点实际数量和配额达成情况见统计表。"
        return reply
    return "分析已完成。结果包含本次使用的数据和参数，可在工作台查看或下载。"


def _has_monthly_series(table) -> bool:
    if table.headers[:3] != ["区域", "时段", "波段"]:
        return False
    observations = {}
    for region, month, band, *values in table.rows:
        if isinstance(month, str) and len(month) == 7 and "-" in month:
            for metric, value in enumerate(values):
                if isinstance(value, (int, float)) and isfinite(value):
                    observations.setdefault((region, band, metric), set()).add(month)
    return any(len(months) >= 2 for months in observations.values())
