"""Evaluate natural-language tasks against independent Earth Engine references."""

from argparse import ArgumentParser
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import perf_counter
import json
import math

import ee
from fastapi.testclient import TestClient

from backend.app.agents.workbench import execute_run, new_run
from backend.app.api.routes_workbench import workbench_store
from backend.app.main import app
from backend.app.models.workbench import PointsArtifact, WorkbenchRequest, WorkbenchRun
from evaluation.legacy_recipe_ranking import retrieve_recipes
from backend.app.services.earth_engine import initialize_gee
from backend.app.services.workbench_store import WorkbenchStore

HOLDOUT = Path(__file__).with_name("workbench_holdout.json")
EXPECTED_SHA = "37a52f89ba3cfffa8ae2ebcdd239c16760526fd42a22d86263837c0d9009523c"
EXPECTED_RETRIEVAL = {
    "terrain_slope": "04_srtm_elevation_slope_stats.txt",
    "terrain_extremes": "04_srtm_elevation_slope_stats.txt",
    "annual_ndvi": "10_modis_ndvi_time_series_summary.txt",
    "ndwi": "02_landsat8_ndwi_water_mask_summary.txt",
    "rf_alternate": "few_shot_validation_error_matrix.txt",
}


def load_cases():
    raw = HOLDOUT.read_bytes()
    assert sha256(raw).hexdigest() == EXPECTED_SHA, "The frozen holdout has changed"
    return json.loads(raw)


def save_alternate_points(store):
    original = WorkbenchStore()
    source = original.latest_sample_run()
    if not source:
        raise RuntimeError("The alternate RF fixture requires an existing Lab 3 sample artifact")
    buckets = defaultdict(list)
    for feature in original.get_points(source.id).data["features"]:
        props = feature["properties"]
        buckets[(props["code"], props["split"])].append(feature)
    candidates = sorted(code for (code, split), points in buckets.items()
                        if split == "training" and len(points) >= 40 and len(buckets[(code, "validation")]) >= 20)
    if len(candidates) < 4:
        raise RuntimeError("Lab 3 artifact does not have four classes with enough samples")
    changed_codes = dict(zip(candidates[:4], (101, 203, 407, 811)))
    features = []
    for old_code, new_code in changed_codes.items():
        for split, count in (("training", 40), ("validation", 20)):
            for point in buckets[(old_code, split)][-count:]:
                features.append({**point, "properties": {**point["properties"], "code": new_code}})
    run = WorkbenchRun(id="f" * 32, message="已保存一组有标签的训练和验证点。",
                       status="complete", created_at=source.created_at, selected_district=source.selected_district,
                       sample_run_id="f" * 32)
    store.save(run)
    store.save_points(PointsArtifact(id=run.id, data={"type": "FeatureCollection", "features": features}))
    return run.id


def region(bbox):
    return ee.Geometry.Rectangle(bbox, geodesic=False)


def reduction(image, reducer, bbox, scale, crs=None):
    return image.reduceRegion(reducer=reducer, geometry=region(bbox), scale=scale, crs=crs,
                              maxPixels=25_000_000, tileScale=4).getInfo()


def same_number(observed, expected, tolerance=1e-6):
    assert observed is not None and expected is not None, (observed, expected)
    assert math.isclose(observed, expected, abs_tol=tolerance, rel_tol=tolerance), (observed, expected)


