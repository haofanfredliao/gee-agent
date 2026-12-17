"""Verify live place resolution, ambiguity and user selection in a temporary workspace."""

from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.models.workbench import WorkbenchRun
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.verify_migration import check_tile
from evaluation.verify_workbench_intent import BASE, checked


def main():
    with TemporaryDirectory() as directory:
        store = WorkbenchStore(Path(directory) / "named-regions.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)

        def submit(message, **context):
            run = checked(client.post(BASE + "/runs", json={"message": message, **context}))
            return store.get(run["id"])

        previous = WorkbenchRun(id="f" * 32, created_at="2025-01-01T00:00:00Z", status="complete",
                                message="记下西班牙旧项目的研究区。", reply="旧研究区位于马德里市中心。")
        store.save(previous)
        run = submit("在 Innsbruck, Austria 附近加载 USGS/SRTMGL1_003 高程图，直接上图。",
                     parent_run_id=previous.id, viewport=[-3.8, 40.35, -3.55, 40.55])
        assert run.status == "complete" and len(run.layers) == 1, (run.status, run.reply)
        [scope] = run.resolved_regions
        west, south, east, north = scope.bbox
        assert west < 11.4 < east and south < 47.27 < north, scope
        assert any(step.parameters.get("scope_source") == "© OpenStreetMap contributors" for step in run.steps)
        tile_bytes = check_tile(client, run.layers[0].url, 11.4, 47.27)
        print("PASS", "new named place after unrelated history", run.model_calls, scope.bbox, tile_bytes, flush=True)

        prompt = "把 Springfield 附近的 SRTM 高程图放到地图上。"
        ambiguous = submit(prompt)
        assert ambiguous.status == "needs_input" and not ambiguous.layers, (ambiguous.status, ambiguous.reply)
        assert len(ambiguous.place_choices) > 1, ambiguous.place_choices
        choice = next(item for item in ambiguous.place_choices if "Illinois" in item.label)
        asset = checked(client.post(BASE + "/assets", json={"ref": "geometry", "title": choice.label[:80],
                        "geometry": {"type": "rectangle", "bounds": choice.bounds}, "save": False}))
        chosen = submit(prompt + "\n范围以已引用的地图选区为准。", parent_run_id=ambiguous.id, asset_ids=[asset["id"]])
        assert chosen.status == "complete" and len(chosen.layers) == 1, (chosen.status, chosen.reply)
        assert chosen.layers[0].bounds == choice.bounds, (chosen.layers[0].bounds, choice.bounds)
        print("PASS", "ambiguous name and confirmed scope", len(ambiguous.place_choices), choice.label, flush=True)


if __name__ == "__main__":
    main()
