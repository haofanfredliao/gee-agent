"""Run the Lab 2 workbench against Earth Engine and compare the course outputs."""

import argparse
import csv
import json
import math
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import ee
from fastapi.testclient import TestClient
from PIL import Image

from backend.app.api.routes_lab2 import lab2_store
from backend.app.main import app
from backend.app.services.lab2 import Lab2Store, initialize_gee

COURSE_CLOUD = {"count": 193, "min_cloud": 0.003556, "max_cloud": 19.800411}
COURSE_EVI = dict(zip(
    [1, 2, 3, 11, 21, 22, 23, 31, 32, 41, 42, 51, 52, 53, 54, 61, 62, 71, 72, 73, 74, 81, 83, 91, 92],
    [.125700838, .090862443, .197459843, .127890249, .127144998, .07863215,
     .152808523, .205836705, .306656481, .167538531, .139643491, .363943745,
     .241959363, .267919392, .286614038, .363013198, .179311022, .49538385,
     .453695303, .352422888, .469106119, .177783115, .256000831, .049029351, .16270089],
))
SPEC = {"year": 2021, "max_scene_cloud": 20}


def checked(response, name):
    if not response.is_success:
        raise RuntimeError(f"{name}: HTTP {response.status_code}: {response.text[:500]}")
    return response


def current_course_evi(district_name="Yuen Long District") -> dict[int, float]:
    """Calculate the original Q3 independently from the workbench implementation."""
    initialize_gee()
    districts = ee.FeatureCollection("projects/ee-hku-geog7310/assets/Hong_Kong_District_Boundary")
    district = districts.filter(ee.Filter.eq("NAME_EN", district_name))
    land_use = ee.Image("projects/ee-hku-geog7310/assets/LUM_end2021_mode")
    scenes = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(districts)
              .filterDate("2021-01-01", "2022-01-01").filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 20)))

    def mask_clouds(image):
        qa = image.select("QA60")
        clear = qa.bitwiseAnd(1 << 10).eq(0).And(qa.bitwiseAnd(1 << 11).eq(0))
        return image.updateMask(clear).divide(10000).copyProperties(image, ["system:time_start"])

    def add_evi(image):
        evi = image.expression("2.5 * ((NIR - RED) / (NIR + 6 * RED - 7.5 * BLUE + 1))", {
            "NIR": image.select("B8"), "RED": image.select("B4"), "BLUE": image.select("B2"),
        }).rename("EVI")
        return image.addBands(evi)

    mosaic = scenes.map(mask_clouds).map(add_evi).select("EVI").median().clip(districts)
    land_use = land_use.updateMask(land_use.gt(0)).rename("LandUse")
    grouped = mosaic.select("EVI").addBands(land_use).reduceRegion(
        reducer=ee.Reducer.mean().group(groupField=1, groupName="LU_Code"),
        geometry=district.geometry(), scale=10, maxPixels=10_000_000_000,
    ).getInfo()
    return {int(group["LU_Code"]): group["mean"] for group in grouped["groups"]}


def compare_evi(actual: dict[int, float], reference: dict[int, float], tolerance: float) -> dict:
    deviations = {code: abs(actual[code] - reference[code]) for code in actual.keys() & reference.keys()}
    return {
        "match": actual.keys() == reference.keys() and max(deviations.values(), default=0) <= tolerance,
        "missing_codes": sorted(reference.keys() - actual.keys()),
        "extra_codes": sorted(actual.keys() - reference.keys()),
        "largest_absolute_evi_errors": sorted(deviations.items(), key=lambda pair: (-pair[1], pair[0]))[:5],
    }


