"""Run independent public-data checks against the finalized workbench."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
import json
import math

import ee
from fastapi.testclient import TestClient

from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.services.earth_engine import initialize_gee
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import region, same_number
from evaluation.verify_migration import check_tile

LABELS = "GOOGLE/EE/DEMOS/demo_landcover_labels"
COVER = "ESA/WorldCover/v200"
DEM = "USGS/SRTMGL1_003"


def run(client, store, text, parent=None):
    accepted = client.post("/api/workbench/runs", json={"message": text, "parent_run_id": parent})
    accepted.raise_for_status()
    result = store.get(accepted.json()["id"])
    print(result.status, result.action, result.error_code, result.reply, flush=True)
    if result.status != "complete":
        print(result.model_dump(include={"analysis_plan", "steps"}), flush=True)
    return result


def check_regions(client, store, rng):
    west, south = round(2.2 + rng.random() / 13, 5), round(48.79 + rng.random() / 13, 5)
    bounds = [west, south, round(west + 0.034, 5), round(south + 0.024, 5)]
    result = run(client, store,
                 f"Summarize average SRTM elevation and valid pixel count for each ESA WorldCover 2021 Map class "
                 f"in the WGS84 rectangle {bounds}. Use 30 m on the WorldCover projection and provide a table.")
    assert result.status == "complete", result.reply
    assert any(step.op == "group_stats" for step in result.analysis_plan.steps)
    table = next(table for table in result.tables if table.title == "按地类分组统计")
    csv = client.get(f"/api/workbench/runs/{result.id}/tables/{table.id}.csv")
    csv.raise_for_status()
    geometry = region(bounds)
    tiles = ee.ImageCollection(COVER).filterBounds(geometry)
    grid = ee.Image(tiles.first()).select("Map").projection()
    labels = tiles.mosaic().select("Map")
    dem = ee.Image(DEM).select("elevation")
    options = {"geometry": geometry, "scale": 30, "crs": grid, "maxPixels": 10_000_000}
    reference_keys = labels.reduceRegion(ee.Reducer.frequencyHistogram(), **options).getInfo()["Map"]
    expected = ee.Dictionary({
        code: {
            "count": dem.updateMask(labels.eq(int(code))).reduceRegion(ee.Reducer.count(), **options).get("elevation"),
            "mean": dem.updateMask(labels.eq(int(code))).reduceRegion(ee.Reducer.mean(), **options).get("elevation"),
        }
        for code in reference_keys
    }).getInfo()
    observed = {str(row[2]): (row[4], row[5]) for row in table.rows}
    assert observed.keys() == expected.keys(), (observed.keys(), expected.keys())
    for code, stats in expected.items():
        assert observed[code][1] == stats["count"], (code, observed[code], stats)
        same_number(observed[code][0], stats["mean"])
    return {"bbox": bounds, "classes": len(expected), "csv_bytes": len(csv.content)}


def check_rf(client, store, rng):
    seed = rng.randrange(30, 100)
    bounds = [-122.655, 37.60, -122.025, 37.89]
    imported = run(client, store, f"Save the label points from Earth Engine asset {LABELS}, using landcover "
                   f"as the label field. In {bounds}, set aside 30% of each class deterministically with seed {seed}. "
                   "The source label year is unknown. For now just import and show the points.")
    assert imported.status == "complete"
    artifact = store.get_points(imported.id)
    assert artifact.label_source == LABELS and artifact.label_year is None
    independent = ee.FeatureCollection(LABELS).aggregate_histogram("landcover").getInfo()
    actual = {}
    for point in artifact.data["features"]:
        key = str(point["properties"]["code"])
        actual[key] = actual.get(key, 0) + 1
    assert actual == independent, (actual, independent)
    result = run(client, store, "Use those same saved labels and splits for a 35-tree Random Forest with seed 17. "
                 "Classify the imported rectangle with Landsat 8 C2 L2 from 2021-03-01 to 2021-07-01, cloud-masked "
                 "median of SR_B2 through SR_B7 at 30 m. Give the classified layer and validation matrix, and use "
                 "40 held-out points per class as the evidence requirement.", imported.id)
    assert result.status == "complete" and result.sample_run_id == imported.id, (
        result.sample_run_id, imported.id, result.analysis_plan, result.reply,
    )
    quality = result.quality
    assert quality.status == "insufficient_evidence" and quality.thresholds == {"min_validation_per_class": 40}, quality
    assert quality.label_source == LABELS and quality.label_year is None
    matrix = next(table for table in result.tables if table.title == "随机森林混淆矩阵")
    assert {code.code for code in quality.class_support} == {int(key) for key in independent}
    total = sum(sum(row[1:]) for row in matrix.rows)
    assert total == sum(row.held_out for row in quality.class_support) and total > 0
    accuracy = sum(row[index + 1] for index, row in enumerate(matrix.rows)) / total
    assert math.isclose(accuracy, quality.overall_accuracy)
    layer = next(layer for layer in result.layers if layer.kind == "raster")
    tile_size = check_tile(client, layer.url, -122.4, 37.75)
    return {"imported_points": len(artifact.data["features"]), "evaluated_points": total, "label_split_seed": seed,
            "quality": quality.status, "accuracy": accuracy, "tile_bytes": tile_size}


def check_bad_label(client, store):
    rejected = run(client, store, f"尝试导入 {LABELS}，以 DOES_NOT_EXIST 为标签字段，保留原字段名，有错误直接报告。")
    assert rejected.status == "failed" and rejected.error_code == "invalid_label_field"
    return "pass"


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--bad-label-only", action="store_true")
    args = parser.parse_args()
    initialize_gee()
    rng = Random(args.seed)
    paths = ("backend/app/agents/workbench.py", "backend/app/models/analysis_plan.py",
             "backend/app/services/analysis_engine.py")
    version = sha256(b"".join(Path(path).read_bytes() for path in paths)).hexdigest()
    print("Runtime digest", version, "seed", args.seed, flush=True)
    with TemporaryDirectory() as temporary:
        store = WorkbenchStore(Path(temporary) / "independent.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        if args.bad_label_only:
            result = {"invalid_label_field": check_bad_label(client, store)}
        else:
            result = {"grouped": check_regions(client, store, rng), "label_workflow": check_rf(client, store, rng)}
            result["label_workflow"]["invalid_label_field"] = check_bad_label(client, store)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
