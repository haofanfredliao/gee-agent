"""Verify the modern workbench with Lab 2 compatibility routes unmounted."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import csv
import io
import json
import sqlite3

from fastapi.testclient import TestClient

from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.models.workbench import WorkbenchRun
from backend.app.services import lab2
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import same_number, tile_xyz
from scripts.verify_lab2 import current_course_evi


def copied_product(source, store):
    with sqlite3.connect(f"file:{source.path}?mode=ro", uri=True) as db:
        row = db.execute("""SELECT payload FROM lab2_records WHERE kind = 'AnnualEviProduct'
            AND json_extract(payload, '$.recipe') = ? AND json_extract(payload, '$.spec.max_scene_cloud') = 20 LIMIT 1""",
                         (lab2.RECIPE,)).fetchone()
    if row is None:
        raise RuntimeError("A saved Lab 2 annual EVI is needed for compatibility QA")
    product = lab2.AnnualEviProduct.model_validate_json(row[0])
    lab2.Lab2Store(store.path).put(product)
    return product.id


def check_tile(client, layer_url, lon, lat):
    layer = client.get(layer_url)
    layer.raise_for_status()
    x, y, z = tile_xyz(lon, lat, 10)
    tile = client.get(layer.json()["tile_url"].format(z=z, x=x, y=y))
    tile.raise_for_status()
    assert tile.content.startswith(b"\x89PNG") and len(tile.content) > 450
    return len(tile.content)


def main():
    source = WorkbenchStore()
    with TemporaryDirectory() as tmp:
        store = WorkbenchStore(Path(tmp) / "migration.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        old_id = copied_product(source, store)
        with sqlite3.connect(f"file:{source.path}?mode=ro", uri=True) as db:
            row = db.execute("""SELECT payload FROM workbench_runs WHERE payload LIKE ? AND payload LIKE ? LIMIT 1""",
                             (f'%{old_id}%', '%/api/lab2/products/%')).fetchone()
        if row:
            old = WorkbenchRun.model_validate_json(row[0])
            store.save(old)
            layers = client.get(f"/api/workbench/runs/{old.id}").json()["layers"]
            old_layer = next(layer for layer in layers if old_id in layer["url"])
            assert old_layer["url"].startswith("/api/workbench/evi/")
            if old.tables:
                saved = old.tables[-1]
                old_csv = client.get(f"/api/workbench/runs/{old.id}/tables/{saved.id}.csv")
                old_csv.raise_for_status()
                assert next(csv.reader(io.StringIO(old_csv.content.decode("utf-8-sig")))) == saved.headers
        else:
            old_layer = {"url": f"/api/workbench/evi/{old_id}/layer"}
        assert client.get("/api/lab2/districts").status_code == 404
        regions = client.get("/api/workbench/regions/hong-kong")
        regions.raise_for_status()
        assert len(regions.json()["features"]) >= 18
        old_bytes = check_tile(client, old_layer["url"], 114.03, 22.44)
        start = perf_counter()
        submitted = client.post("/api/workbench/runs", json={
            "message": "沿用已有的 2021 年年度 EVI，按 2021 香港土地利用地类统计元朗和南区的平均 EVI 和有效像元数，10 米，给两区对照表。",
            "product_id": old_id,
        })
        submitted.raise_for_status()
        run = store.get(submitted.json()["id"])
        print(run.status, run.action, run.reply, run.error_code, [s.model_dump() for s in run.steps], flush=True)
        assert run.status == "complete" and run.action == "execute_analysis_plan"
        assert run.product_id == old_id
        assert {step.op for step in run.analysis_plan.steps} == {"annual_evi", "raster", "group_stats"}
        table = next(table for table in run.tables if table.title == "按地类分组统计")
        csv_response = client.get(f"/api/workbench/runs/{run.id}/tables/{table.id}.csv")
        csv_response.raise_for_status()
        csv_rows = list(csv.reader(io.StringIO(csv_response.content.decode("utf-8-sig"))))
        assert len(csv_rows) == len(table.rows) + 1
        assert {area.district for area in run.resolved_regions} == {"Yuen Long District", "Southern District"}
        differences = []
        for area in run.resolved_regions:
            rows = [row for row in table.rows if row[0] == area.name]
            actual = {row[2]: row[4] for row in rows}
            independent = current_course_evi(area.district)
            assert actual and actual.keys() == independent.keys(), area.district
            if area.district == "Yuen Long District":
                assert len(actual) == 25
            for code, value in actual.items():
                same_number(value, independent[code], tolerance=1e-10)
                differences.append(abs(value - independent[code]))
            assert all(row[5] > 0 for row in rows)
        print(json.dumps({"compat_routes": False, "legacy_history_read": bool(row), "old_tile_bytes": old_bytes,
                          "new_csv_rows": len(csv_rows) - 1, "course_class_count": 25,
                          "max_evi_error": max(differences),
                          "wall_s": round(perf_counter() - start, 2), "model_usage": run.model_usage},
                         ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