def verify(client: TestClient, *, use_agent: bool, tolerance: float, require_historical: bool) -> bool:
    start = perf_counter()
    districts = checked(client.get("/api/lab2/districts"), "District boundaries").json()["features"]
    names = [feature["properties"]["NAME_EN"] for feature in districts]
    yuen_long = next(name for name in names if name.casefold().startswith("yuen long"))
    another = next(name for name in names if name != yuen_long)

    def action(name, path, body, prompt, product_id=None, district=None):
        t0 = perf_counter()
        if use_agent:
            answer = checked(client.post("/api/lab2/agent", json={"message": prompt, "product_id": product_id,
                                                               "district": district}), name).json()
            print(f"{name}: action={answer['action']}, tokens={answer['total_tokens']}, seconds={perf_counter() - t0:.2f}", flush=True)
            return answer
        result = checked(client.post(path, json=body), name).json()
        print(f"{name}: seconds={perf_counter() - t0:.2f}", flush=True)
        return result

    q1 = action("Q1", "/api/lab2/scenes", SPEC, "筛选香港2021年Sentinel-2影像，场景云量低于20%，报告景数和云量最大最小值。")
    q1 = q1["scenes"] if use_agent else q1
    q1_matches = q1["count"] == COURSE_CLOUD["count"] and all(
        math.isclose(q1[field], COURSE_CLOUD[field], abs_tol=1e-6) for field in ("min_cloud", "max_cloud")
    )
    print("Q1 actual:", q1, "matches historical:", q1_matches, flush=True)

    q2 = action("Q2", "/api/lab2/products", SPEC, "生成香港2021年年度EVI，场景云量低于20%。")
    product = q2["product"] if use_agent else q2
    product_path = f"/api/lab2/products/{product['id']}"
    assert product["scenes"] == q1 and len(product["scene_ids"]) == q1["count"]
    layer = checked(client.get(product_path + "/layer"), "Q2 map").json()["tile_url"]
    zoom, lat, lon = 10, 22.444, 114.04
    x = int((lon + 180) / 360 * 2**zoom)
    y = int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * 2**zoom)
    data = checked(client.get(layer.format(z=zoom, x=x, y=y)), "Q2 tile").content
    with Image.open(BytesIO(data)) as tile:
        assert tile.format == "PNG" and tile.convert("RGBA").getchannel("A").getextrema()[1] > 0
    print("Q2 product and visible tile:", product["id"], flush=True)

    path = product_path + "/districts"
    q3 = action("Q3", path, {"district": yuen_long}, "用当前年度EVI，统计刚选的区各类土地利用的平均EVI。", product["id"], yuen_long)
    result = q3["result"] if use_agent else q3
    actual = {row["code"]: row["mean_evi"] for row in result["rows"]}
    historical = compare_evi(actual, COURSE_EVI, tolerance)
    print(json.dumps({"q3_district": result["district"], "historical_submission": historical}, ensure_ascii=False), flush=True)

    repeat = action("Follow-up", path, {"district": another}, "換成我現在選的區，保持上一輪的影像和方法。", product["id"], another)
    other_result = repeat["result"] if use_agent else repeat
    assert other_result["product_id"] == result["product_id"] == product["id"]
    assert other_result["id"] != result["id"]
    with TestClient(app) as reconnected:
        saved = checked(reconnected.get(path), "Restore district results").json()
        assert {record["id"] for record in saved} == {result["id"], other_result["id"]}
        exported = checked(reconnected.get(f"/api/lab2/results/{result['id']}/csv"), "CSV").content
    rows = list(csv.DictReader(exported.decode("utf-8-sig").splitlines()))
    assert len(rows) == len(actual) and {row["evi_product_id"] for row in rows} == {product["id"]}
    print(f"Saved results and CSV: OK ({result['district']}, {other_result['district']}).", flush=True)

    print("Q3: running the independent course calculation on the current Earth Engine catalog.", flush=True)
    current = current_course_evi()
    live = compare_evi(actual, current, tolerance)
    print(json.dumps({"current_course_script": live, "reference_vs_historical": compare_evi(current, COURSE_EVI, tolerance),
                      "class_count": len(actual), "woodland_evi": actual.get(71)}, ensure_ascii=False), flush=True)
    accepted = q1_matches and live["match"] and (historical["match"] or not require_historical)
    print(f"Lab 2 {'PASS' if accepted else 'FAIL'}. Total seconds: {perf_counter() - start:.2f}", flush=True)
    return accepted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", action="store_true", help="Run the workflow through paid DeepSeek tool calls")
    parser.add_argument("--evi-tolerance", type=float, default=0.0001, help="Absolute tolerance for EVI comparisons")
    parser.add_argument("--require-historical", action="store_true", help="Also require Q3 values to match the originally submitted table")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="lab2-live-") as folder:
        app.dependency_overrides[lab2_store] = lambda: Lab2Store(Path(folder) / "verification.sqlite3")
        try:
            with TestClient(app) as client:
                return 0 if verify(client, use_agent=args.agent, tolerance=args.evi_tolerance,
                                   require_historical=args.require_historical) else 1
        except (RuntimeError, ee.EEException) as exc:
            print(exc, file=sys.stderr)
            return 1
        finally:
            app.dependency_overrides.pop(lab2_store, None)


if __name__ == "__main__":
    raise SystemExit(main())
