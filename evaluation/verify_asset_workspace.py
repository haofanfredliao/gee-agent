"""Live acceptance of the asset, map inspection and chart reference flows."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json

import ee
from fastapi.testclient import TestClient

from backend.app.api.routes_workbench import workbench_store
from backend.app.core.config import GEE_PROJECT_ID
from backend.app.main import create_app
from backend.app.services.annual_evi import DISTRICT_ASSET
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import same_number, tile_xyz

BASE = "/api/workbench"


def checked(response):
    assert response.status_code < 300, response.text
    return response.json()


def main():
    app = create_app(include_lab2_compat=False)
    with TemporaryDirectory() as directory:
        store = WorkbenchStore(Path(directory) / "assets.sqlite")
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)

        def add(**request):
            return checked(client.post(BASE + "/assets", json=request))

        def get_asset(asset):
            return checked(client.get(f"{BASE}/assets/{asset['id']}"))

        def run(message, attached):
            accepted = checked(client.post(BASE + "/runs", json={
                "message": message, "asset_ids": [asset["id"] for asset in attached],
            }))
            result = checked(client.get(f"{BASE}/runs/{accepted['id']}"))
            print(result["status"], result["action"], result["reply"], flush=True)
            assert result["status"] == "complete", (result["reply"], result["steps"])
            return result

        def region(title, bounds):
            return add(ref="geometry", title=title, geometry={"type": "rectangle", "bounds": bounds})

        cloud = checked(client.get(BASE + "/gee-assets"))
        image_source = next((item for item in cloud["items"] if item["gee_id"].endswith("/dop11swb20190158")), None)
        assert image_source, (GEE_PROJECT_ID, cloud)
        source = add(ref="gee", gee_id=image_source["gee_id"])
        preview = get_asset(source)
        assert preview["origin"] == "project" and preview["bands"][:2] == ["b1", "b2"]
        west, south, east, north = preview["bounds"]
        image = ee.Image(source["gee_id"])
        sample = image.select(["b1", "b2"]).sample(ee.Geometry.Rectangle([west, south, east, north]),
                                                scale=10, numPixels=50, seed=42, geometries=True).first()
        lon, lat = ee.Feature(sample).geometry().coordinates().getInfo()
        layer = checked(client.get(preview["layer_url"]))
        x, y, z = tile_xyz(lon, lat, 14)
        tile = client.get(layer["tile_url"].format(x=x, y=y, z=z))
        assert tile.status_code == 200 and tile.content.startswith(b"\x89PNG") and len(tile.content) > 450
        details = checked(client.post(f"{BASE}/assets/{source['id']}/inspect", json={"lon": lon, "lat": lat}))
        assert all(details["values"].get(key) is not None for key in ("b1", "b2")), details
        aoi = region("影像内部框选区", [lon - .003, lat - .003, lon + .003, lat + .003])
        first = run("用已引用的原始影像和框选区，分别计算 b1、b2 的均值，20 米。给表和柱状图。", [source, aoi])
        assert first["analysis_plan"]["chart"] == "bar"
        table = first["tables"][-1]
        observed = {row[2]: row[3] for row in table["rows"]}
        direct = (ee.Image(source["gee_id"]).select(["b1", "b2"]).reduceRegion(
            ee.Reducer.mean(), ee.Geometry.Rectangle(aoi["geometry"]["bounds"], geodesic=False), 20,
            ee.Image(source["gee_id"]).select("b1").projection(), maxPixels=5_000_000).getInfo())
        for band, expected in direct.items():
            same_number(observed[band], expected)
        pinned = add(ref="run_table", run_id=first["id"], output_id=table["id"], title="影像分波段均值")
        assert get_asset(pinned)["table"]["rows"] == table["rows"]

        catalog = checked(client.get(BASE + "/catalog"))
        assert any(item["gee_id"] == "USGS/SRTMGL1_003" and item["url"] for item in catalog)
        dem = add(ref="gee", gee_id="USGS/SRTMGL1_003")
        vector = add(ref="gee", gee_id=DISTRICT_ASSET)
        assert get_asset(vector)["origin"] == "shared"
        second = run("用引用的公开 DEM 计算课程行政区矢量的完整合并边界和矩形选区内分别的平均海拔，250 米，给两行统计表。",
                     [dem, vector, aoi])
        table = second["tables"][-1]
        assert len(table["rows"]) == 2
        dem_image = ee.Image(dem["gee_id"])
        vector_expected = dem_image.reduceRegion(ee.Reducer.mean(), ee.FeatureCollection(DISTRICT_ASSET).geometry(1),
                                                  250, dem_image.projection(), maxPixels=25_000_000).getInfo()["elevation"]
        vector_row = next(row for row in table["rows"] if row[0] != aoi["title"])
        same_number(vector_row[3], vector_expected)
        chart = add(ref="chart", run_id=second["id"], output_id=table["id"], title="研究区海拔对比",
                    chart={"kind": "bar", "x": "区域", "y": "mean"})
        reopened = get_asset(chart)
        assert reopened["chart"]["y"] == "mean" and reopened["table"]["rows"] == table["rows"]
        third = run("打开引用图表的原始统计表，原样给出数据并用柱状图展示。", [chart])
        assert third["tables"][-1]["rows"] == table["rows"]
        print(json.dumps({"project_bands": preview["bands"], "point_values": details["values"], "local_statistics": observed,
                          "project_tile_bytes": len(tile.content), "exact_vector_mean": vector_row[3],
                          "chart_source_reused": True, "models": [first["model_calls"], second["model_calls"], third["model_calls"]]},
                         ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
