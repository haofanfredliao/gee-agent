"""Exercise two legacy task patterns with public data and independent references."""

from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

import ee
from fastapi.testclient import TestClient

from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.services.earth_engine import initialize_gee
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import reduction, region, same_number

API = "/api/workbench"
LIGHTS = "NOAA/VIIRS/DNB/MONTHLY_V1/VCMSLCFG"
LIGHTS_BOUNDS = [-87.73, 41.80, -87.58, 41.92]
LIGHT_WINDOWS = [("2021-01-01", "2021-04-01"), ("2022-01-01", "2022-04-01")]
OPTICAL = "COPERNICUS/S2_SR_HARMONIZED"
OPTICAL_BOUNDS = [-122.52, 37.72, -122.41, 37.79]
OPTICAL_WINDOW = ("2024-06-01", "2024-08-01")
QUERIES = {
    "two_windows": (f"用已引用的月度夜间灯光 {LIGHTS} 的 avg_rad 波段，计算 {LIGHTS_BOUNDS} 里两个时间窗的区域均值。"
                    "时间窗为 [2021-01-01, 2021-04-01) 和 [2022-01-01, 2022-04-01)，"
                    "分别对各窗先做月度影像时间均值，再按 500 米做区域均值。保留两个时段的原单位；给表和 CSV。"),
    "optical_source": (f"用 {OPTICAL}，在 {OPTICAL_BOUNDS} 内对 [2024-06-01, 2024-08-01) 的影像去云并做时间中位数合成。"
                       "保留 B4 和 B8 的合成反射率影像，同时给出两波段 20 米区域均值表。"),
    "reuse_index": ("只复用上一轮已经保存的 B4、B8 反射率合成影像。"
                    f"在同一范围 {OPTICAL_BOUNDS} 按 20 米计算 NDVI 区域均值，给表和 CSV。"),
    "reuse_implicit_scope": "只复用上一轮已经保存的 B4、B8 反射率合成影像，在同一区域按 20 米计算 NDVI 区域均值，给表和 CSV。",
}


def submit(client, key, **context):
    response = client.post(f"{API}/runs", json={"message": QUERIES[key], **context})
    response.raise_for_status()
    response = client.get(f"{API}/runs/{response.json()['id']}")
    response.raise_for_status()
    run = response.json()
    assert run["status"] == "complete", run
    print(key, run["status"], run["model_calls"], run["reply"], flush=True)
    for table in run["tables"]:
        exported = client.get(f"{API}/runs/{run['id']}/tables/{table['id']}.csv")
        assert exported.is_success and exported.content.startswith(b"\xef\xbb\xbf")
    return run


def observed_means(run):
    return {(row[1].replace(" ", ""), row[2]): row[3] for table in run["tables"] for row in table["rows"]}


def check_two_windows(client):
    response = client.post(f"{API}/assets", json={"ref": "gee", "gee_id": LIGHTS, "save": False})
    response.raise_for_status()
    run = submit(client, "two_windows", asset_ids=[response.json()["id"]])
    assert len([step for step in run["analysis_plan"]["steps"] if step["op"] == "asset_raster"]) == 2
    observations = observed_means(run)
    assert len(observations) == 2, observations
    for start, end in LIGHT_WINDOWS:
        collection = ee.ImageCollection(LIGHTS).filterBounds(region(LIGHTS_BOUNDS)).filterDate(start, end).select("avg_rad")
        expected = reduction(collection.mean(), ee.Reducer.mean(), LIGHTS_BOUNDS, 500, collection.first().projection())
        same_number(observations[(f"{start}/{end}", "avg_rad")], expected["avg_rad"], tolerance=1e-5)
    return observations


def check_reuse_index(client, followup="reuse_index"):
    first = submit(client, "optical_source")
    assert first["rasters"]
    second = submit(client, followup, parent_run_id=first["id"])
    operations = {step["op"] for step in second["analysis_plan"]["steps"]}
    assert operations == {"reuse_raster", "derive", "stats"}, operations
    source = ee.ImageCollection(OPTICAL).filterBounds(region(OPTICAL_BOUNDS)).filterDate(*OPTICAL_WINDOW)
    projection = source.first().select("B4").projection()

    def prepare(image):
        clear = image.select("SCL").remap([0, 1, 3, 8, 9, 10, 11], [0] * 7, 1)
        return image.select(["B4", "B8"]).multiply(0.0001).updateMask(clear)

    image = source.map(prepare).median()
    mean = reduction(image, ee.Reducer.mean(), OPTICAL_BOUNDS, 20, projection)
    period = "/".join(OPTICAL_WINDOW)
    for band in ("B4", "B8"):
        same_number(observed_means(first)[(period, band)], mean[band], tolerance=1e-5)
    nir, red = image.select("B8"), image.select("B4")
    total = nir.add(red)
    expected = nir.subtract(red).divide(total).updateMask(nir.gte(0).And(red.gte(0)).And(total.gt(0))).rename("NDVI")
    value = reduction(expected, ee.Reducer.mean(), OPTICAL_BOUNDS, 20, projection)["NDVI"]
    same_number(observed_means(second)[(period, "NDVI")], value, tolerance=1e-5)
    return value


def main():
    parser = ArgumentParser(description=__doc__)
    checks = {"two_windows": check_two_windows, "reuse_index": check_reuse_index}
    parser.add_argument("--case", action="append", choices=[*checks, "reuse_implicit_scope"],
                        help="reuse_implicit_scope is a diagnostic for a reproduced follow-up failure")
    args = parser.parse_args()
    initialize_gee()
    with TemporaryDirectory() as temporary:
        store = WorkbenchStore(Path(temporary) / "legacy-overlap.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        for key in args.case or checks:
            result = check_reuse_index(client, key) if key == "reuse_implicit_scope" else checks[key](client)
            print("PASS", key, result, flush=True)


if __name__ == "__main__":
    main()
