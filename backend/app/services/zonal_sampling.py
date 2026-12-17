"""Count categorical pixels by polygon and sample a selected region."""

from dataclasses import dataclass

import ee

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import Region, SelectZoneStep, StratifiedSampleStep, ZonalClassStatsStep
from backend.app.models.workspace_assets import AssetRecord
from backend.app.services import workspace_assets as assets
from backend.app.services.label_points import MAX_IMPORTED_POINTS, split_samples

MAX_ZONES = 100


@dataclass(frozen=True)
class Zone:
    key: str
    name: str
    class_count: int
    area_km2: float


@dataclass(frozen=True)
class ZonalStatistics:
    asset: AssetRecord
    zones: tuple[Zone, ...]
    classes: ee.Image
    dataset: str
    scale: float
    name_field: str | None


@dataclass(frozen=True)
class SelectedZone:
    statistics: ZonalStatistics
    zone: Zone
    region: Region
    geometry: ee.Geometry


def _polygons(asset: AssetRecord) -> ee.FeatureCollection:
    if asset.drawing:
        return ee.FeatureCollection([
            ee.Feature(assets.asset_geometry(asset, item.id), {"zone_key": item.id, "zone_name": item.name})
            for item in assets.drawing_features(asset, "polygon", "rectangle")
        ])
    if asset.ref != "gee" or asset.kind != "vector":
        raise WorkflowError("asset_region_required", "请选择包含多个面的矢量资产或绘图图层。")
    return ee.FeatureCollection(asset.gee_id)


def statistics(args: ZonalClassStatsStep, asset: AssetRecord, image: ee.Image, dataset: str) -> ZonalStatistics:
    polygons = _polygons(asset).limit(MAX_ZONES + 1)
    if asset.drawing:
        fields = []
        total = len(assets.drawing_features(asset, "polygon", "rectangle"))
    else:
        size = polygons.size()
        metadata = ee.Dictionary({"total": size,
                                  "fields": ee.Algorithms.If(size.gt(0), polygons.first().propertyNames(), [])}).getInfo()
        total, fields = metadata["total"], metadata["fields"]
    if not total:
        raise WorkflowError("no_zones", "引用的图层里没有可统计的面。")
    if total > MAX_ZONES:
        raise WorkflowError("too_many_zones", f"一次最多统计 {MAX_ZONES} 个面，请缩小要分析的矢量集合。")
    name_field = args.name_field
    if not asset.drawing:
        if name_field and name_field not in fields:
            raise WorkflowError("unknown_zone_field", f"矢量资产中找不到名称字段 {name_field}。")
        if not name_field:
            names = {key.casefold(): key for key in fields}
            name_field = next((key for label, key in sorted(names.items()) if label.startswith("name_") or
                               label.endswith("_name")), None)
            name_field = names.get("name") or names.get("label") or name_field
    for code in args.exclude_codes:
        image = image.updateMask(image.neq(code))
    band = image.rename("class_value")
    invalid = image.neq(image.toInt()).rename("fractional_flag")
    scale = args.scale or band.projection().nominalScale()

    def describe(feature):
        shape = feature.geometry()
        key = feature.get("zone_key") if asset.drawing else feature.get("system:index")
        label = feature.get("zone_name") if asset.drawing else feature.get(name_field) if name_field else key
        return ee.Feature(shape, {"key": key, "name": label,
                                  "shape": shape.type(), "area_km2": shape.area(1).divide(1_000_000)})

    features = polygons.map(describe)
    polygons_only = features.filter(ee.Filter.inList("shape", ["Polygon", "MultiPolygon"]))
    reducers = ee.Reducer.countDistinct().combine(ee.Reducer.max(), sharedInputs=True).setOutputs(["distinct", "maximum"])
    counted = band.addBands(invalid).reduceRegions(
        collection=polygons_only, reducer=reducers, scale=scale, crs=band.projection(),
        maxPixelsPerRegion=25_000_000, tileScale=4,
    ).map(lambda feature: ee.Feature(None, feature.toDictionary()))
    values = ee.Dictionary({"scale": scale, "rows": counted.toList(total)}).getInfo()
    if len(values["rows"]) != total:
        raise WorkflowError("polygon_zones_required", "分区统计要求矢量资产由面要素组成。")
    rows = [row["properties"] for row in values["rows"]]
    if any(row.get("fractional_flag_maximum") for row in rows):
        raise WorkflowError("integer_classes_required", "分类波段含有非整数像元，请选择离散类别波段。")
    if any(row.get("key") is None for row in rows) or len({row["key"] for row in rows}) != len(rows):
        raise WorkflowError("zone_ids_required", "矢量资产的面需要可区分的要素 ID。")
    zones = tuple(Zone(str(row["key"]), str(row.get("name") or row["key"]),
                       int(row.get("class_value_distinct") or 0), float(row["area_km2"])) for row in rows)
    return ZonalStatistics(asset, zones, image.toInt().rename("code"), dataset, float(values["scale"]), name_field)


def select(args: SelectZoneStep, stats: ZonalStatistics) -> SelectedZone:
    def sort_key(zone):
        scores = tuple(getattr(zone, rule.field) * (-1 if rule.direction == "desc" else 1) for rule in args.order_by)
        return (*scores, zone.key)

    eligible = [zone for zone in stats.zones if zone.class_count]
    if not eligible:
        raise WorkflowError("no_valid_pixels", "这些区域都没有与分类栅格重叠的有效像元。")
    zone = min(eligible, key=sort_key)
    asset = stats.asset
    if asset.drawing:
        region = Region(name=zone.name[:80], asset=asset.id, feature=zone.key)
        geometry = assets.asset_geometry(asset, zone.key)
    else:
        region = Region(name=zone.name[:80], asset=asset.id, cloud_feature=zone.key)
        geometry = ee.FeatureCollection(asset.gee_id).filter(ee.Filter.eq("system:index", zone.key)).geometry(1)
    return SelectedZone(stats, zone, region, geometry)


def sample(args: StratifiedSampleStep, selected: SelectedZone):
    stats = selected.statistics
    training, validation = args.training_per_class, args.validation_per_class
    count = selected.zone.class_count * (training + validation)
    if count > MAX_IMPORTED_POINTS:
        raise WorkflowError("points_too_large", f"一次最多生成 {MAX_IMPORTED_POINTS:,} 个点，请降低每类配额。")
    points = stats.classes.stratifiedSample(
        numPoints=training + validation, classBand="code", region=selected.geometry,
        scale=stats.scale, projection=stats.classes.projection(), seed=args.seed, geometries=True, tileScale=4,
    ).limit(MAX_IMPORTED_POINTS + 1).getInfo()["features"]
    if len(points) > MAX_IMPORTED_POINTS:
        raise WorkflowError("points_too_large", "采样结果超出交互式点集上限。")
    return split_samples(points, training, validation, args.seed)
