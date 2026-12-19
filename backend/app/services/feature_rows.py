"""Point-wise raster extraction and categorical comparisons for analysis plans."""

from collections import Counter
from dataclasses import dataclass, replace
import json

import ee

from backend.app.core.errors import WorkflowError
from backend.app.services import workspace_assets as assets

MAX_PREVIEW_ROWS = 1000
MAX_CLASSES = 64
CLASS_TYPES = ["String", "Number", "Integer", "Long", "Float", "Double", "Short", "Byte"]


@dataclass(frozen=True)
class FeatureRows:
    collection: ee.FeatureCollection
    before_scope: ee.Number
    sources: tuple[str, ...]
    spatial: bool = True
    scale: float | None = None
    added_fields: tuple[str, ...] = ()


def read_rows(store, asset, saved_samples, split, scope) -> FeatureRows:
    spatial = True
    if saved_samples is not None:
        collection = ee.FeatureCollection(saved_samples.data)
        sources = (asset.title if asset else f"会话样本 {saved_samples.id}",)
    elif asset and asset.ref == "gee" and asset.kind == "vector":
        collection = ee.FeatureCollection(asset.gee_id)
        sources = (asset.gee_id,)
    elif asset and asset.ref in {"run_table", "chart"}:
        table = assets.task_table(store, asset.run_id, asset.output_id)
        if len(table.headers) != len(set(table.headers)):
            raise WorkflowError("duplicate_columns", "表格存在重名列，请选择字段名唯一的表。")
        collection = ee.FeatureCollection([
            ee.Feature(None, {name: value for name, value in zip(table.headers, row) if value is not None})
            for row in table.rows
        ])
        sources = (asset.title, *table.sources)
        spatial = False
    elif asset and (asset.drawing or asset.geometry and asset.geometry.type == "point"):
        if asset.drawing:
            points = assets.drawing_features(asset, "point")
            if not points:
                raise WorkflowError("feature_points_required", "选择一个包含点要素的绘图图层。")
            features = [ee.Feature(assets.asset_geometry(asset, point.id), {"name": point.name}).set("system:index", point.id)
                        for point in points]
        else:
            features = [ee.Feature(assets.asset_geometry(asset), {"name": asset.title}).set("system:index", asset.id)]
        collection = ee.FeatureCollection(features)
        sources = (asset.title,)
    else:
        raise WorkflowError("feature_rows_required", "请引用要读取的点集、矢量表或工作区表格。")
    if split:
        if saved_samples is None:
            raise WorkflowError("sample_split_required", "请选择具有训练或留出划分的已保存点集。")
        collection = collection.filter(ee.Filter.eq("split", split))
        sources = (*sources, "训练集" if split == "training" else "留出集")
    before_scope = collection.size()
    if scope is not None:
        if not spatial:
            raise WorkflowError("feature_geometry_required", "表格没有空间几何，无法按绘制范围筛选。")
        collection = collection.filterBounds(scope)
    return FeatureRows(collection, before_scope, sources, spatial)


def extract_values(rows: FeatureRows, image, projection, mappings, scale, dataset: str) -> FeatureRows:
    if not rows.spatial:
        raise WorkflowError("feature_points_required", "按点读取栅格需要带点几何的资产。")
    fields = [field for _, field in mappings]

    def geometry_type(feature):
        geom = feature.geometry()
        kind = ee.Algorithms.If(ee.Algorithms.IsEqual(geom, None), "", geom.type())
        return ee.Feature(None, {"kind": kind})

    checks = ee.Dictionary({
        "non_points": rows.collection.map(geometry_type).filter(ee.Filter.neq("kind", "Point")).limit(1).size(),
        "collision": rows.collection.filter(ee.Filter.Or(*[ee.Filter.notNull([field]) for field in fields])).limit(1).size(),
        "scale": scale if scale is not None else projection.nominalScale(),
    }).getInfo()
    if checks["non_points"]:
        raise WorkflowError("feature_points_required", "逐点读取只接受单点要素。请选择点集，或明确选择绘图中的点。")
    if checks["collision"]:
        raise WorkflowError("raster_field_exists", "栅格输出列和已有字段重名，请指定新列名。")
    # Repeated source bands may legitimately populate different output columns.
    selected = ee.Image.cat([image.select(band).rename(field) for band, field in mappings])
    reducer = ee.Reducer.first().setOutputs(fields[:1])
    for field in fields[1:]:
        reducer = reducer.combine(ee.Reducer.first().setOutputs([field]), sharedInputs=False)
    enriched = selected.reduceRegions(collection=rows.collection, reducer=reducer,
                                      crs=projection, scale=scale, tileScale=4, maxPixelsPerRegion=16)
    return replace(rows, collection=enriched, scale=checks["scale"],
                   added_fields=tuple(dict.fromkeys([*rows.added_fields, *fields])),
                   sources=(*rows.sources, dataset, f"采样尺度 {checks['scale']:g} m"))


