"""Earth Engine operations for the course sampling and validation exercises."""

from collections import defaultdict
from math import ceil
from random import Random

import ee
from pydantic import BaseModel

from backend.app.core.errors import WorkflowError
from backend.app.services.lab2 import DISTRICT_ASSET, LAND_USE_ASSET, initialize_gee

VALIDATION_ASSET = "projects/ee-hku-geog7310/assets/samples_LUMHK"


class DistrictRank(BaseModel):
    name: str
    class_count: int
    area_km2: float


class SampleCounts(BaseModel):
    code: int
    training: int
    validation: int


class ValidationResult(BaseModel):
    codes: list[int]
    matrix: list[list[int]]
    overall_accuracy: float
    kappa: float
    provided: int
    matched: int
    scale_m: float


def rank_districts() -> list[DistrictRank]:
    initialize_gee()
    districts = ee.FeatureCollection(DISTRICT_ASSET)
    land = ee.Image(LAND_USE_ASSET).select([0])
    ranked = land.reduceRegions(
        collection=districts, reducer=ee.Reducer.countDistinct().setOutputs(["class_count"]),
        scale=10, tileScale=4,
    ).map(lambda feature: ee.Feature(None, {
        "name": feature.get("NAME_EN"), "class_count": feature.get("class_count"),
        "area_km2": feature.geometry().area(1).divide(1_000_000),
    }))
    rows = [DistrictRank.model_validate(feature["properties"]) for feature in ranked.getInfo()["features"]]
    if not rows:
        raise WorkflowError("no_district_data", "课程数据中没有可用于排序的行政区。")
    return sorted(rows, key=lambda row: (-row.class_count, -row.area_km2, row.name))


def split_samples(features: list[dict], training: int, validation: int, seed: int) -> tuple[list[SampleCounts], dict]:
    by_code: dict[int, set[tuple[float, float]]] = defaultdict(set)
    for feature in features:
        by_code[int(feature["properties"]["code"])].add(tuple(feature["geometry"]["coordinates"]))

    rng = Random(seed)
    counts, points = [], []
    for code, coordinates in sorted(by_code.items()):
        group = sorted(coordinates)
        rng.shuffle(group)
        take = group[:training + validation]
        train_count = ceil(len(take) * training / (training + validation))
        counts.append(SampleCounts(code=code, training=train_count, validation=len(take) - train_count))
        for index, point in enumerate(take):
            points.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": list(point)},
                           "properties": {"code": code, "split": "training" if index < train_count else "validation"}})
    if not counts:
        raise WorkflowError("no_samples", "选中的行政区没有可抽取的土地利用像元。")
    return counts, {"type": "FeatureCollection", "features": points}


def sample_district(district: str, training: int, validation: int, seed: int) -> tuple[list[SampleCounts], dict]:
    initialize_gee()
    boundary = ee.FeatureCollection(DISTRICT_ASSET).filter(ee.Filter.eq("NAME_EN", district))
    land = ee.Image(LAND_USE_ASSET).select([0]).rename("code").toInt()
    features = land.stratifiedSample(
        numPoints=training + validation, classBand="code", region=boundary.geometry(),
        scale=10, seed=seed, geometries=True, tileScale=4,
    ).getInfo()["features"]
    return split_samples(features, training, validation, seed)


def validate_course_samples() -> ValidationResult:
    initialize_gee()
    supplied = ee.FeatureCollection(VALIDATION_ASSET)
    has_prediction = supplied.filter(ee.Filter.notNull(["pred"]))
    reference = ee.Image(LAND_USE_ASSET).select([0]).rename("actual")
    scale = reference.projection().nominalScale()
    joined = reference.sampleRegions(collection=has_prediction, properties=["pred"], scale=scale, tileScale=4)
    counts = ee.Dictionary({"provided": supplied.size(), "matched": joined.size(),
                            "with_predictions": has_prediction.size(), "scale_m": scale}).getInfo()
    if not counts["with_predictions"]:
        raise WorkflowError("prediction_field_missing", "课程验证样本缺少可用的 pred 字段。")
    if not counts["matched"]:
        raise WorkflowError("no_validation_overlap", "课程验证样本和参考图没有可比像元。")

    # The asset uses mixed numeric types for the same integral class code.
    normalized = joined.map(lambda point: point.set({"actual": ee.Number(point.get("actual")).toInt(),
                                                      "pred": ee.Number(point.get("pred")).toInt()}))
    codes = normalized.aggregate_array("actual").cat(normalized.aggregate_array("pred")).distinct().sort()
    matrix = normalized.errorMatrix(actual="actual", predicted="pred", order=codes)
    values = ee.Dictionary({"codes": codes, "matrix": matrix.array(), "overall_accuracy": matrix.accuracy(),
                            "kappa": matrix.kappa()}).getInfo()
    result = ValidationResult(**values, provided=counts["provided"], matched=counts["matched"], scale_m=counts["scale_m"])
    if len(set(result.codes)) != len(result.codes) or sum(map(sum, result.matrix)) != result.matched:
        raise WorkflowError("validation_matrix_inconsistent", "混淆矩阵的类别或样本数与有效数据不一致。", 502)
    return result
