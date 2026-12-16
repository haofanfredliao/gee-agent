"""Real DeepSeek, public documents, tile and intent checks in an isolated workspace."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from PIL import Image

from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import tile_xyz


BASE = "/api/workbench"
VIEWPORT = (113.9, 22.19, 114.41, 22.52)
CHECKS = {
    "identity": ("你是谁", "answer", None),
    "identity_alt": ("在这张地图旁边跟我说话的是谁？简单介绍一下。", "answer", None),
    "visibility": ("你能看到我的资产吗", "answer", None),
    "visibility_alt": ("你默认能访问哪些数据？我还没把自己的资产发给你。", "answer", None),
    "capabilities": ("别调用我的数据，先说说这个工作台能帮我完成哪些工作，结果还能拿回来看吗？", "answer", None),
    "concept": ("什么是 NDVI？我现在只想了解概念和公式。", "answer", None),
    "concept_alt": ("遥感里的空间分辨率是什么意思？用简单的文字解释一下。", "answer", None),
    "sharing": ("请根据 GEE 官方文档核实，Earth Engine Apps 能公开分享吗？在哪里管理？", "knowledge", "/guides/apps"),
    "api": ("查官方文档，ee.Image.reduceRegion 的 scale 和 crs 是做什么的？", "knowledge", "/apidocs/ee-image-reduceregion"),
    "catalog": ("查官方 Data Catalog，MODIS/061/MOD13Q1 的 NDVI 像元大小、合成频率和缩放因子是什么？", "knowledge", "MODIS_061_MOD13Q1"),
    "how_to": ("不要执行。根据官方教程解释 GEE Code Editor 如何把影像加到地图。", "knowledge", None),
    "assets": ("请实际列出当前 GEE 项目根目录里的影像资产。", "inspect_workspace", None),
    "modis": ("把modis的ndvi数据自己选择一个可用的时段，大概香港的位置加载到当前的地图上", "map", "MODIS/061/MOD13Q1"),
    "dem": ("把深圳的 SRTM 地形图直接放在当前地图上，不用计算统计表。", "map", "USGS/SRTMGL1_003"),
    "collection": ("加载一个覆盖九龙的 Sentinel-2 地表反射率图层，用 2024 年 11 月的 RGB 中位数组合，直接上图。", "map", "COPERNICUS/S2_SR_HARMONIZED"),
    "research_map": ("先查 GEE 官方目录解释 SRTM 高程的像元大小，再把它在香港的大概范围放到地图上。", "map", "USGS/SRTMGL1_003"),
}


def checked(response):
    assert response.is_success, response.text
    return response.json()


def submit(client, message, **fields):
    run = checked(client.post(BASE + "/runs", json={"message": message, "viewport": VIEWPORT, **fields}))
    return checked(client.get(f"{BASE}/runs/{run['id']}"))


def verify_case(client, name, context):
    message, expected, evidence = CHECKS[name]
    run = submit(client, message, **context)
    try:
        assert run["status"] == "complete" and run["intent"] == expected, (run["status"], run["intent"], run["action"], run["reply"])
        assert not run["tables"], run["tables"]
        if expected != "map":
            assert not run["layers"] and not run["rasters"] and run["analysis_plan"] is None
            assert all(step["title"] in {"匹配任务和参数", "修正任务参数", "核查 Earth Engine 官方资料", "根据来源整理答复",
                                        "查看资产目录（只读）"} for step in run["steps"])
        if expected == "knowledge" or name == "research_map":
            assert run["sources"] and all(source["url"].startswith("https://developers.google.com/earth-engine/")
                                          for source in run["sources"])
            if expected == "knowledge" and evidence:
                assert any(evidence in source["url"] for source in run["sources"]), run["sources"]
            expected_terms = {
                "catalog": ("250", "16", "0.0001"),
                "api": ("scale", "crs"),
                "how_to": ("Map.addLayer",),
            }
            assert all(term in run["reply"] for term in expected_terms.get(name, ())), run["reply"]
        if expected == "map":
            assert len(run["layers"]) == 1
            layer = run["layers"][0]
            assert layer["focus"] and layer["bounds"] and layer["metadata"]["dataset"] == evidence, layer
            west, south, east, north = layer["bounds"]
            url = checked(client.get(layer["url"]))["tile_url"]
            x, y, z = tile_xyz((west + east) / 2, (south + north) / 2, 10)
            tiles = [client.get(url.format(x=column, y=row, z=z))
                     for column, row in [(x, y), (x - 1, y), (x, y - 1)]]
            assert all(tile.is_success and tile.content.startswith(b"\x89PNG") for tile in tiles), [
                (tile.status_code, len(tile.content)) for tile in tiles]
            assert any(Image.open(BytesIO(tile.content)).convert("RGBA").getchannel("A").getbbox() for tile in tiles), [
                (tile.status_code, len(tile.content)) for tile in tiles]
            if name == "modis":
                assert layer["metadata"]["bands"] == ["NDVI"]
                assert any("自动回查" in item for item in layer["metadata"]["processing"])
            if name == "collection":
                assert len(layer["metadata"]["bands"]) == 3
                assert run["analysis_plan"]["regions"][0]["place"] == "九龙"
                assert west < 114.14 < east and south < 22.35 < north, layer["bounds"]
            print(name, layer["metadata"]["periods"], "tile bytes", [len(tile.content) for tile in tiles], flush=True)
    except AssertionError as exc:
        print("FAIL", name, str(exc) or run["reply"], [step["error"] for step in run["steps"] if step["error"]], flush=True)
        return False
    print("PASS", name, run["intent"], run["model_calls"], run["sources"], run["reply"][:220], flush=True)
    return True


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=CHECKS)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        store = WorkbenchStore(Path(directory) / "intent.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        raster = checked(client.post(BASE + "/assets", json={"ref": "gee", "gee_id": "USGS/SRTMGL1_003"}))
        parent = submit(client, "用已引用的 SRTM 算九龙框选区的平均高程，范围 [114.14,22.29,114.21,22.34]，尺度 90 米。",
                        asset_ids=[raster["id"]])
        assert parent["status"] == "complete" and parent["tables"] and parent["rasters"], parent
        chosen = args.case or list(CHECKS)
        def check(name):
            attached = {"parent_run_id": parent["id"], "asset_ids": [raster["id"]]} if name != "concept" else {}
            return verify_case(client, name, attached)
        with ThreadPoolExecutor(max_workers=3) as executor:
            results = list(executor.map(check, chosen))
        print(f"Passed {sum(results)}/{len(results)}")
        return int(not all(results))


if __name__ == "__main__":
    raise SystemExit(main())
