"""Live cross-sensor event acceptance using frozen prompts and independent imagery checks."""

from argparse import ArgumentParser
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import ee
from fastapi.testclient import TestClient
from PIL import Image

from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.models.workbench import PointsArtifact, WorkbenchRun
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import tile_xyz

ORIGINAL = ("帮我选一个MOD14A1.061数据值大而连续的时间位置，然后加载同位置同时间时间段的landsat数据到地图上，"
            "我来对比modis暗示着火时候的真实影像是什么样的")
PROMPTS = {
    "original": ORIGINAL,
    "dry_period": ("在 [-70.31, -24.22, -69.58, -23.59] 和 2025-01-01 到 2025-01-27 之间，"
                   "用 UCSB-CHG/CHIRPS/DAILY 找一个降水较低且连续至少三天的位置，"
                   "然后把同地点、观测期间的一景 Sentinel-2 地表反射率真彩色影像加载到地图上。"),
    "surface_temperature": ("在 [-112.4, 33.1, -111.7, 33.75] 和 2025-06-01 到 2025-06-25 之间，"
                            "用 MODIS/061/MOD11A1 找一处至少连续三天白天地表温度较高的像元。"
                            "按产品的必选质量标记，只使用白天地表温度为 good quality 的观测。"
                            "把同位置、同三天内的 COPERNICUS/S2_SR_HARMONIZED 真彩色单景加载到地图。"),
    "no_scene": ("在 [-70.31, -24.22, -69.58, -23.59] 和 2005-01-01 到 2005-01-20 之间，"
                 "用 UCSB-CHG/CHIRPS/DAILY 找一个降水较低且连续至少三天的位置，"
                 "用那个位置和日期严格查询 COPERNICUS/S2_SR_HARMONIZED 同期对照影像并加载到地图。"
                 "如果当时没有这颗传感器的影像，明确报告没有同期景。"),
}
API = "/api/workbench"
DISPLAY_FOLLOWUP = "为什么你上图的landsat影像不像是真彩色，是不是应该调整一下？"
SIGNALS = {
    "MODIS/061/MOD14A1": ("MaxFRP", .1, ("FireMask", 4, {7, 8, 9})),
    "MODIS/061/MOD11A1": ("LST_Day_1km", .02, ("QC_Day", 2, {0})),
    "UCSB-CHG/CHIRPS/DAILY": ("precipitation", 1, None),
}


def verified(client, run):
    comparison, event = run["layers"]
    assert comparison["focus"] and comparison["visible"] and not event["visible"]
    evidence = comparison["metadata"]["event_match"]
    visualization = comparison["metadata"]["visualization"]
    assert comparison["metadata"]["bands"] == visualization["bands"] and len(visualization["bands"]) == 3
    assert "palette" not in visualization
    lon, lat = evidence["coordinates"]
    west, south, east, north = comparison["bounds"]
    assert west < lon < east and south < lat < north, evidence
    days = [date.fromisoformat(day) for day in evidence["observed"]]
    actual = date.fromisoformat(evidence["acquired"][:10])
    assert days[0] <= actual < days[-1] + timedelta(days=evidence["scope"]["cadence_days"]), evidence
    assert len(days) >= 3 and all((b - a).days == 1 for a, b in zip(days, days[1:])), evidence
    image = ee.Image(evidence["scene"])
    probe = ee.Geometry.Point([lon, lat])
    assert image.geometry().intersects(probe, 30).getInfo()
    assert date.fromisoformat(image.date().format("yyyy-MM-dd").getInfo()) == actual
    band, factor, quality_info = SIGNALS[evidence["source"]]
    assert evidence["metric"] == band
    bands = [band]
    if quality_info:
        quality_band, width, accepted = quality_info
        method = next(step["parameters"] for step in run["steps"] if step["status"] == "complete" and "masks" in step["parameters"])
        quality = next(mask for mask in method["masks"] if mask["band"] == quality_band and mask["offset"] == 0)
        assert (quality["encoding"], quality["width"], quality["mode"]) == ("bits", width, "keep")
        assert set(quality["values"]) <= accepted, quality
        bands.append(quality_band)
    collection = ee.ImageCollection(evidence["source"]).select(bands)
    projection = ee.Image(collection.first()).select(band).projection()
    for day, expected in zip(days, evidence["values"]):
        observed = (collection.filterDate(str(day), str(day + timedelta(days=1)))
                    .mosaic().reduceRegion(ee.Reducer.first(), probe, scale=projection.nominalScale(),
                                           crs=projection).getInfo())
        assert abs(float(observed[band]) * factor - expected) < .05, (day, expected, observed)
        if quality_info:
            assert (int(observed[quality_band]) & ((1 << width) - 1)) in quality["values"], (day, observed, quality)
    endpoint = client.get(comparison["url"])
    assert endpoint.is_success, endpoint.text
    tile_url = endpoint.json()["tile_url"]
    x, y, z = tile_xyz(lon, lat, 12)
    tiles = [client.get(tile_url.format(x=x+i, y=y+j, z=z)) for i, j in ((0, 0), (-1, 0), (0, -1))]
    assert any(tile.is_success and Image.open(BytesIO(tile.content)).convert("RGBA").getchannel("A").getbbox()
               for tile in tiles)
    return evidence