def validate_raster(run, case):
    table = next(table for table in run.tables if table.title == "区域统计")
    spec = case["reference"]
    scale = spec["scale"]
    if case["check"] == "terrain_slope":
        elev = ee.Image("USGS/SRTMGL1_003")
        reference = reduction(ee.Terrain.slope(elev), ee.Reducer.mean(), spec["bbox"], scale)["slope"]
        assert len(table.rows) == 1
        same_number(table.rows[0][3], reference)
    elif case["check"] == "terrain_extremes":
        elev = ee.Image("USGS/SRTMGL1_003")
        assert len(table.rows) == len(spec["regions"])
        for name, bbox in spec["regions"].items():
            expected = reduction(elev, ee.Reducer.minMax(), bbox, scale)
            row = next(row for row in table.rows if row[0] == name)
            for metric in ("min", "max"):
                same_number(row[table.headers.index(metric)], expected[f"elevation_{metric}"])
    elif case["check"] == "annual_ndvi":
        collection = ee.ImageCollection("MODIS/061/MOD13Q1").select("NDVI")
        projection = ee.Image(collection.first()).projection()
        assert len(table.rows) == 4
        for name, bbox in spec["regions"].items():
            for year in spec["years"]:
                images = collection.filterDate(f"{year}-01-01", f"{year + 1}-01-01").filterBounds(region(bbox))
                physical = images.mean().multiply(0.0001)
                expected = reduction(physical, ee.Reducer.mean(), bbox, scale, projection)["NDVI"]
                row = next(row for row in table.rows if row[:2] == [name, str(year)])
                same_number(row[3], expected)
    elif case["check"] == "ndwi":
        from datetime import date
        spec = case["reference"]
        images = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(region(spec["bbox"]))
                  .filterDate(date(2023, 1, 1).isoformat(), date(2023, 7, 1).isoformat()))
        projection = ee.Image(images.first()).select("B3").projection()

        def clear(image):
            scl = image.select("SCL")
            mask = scl.neq(0).And(scl.neq(1)).And(scl.neq(3)).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10)).And(scl.neq(11))
            return image.select(["B3", "B8"]).updateMask(mask)

        composite = images.map(clear).median()
        green, nir = composite.select("B3"), composite.select("B8")
        total = green.add(nir)
        ndwi = green.subtract(nir).divide(total).updateMask(green.gte(0).And(nir.gte(0)).And(total.gt(0))).rename("NDWI")
        expected = reduction(ndwi, ee.Reducer.mean(), spec["bbox"], scale, projection)["NDWI"]
        assert len(table.rows) == 1
        same_number(table.rows[0][3], expected)
    return table.id


def validate_rf(run, client):
    matrix = next(table for table in run.tables if table.title == "随机森林混淆矩阵")
    summary = next(table for table in run.tables if table.title == "留出样本评估")
    counts = dict(summary.rows)
    assert set(map(int, matrix.headers[1:])) == {101, 203, 407, 811}
    assert counts["输入训练点"] == 160 and counts["输入留出点"] == 80
    assert counts["有效训练点"] <= 160 and 0 < counts["参与评估的留出点"] <= 80
    values = [row[1:] for row in matrix.rows]
    total = sum(map(sum, values))
    assert total == counts["参与评估的留出点"]
    oa = sum(row[i] for i, row in enumerate(values)) / total
    chance = sum(sum(row) * sum(other[i] for other in values) for i, row in enumerate(values)) / total**2
    same_number(counts["总体精度"], oa)
    same_number(counts["Kappa"], (oa - chance) / (1 - chance))
    assert any("LANDSAT/LC08" in source for source in summary.sources)
    assert any("40 棵树，seed 13" in source for source in summary.sources)
    layer = next(layer for layer in run.layers if layer.kind == "raster")
    assert {int(code) for code in layer.legend} == {101, 203, 407, 811}
    metadata = client.get(layer.url)
    metadata.raise_for_status()
    x, y, z = tile_xyz(113.98, 22.39, 11)
    tile = client.get(metadata.json()["tile_url"].format(z=z, x=x, y=y))
    tile.raise_for_status()
    assert tile.content.startswith(b"\x89PNG")
    assert len(tile.content) > 450, "Expected a tile with classification pixels"
    return matrix.id


def tile_xyz(lon, lat, z):
    radians = math.radians(lat)
    n = 2**z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(radians)) / math.pi) / 2 * n), z