def value_preview(rows: FeatureRows):
    columns = list(rows.added_fields)

    def preview(feature):
        return ee.Feature(None, {"point_id": feature.get("system:index"),
                                 "location": feature.geometry().coordinates(),
                                 "values": feature.toDictionary(columns)})

    result = ee.Dictionary({
        "total": rows.collection.size(),
        "rows": rows.collection.limit(MAX_PREVIEW_ROWS).map(preview).toList(MAX_PREVIEW_ROWS),
    }).getInfo()
    values = [[item["point_id"], *item["location"], *[item["values"].get(key) for key in columns]]
              for feature in result["rows"] for item in [feature["properties"]]]
    return ["点位 ID", "经度", "纬度", *columns], values, result["total"]


def compare_labels(rows: FeatureRows, reference: str, prediction: str):
    predicted = rows.collection.filter(ee.Filter.notNull([prediction]))
    paired = predicted.filter(ee.Filter.notNull([reference]))

    def encode(feature):
        observed, inferred = feature.get(reference), feature.get(prediction)
        return ee.Feature(None, {
            "reference": observed, "prediction": inferred,
            "reference_type": ee.Algorithms.ObjectType(observed), "prediction_type": ee.Algorithms.ObjectType(inferred),
        })

    valid = paired.map(encode).filter(ee.Filter.And(
        ee.Filter.inList("reference_type", CLASS_TYPES), ee.Filter.inList("prediction_type", CLASS_TYPES),
        ee.Filter.neq("reference", ""), ee.Filter.neq("prediction", ""),
    ))
    too_many = valid.distinct(["reference"]).limit(MAX_CLASSES + 1).size().gt(MAX_CLASSES).Or(
        valid.distinct(["prediction"]).limit(MAX_CLASSES + 1).size().gt(MAX_CLASSES))
    # Aggregate only the counts of category pairs. Keep source rows in Earth Engine.
    pairs = valid.map(lambda feature: ee.Feature(None, {"pair": ee.String.encodeJSON(
        ee.List([feature.get("reference"), feature.get("prediction")]))}))
    result = ee.Dictionary({
        "provided": rows.before_scope, "in_scope": rows.collection.size(), "with_prediction": predicted.size(),
        "paired": paired.size(), "valid": valid.size(), "too_many": too_many,
        "pairs": ee.Algorithms.If(too_many, ee.Dictionary({}), pairs.aggregate_histogram("pair")),
    }).getInfo()
    if result["too_many"]:
        raise WorkflowError("too_many_categories", f"类别比较最多支持 {MAX_CLASSES} 个类别。请核对所选字段是否为分类标签。")
    return result


def confusion(result):
    counts = Counter()
    for key, count in result["pairs"].items():
        counts[tuple(json.loads(key))] += count
    labels = sorted({label for pair in counts for label in pair},
                    key=lambda label: (isinstance(label, str), label))
    if len(labels) > MAX_CLASSES:
        raise WorkflowError("too_many_categories", f"类别比较最多支持 {MAX_CLASSES} 个类别。")
    matrix = [[counts.get((actual, predicted), 0) for predicted in labels] for actual in labels]
    totals = list(map(sum, matrix))
    predicted_totals = list(map(sum, zip(*matrix)))
    matched = result["valid"]
    if sum(totals) != matched:
        raise WorkflowError("validation_matrix_inconsistent", "混淆矩阵计数与有效配对数不一致。", 502)
    correct = [row[index] for index, row in enumerate(matrix)]
    accuracy = sum(correct) / matched if matched else None
    chance_numerator = sum(actual * predicted for actual, predicted in zip(totals, predicted_totals))
    denominator = matched * matched - chance_numerator
    kappa = (sum(correct) * matched - chance_numerator) / denominator if denominator else None
    by_class = [[label, hit / actual if actual else None, hit / predicted if predicted else None, actual, predicted]
                for label, hit, actual, predicted in zip(labels, correct, totals, predicted_totals)]
    return labels, matrix, accuracy, kappa, by_class
