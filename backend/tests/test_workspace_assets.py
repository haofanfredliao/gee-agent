"""Asset lineage, geometry and chart contracts with compatibility routes disabled."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.agents import workbench
from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.models.analysis_plan import AnalysisPlan, RasterSummary
from backend.app.models.workbench import TaskTable, WorkbenchRequest
from backend.app.services.analysis_engine import execute_plan
from backend.app.services import analysis_engine
from backend.app.services.workbench_store import WorkbenchStore


class AssetWorkspaceTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkbenchStore(Path(temporary.name) / "workbench.sqlite")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: self.store
        self.client = TestClient(app)

    def add(self, **kwargs):
        response = self.client.post("/api/workbench/assets", json=kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_carto_configuration_is_optional_and_encodes_the_browser_key(self):
        with patch.dict("os.environ", {"WORKBENCH_CARTO_BASEMAP_KEY": ""}):
            self.assertIsNone(self.client.get("/api/workbench/workspace").json()["carto_basemap_url"])
        with patch.dict("os.environ", {"WORKBENCH_CARTO_BASEMAP_KEY": "demo+key"}):
            response = self.client.get("/api/workbench/workspace")
        self.assertTrue(response.json()["carto_basemap_url"].endswith("?key=demo%2Bkey"))
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_unsaved_geometry_is_reusable_but_stays_out_of_library(self):
        request = {"ref": "geometry", "geometry": {"type": "rectangle", "bounds": [-1, 50, -.99, 50.02]}}
        draft = self.add(**request, save=False)
        self.assertEqual(self.client.get("/api/workbench/assets").json(), [])
        pinned = self.add(**request, title="West site")
        self.assertEqual(draft["id"], pinned["id"])
        response = self.client.patch(f'/api/workbench/assets/{pinned["id"]}', json={"saved": False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/workbench/assets").json(), [])
        self.assertEqual(self.client.get(f'/api/workbench/assets/{pinned["id"]}/reference').json()["geometry"]["bounds"],
                         [-1, 50, -.99, 50.02])

    def test_mixed_drawing_stats_use_individual_areas_and_keep_the_submitted_revision(self):
        shapes = [
            {"type": "point", "coordinates": [2, 48]},
            {"type": "line", "vertices": [[2, 48], [2.1, 48.1]], "geodesic": True},
            {"type": "polygon", "vertices": [[2, 48], [2.1, 48], [2.1, 48.1]], "geodesic": True},
            {"type": "rectangle", "bounds": [2, 48, 2.1, 48.1]},
        ]
        drawing = {"layer_id": "a" * 32, "revision": "b" * 32, "features": [
            {"id": str(index) * 32, "name": shape["type"], "geometry": shape}
            for index, shape in enumerate(shapes, start=1)
        ]}
        old = self.add(ref="drawing", title="Survey sketch", drawing=drawing, save=False)
        snapshot = self.client.get(f'/api/workbench/assets/{old["id"]}').json()
        self.assertEqual([item["geometry"]["type"] for item in snapshot["geojson"]["features"]],
                         ["Point", "LineString", "Polygon", "Polygon"])
        drawing["revision"] = "c" * 32
        drawing["features"][2]["geometry"]["vertices"][-1] = [2.2, 48.1]
        edited = self.add(ref="drawing", title="Survey sketch", drawing=drawing)
        self.assertNotEqual(old["id"], edited["id"])
        self.assertEqual(self.client.get(f'/api/workbench/assets/{old["id"]}/reference').json()["drawing"]["revision"], "b" * 32)
        plan = AnalysisPlan.model_validate({"steps": [
            {"id": "dem", "op": "raster", "dataset": "srtm", "bands": ["elevation"]},
            {"id": "stats", "op": "stats", "raster": "dem", "bands": ["elevation"], "metrics": ["mean"], "scale": 90},
        ]})
        new = workbench.new_run(WorkbenchRequest(message="Mean elevation for each area", asset_ids=[old["id"]]), self.store)
        raster = analysis_engine.Raster("srtm", ("elevation",), (), (("静态", None),), None)
        with (
            patch.object(analysis_engine, "initialize_gee"),
            patch.object(analysis_engine, "_raster", return_value=raster),
            patch.object(analysis_engine, "_record") as record,
            patch.object(self.store, "save_raster"),
            patch.object(analysis_engine, "_statistics", return_value=analysis_engine.TableData("Results", [], [], [])) as statistics,
        ):
            record.return_value.visualization = None
            record.return_value.summary.return_value = RasterSummary(
                id="dem", title="Elevation", dataset="srtm", bands=["elevation"], periods=["静态"], regions=[])
            execute_plan(workbench.RunContext(new, self.store), plan, None, None, None)
        self.assertEqual([region.feature for region in statistics.call_args.args[2]], ["3" * 32, "4" * 32])
        self.assertEqual([(source.title, source.revision) for source in new.steps[-1].inputs],
                         [("polygon", "b" * 32), ("rectangle", "b" * 32)])

    def test_saved_chart_references_original_table_and_dispatch_reuses_it(self):
        origin = workbench.new_run(WorkbenchRequest(message="Annual data"), self.store)
        table = TaskTable(id="table-1", title="Annual result", headers=["Year", "Mean"],
                          rows=[[2021, 0.4], [2022, None], [2023, 0.7]], sources=["Input raster"])
        origin.tables.append(table)
        self.store.save(origin)
        self.assertEqual(self.client.get("/api/workbench/runs").json()[0]["outputs"][0]["output_id"], "table-1")
        chart = self.add(ref="chart", run_id=origin.id, output_id=table.id, chart={"kind": "line", "x": "Year", "y": "Mean"})
        self.assertEqual(self.client.get(f'/api/workbench/assets/{chart["id"]}').json()["table"]["rows"], table.rows)
        plan = AnalysisPlan.model_validate({"steps": [{"id": "source", "op": "asset_table", "asset": chart["id"]}], "chart": "line"})
        new = workbench.new_run(WorkbenchRequest(message="Use this chart", asset_ids=[chart["id"]]), self.store)
        with patch("backend.app.services.analysis_engine.initialize_gee"):
            execute_plan(workbench.RunContext(new, self.store), plan, None, None, None)
        self.assertEqual(new.tables[0].rows, table.rows)