def execute_case(case, store, client, parent_id=None):
    started = perf_counter()
    request = WorkbenchRequest(message=case["message"], parent_run_id=parent_id)
    run = new_run(request, store)
    execute_run(run, store)
    actual = {"id": case["id"], "status": run.status, "action": run.action, "error_code": run.error_code,
              "elapsed_s": round(perf_counter() - started, 2), "tokens": run.total_tokens,
              "model_s": run.model_seconds, "execution_s": run.execution_seconds, "usage": run.model_usage,
              "calls": run.model_calls, "retrieved_cases": run.retrieved_cases}
    try:
        check = case["check"]
        if check == "clarify_region":
            region_terms = ("区域", "范围", "坐标", "边界", "选区", "位置", "地名", "多边形", "bbox",
                            "region", "location", "extent", "bounding box", "coordinates", "polygon")
            assert run.status == "needs_input" and (
                run.error_code == "region_required"
                or run.action == "clarify" and any(term in run.reply.casefold() for term in region_terms)
            ), run.reply
            assert not (run.tables or run.rasters or run.layers)
        elif check in {"bad_band", "empty_collection"}:
            assert run.status == "failed" and run.error_code == {"bad_band": "unsupported_band", "empty_collection": "no_scenes"}[check]
            assert not run.tables
        else:
            assert run.status == "complete", run.reply
            table_id = validate_rf(run, client) if check == "rf_alternate" else validate_raster(run, case)
            csv = client.get(f"/api/workbench/runs/{run.id}/tables/{table_id}.csv")
            csv.raise_for_status()
            assert len(csv.content) > 40
        actual["passed"] = True
    except (AssertionError, KeyError, StopIteration) as exc:
        actual.update(passed=False, failure=str(exc), reply=run.reply)
        actual["plan"] = run.analysis_plan.model_dump(mode="json") if run.analysis_plan else None
        actual["steps"] = [step.model_dump() for step in run.steps]
        actual["tables"] = [table.model_dump() for table in run.tables]
    print(actual["id"], "PASS" if actual["passed"] else "FAIL", run.action, run.status, run.error_code,
          actual["elapsed_s"], run.total_tokens, flush=True)
    return actual, run


def posthoc_cases(seed, store, client):
    """Exercise a new region and a follow-up generated after the implementation."""
    rng = Random(seed)
    west = round(-121.53 + rng.uniform(0, 0.03), 5)
    south = round(47.39 + rng.uniform(0, 0.03), 5)
    bbox = [west, south, round(west + 0.027, 5), round(south + 0.021, 5)]
    first, run = execute_case({
        "id": "posthoc-source", "message": f"I'm checking a site in the Cascades. What are the lower and upper elevations on SRTM DEM at 30 m? Use the parcel {bbox}, call it 'site'.",
        "check": "terrain_extremes", "reference": {"regions": {"site": bbox}, "scale": 30},
    }, store, client)
    followup, continued = execute_case({
        "id": "posthoc-reuse", "message": "Now take the saved elevation raster for that same site and report only average slope in degrees at 30 m. Reuse the saved raster from the previous result.",
        "check": "terrain_slope", "reference": {"bbox": bbox, "scale": 30},
    }, store, client, run.id)
    ops = {step.op for step in continued.analysis_plan.steps} if continued.analysis_plan else set()
    if "reuse_raster" not in ops or "raster" in ops:
        followup.update(passed=False, failure=f"Expected reuse_raster and no new raster load, got {sorted(ops)}")
    return [first, followup]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", default=[], help="Run only these case IDs")
    parser.add_argument("--output", type=Path, help="Write structured results")
    parser.add_argument("--posthoc", type=int, metavar="SEED", help="Run a new two-turn regional task rather than the frozen prompt set")
    args = parser.parse_args()
    cases = [case for case in load_cases() if not args.case or case["id"] in args.case]
    if not cases:
        parser.error("No matching cases")
    initialize_gee()
    with TemporaryDirectory() as tmp:
        store = WorkbenchStore(Path(tmp) / "holdout.sqlite3")
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        if args.posthoc is not None:
            results = posthoc_cases(args.posthoc, store, client)
            cases = []
        else:
            parent = save_alternate_points(store) if any(case.get("fixture") for case in cases) else None
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(lambda case: execute_case(case, store, client, parent if case.get("fixture") else None)[0], cases))
    retrieval = []
    for case in cases:
        if expected := EXPECTED_RETRIEVAL.get(case["check"]):
            text = [item.source for item in retrieve_recipes(case["message"], goal_weight=0)]
            intent = [item.source for item in retrieve_recipes(case["message"])]
            retrieval.append({"id": case["id"], "keyword_top_2": expected in text, "intent_top_2": expected in intent})
    if args.output:
        args.output.write_text(json.dumps({"cases": results, "retrieval": retrieval}, ensure_ascii=False, indent=2))
    print("Passed", sum(row["passed"] for row in results), "/", len(results), "retrieval", retrieval)
    return int(not all(row["passed"] for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