def verify_display_followup(client, previous, store):
    source = previous["layers"][0]
    original = store.get_raster(previous["id"], source["url"].rsplit("/", 1)[-1])

    def follow(message):
        response = client.post(API + "/runs", json={"message": message, "parent_run_id": previous["id"]})
        response.raise_for_status()
        run = client.get(API + "/runs/" + response.json()["id"]).json()
        assert (run["status"], run["action"], run["event_request"]) == ("complete", "raster_display", None), run
        return run

    def revised_layer(run, bands):
        revised, = run["layers"]
        assert revised["replaces"] == source["url"]
        assert revised["metadata"]["event_match"] == source["metadata"]["event_match"]
        assert revised["bounds"] == source["bounds"]
        record = store.get_raster(run["id"], revised["url"].rsplit("/", 1)[-1])
        assert record.regions == original.regions and record.parts[0].label == original.parts[0].label
        assert revised["metadata"]["scene_style"]["masks"] == source["metadata"]["scene_style"]["masks"]
        assert record.visualization["bands"] == bands and "palette" not in record.visualization

    review = follow(DISPLAY_FOLLOWUP)
    if review["layers"]:
        revised_layer(review, ["SR_B4", "SR_B3", "SR_B2"])
    else:
        assert all(band in review["reply"] for band in ["SR_B4", "SR_B3", "SR_B2"]), review["reply"]
    print("display_review", review["model_calls"], review["reply"], flush=True)
    adjusted = follow("把刚才的 Landsat 图层改成近红外伪彩色，RGB 按 SR_B5、SR_B4、SR_B3 排列，保持原影像和范围。")
    revised_layer(adjusted, ["SR_B5", "SR_B4", "SR_B3"])
    print("display_adjustment", adjusted["model_calls"], adjusted["reply"], flush=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=PROMPTS)
    parser.add_argument("--check-display", action="store_true", help="Follow the original task with a same-scene true-color edit")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        store = WorkbenchStore(Path(directory) / "events.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        fixture_id = "a" * 32
        store.save(WorkbenchRun(id=fixture_id, message="An unrelated sampling task", selected_district="Tuen Mun District",
                                created_at="2025-10-01T00:00:00Z", status="complete"))
        store.save_points(PointsArtifact(id=fixture_id, data={"type": "FeatureCollection", "features": []}))
        for name in (args.case or PROMPTS):
            response = client.post(API + "/runs", json={"message": PROMPTS[name], "viewport": [114.03, 22.35, 114.16, 22.42]})
            response.raise_for_status()
            run = client.get(API + "/runs/" + response.json()["id"]).json()
            print(name, run["status"], run["action"], run["error_code"], run["reply"],
                  {key: run[key] for key in ("model_calls", "model_seconds", "execution_seconds", "total_tokens")}, flush=True)
            if name == "no_scene":
                assert run["action"] == "find_event_and_show" and run["error_code"] == "event_no_matching_scene" and not run["layers"], run
                partial = run["steps"][-1]["parameters"]
                assert partial["tolerance_days"] == 0 and len(partial["coordinates"]) == 2 and len(partial["observations"]) >= 3
                continue
            assert run["status"] == "complete" and run["action"] == "find_event_and_show", run
            assert run["event_request"]["scope"] == ("delegated" if name == "original" else "region")
            evidence = verified(client, run)
            print(name, evidence, run["model_calls"], flush=True)
            if name == "original" and args.check_display:
                verify_display_followup(client, run, store)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
