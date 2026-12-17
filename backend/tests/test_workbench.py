"""Contract tests for the one-dispatch, multi-step workbench."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app.agents import workbench
from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.models.analysis_plan import AnalysisPlan
from backend.app.models.workbench import PointsArtifact, TaskLayer, WorkbenchRun
from backend.app.services import analysis_engine, lab3
from backend.app.services.workbench_store import WorkbenchStore


class WorkbenchTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkbenchStore(Path(temporary.name) / "test.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: self.store
        self.client = TestClient(app)

    def execute(self, message, **context):
        accepted = self.client.post("/api/workbench/runs", json={"message": message, **context})
        self.assertEqual(accepted.status_code, 202, accepted.text)
        return self.client.get(f'/api/workbench/runs/{accepted.json()["id"]}').json()

    def test_workbench_grouped_export_with_compatibility_routes_unmounted(self):
        plan = AnalysisPlan.model_validate({
            "regions": [{"name": "Region", "bbox": [-122.4, 37.7, -122.39, 37.71]}],
            "steps": [
                {"id": "height", "op": "raster", "dataset": "srtm", "bands": ["elevation"]},
                {"id": "cover", "op": "raster", "dataset": "worldcover", "bands": ["Map"]},
                {"id": "summary", "op": "group_stats", "raster": "height", "categories": "cover",
                 "band": "elevation", "class_band": "Map", "scale": 30},
            ],
        })
        table = analysis_engine.TableData("Test group", ["code", "mean"], [[30, 7.5]], ["WorldCover"])
        def execute(ctx, *args):
            ctx.table(table.title, table.headers, table.rows, table.sources)
            return "complete"

        with (
            patch.object(workbench, "choose_tool", return_value=("execute_analysis_plan", plan, 40)) as choose,
            patch.object(analysis_engine, "execute_plan", side_effect=execute) as runner,
        ):
            run = self.execute("Summarize altitude by land cover within [-122.4, 37.7, -122.39, 37.71]")
        choose.assert_called_once()
        self.assertEqual(runner.call_args.args[1], plan)
        self.assertEqual(run["status"], "complete")
        self.assertEqual(self.client.get("/api/lab2/districts").status_code, 404)
        csv = self.client.get(f'/api/workbench/runs/{run["id"]}/tables/{run["tables"][0]["id"]}.csv')
        self.assertIn("30,7.5", csv.content.decode("utf-8-sig"))

    def test_combined_sampling_keeps_course_validation_independent(self):
        args = workbench.SamplingArgs(include_course_validation=True)
        ranking = [lab3.DistrictRank(name="Tuen Mun District", class_count=2, area_km2=100)]
        points = {"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [114.1, 22.4]}, "properties": {"code": 1, "split": "training"}}]}
        validation = lab3.ValidationResult(codes=[1, 2], matrix=[[7, 1], [1, 1]], overall_accuracy=.8, kappa=.5,
                                           provided=10, matched=10, scale_m=10)
        with (
            patch.object(workbench, "choose_tool", return_value=("rank_and_sample_district", args, 40)) as choose,
            patch.object(lab3, "rank_districts", return_value=ranking),
            patch.object(lab3, "sample_district", return_value=([lab3.SampleCounts(code=1, training=1, validation=0)], points)) as sample,
            patch.object(lab3, "validate_course_samples", return_value=validation) as validate,
        ):
            run = self.execute("按课程要求抽样并验证")
        choose.assert_called_once()
        sample.assert_called_once_with("Tuen Mun District", 70, 30, 42)
        validate.assert_called_once_with()
        self.assertEqual(run["status"], "complete")
        self.assertEqual(self.client.get(run["layers"][0]["url"]).json(), points)
        matrix = next(table for table in run["tables"] if table["title"] == "混淆矩阵")
        self.assertTrue(any(lab3.VALIDATION_ASSET in source for source in matrix["sources"]))

    def test_failed_sampling_preserves_finished_ranking(self):
        args = workbench.SamplingArgs(include_course_validation=True)
        with (
            patch.object(workbench, "choose_tool", return_value=("rank_and_sample_district", args, 40)),
            patch.object(lab3, "rank_districts", return_value=[lab3.DistrictRank(name="Tuen Mun District", class_count=2, area_km2=100)]),
            patch.object(lab3, "sample_district", side_effect=workbench.WorkflowError("no_samples", "No valid pixels")),
            patch.object(lab3, "validate_course_samples") as validate,
        ):
            run = self.execute("按课程要求抽样并验证")
        validate.assert_not_called()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["tables"][0]["title"], "行政区排名")
        self.assertEqual(run["steps"][-1]["error"], "No valid pixels")

    def test_sample_followup_reuses_selected_points_and_prior_turn(self):
        counts, points = lab3.split_samples([
            {"properties": {"code": 71}, "geometry": {"coordinates": [114.1, latitude]}}
            for latitude in (22.1, 22.2, 22.3)
        ], 2, 1, 42)
        self.assertEqual(len(counts), 1)
        sample_id = "a" * 32
        for run_id, district, created_at in (
            (sample_id, "Tuen Mun District", "2026-12-12T00:00:00Z"),
            ("b" * 32, "Southern District", "2026-12-12T00:01:00Z"),
        ):
            self.store.save(WorkbenchRun(
                id=run_id, message="按课程要求抽样", selected_district=district, created_at=created_at,
                status="complete", action="rank_and_sample_district",
                layers=[TaskLayer(kind="points", title="分层样本点", url=f"/api/workbench/runs/{run_id}/points")],
            ))
            self.store.save_points(PointsArtifact(id=run_id, data=points))

        with patch.object(workbench, "choose_tool", side_effect=[
            ("inspect_sample_points", workbench.SampleFollowupArgs(operation="inspect"), 40),
            ("inspect_sample_points", workbench.SampleFollowupArgs(operation="rf_support"), 40),
            ("inspect_sample_points", workbench.SampleFollowupArgs(operation="inspect", source="latest"), 40),
        ]) as choose, patch.object(lab3, "sample_district") as sample:
            first = self.execute("lab3刚才采样的点", parent_run_id=sample_id)
            second = self.execute("我想做rf，你看值不支持", parent_run_id=first["id"])
            latest = self.execute("看看刚才抽的点")

        sample.assert_not_called()
        self.assertEqual(first["status"], "complete")
        self.assertEqual(second["status"], "complete")
        self.assertEqual(second["sample_run_id"], sample_id)
        self.assertEqual(second["layers"], first["layers"])
        self.assertEqual(second["tables"][0]["rows"], [[71, 2, 1]])
        self.assertIn("还没有用于训练的特征值", second["reply"])
        self.assertIn("训练分类器", second["reply"])
        self.assertEqual(latest["selected_district"], "Southern District")
        second_call = choose.call_args_list[1]
        self.assertTrue(second_call.args[4]["has_current_samples"])
        self.assertNotIn("current_sample_district", second_call.args[4])
        self.assertNotIn("latest_sample_district", second_call.args[4])
        self.assertEqual(second_call.kwargs["history"][-2], {"role": "user", "content": first["message"]})
        self.assertNotIn("coordinates", str(second_call.args[4]))
        self.assertNotIn("coordinates", str(second_call.kwargs["history"]))

    def test_sample_followup_without_points_says_what_to_select(self):
        args = workbench.SampleFollowupArgs(operation="rf_support")
        with patch.object(workbench, "choose_tool", return_value=("inspect_sample_points", args, 40)):
            run = self.execute("这组点支持随机森林吗")
        self.assertEqual(run["status"], "needs_input")
        self.assertIn("最近任务", run["reply"])
        self.assertEqual(run["layers"], [])

    def test_disjoint_samples_and_shortfall_are_repeatable(self):
        data = [{"properties": {"code": 1}, "geometry": {"coordinates": [n, 0]}} for n in (1, 2, 3, 4, 5, 5)]
        counts, points = lab3.split_samples(data, 4, 2, 42)
        self.assertEqual((counts[0].training, counts[0].validation), (4, 1))
        self.assertEqual(len(points["features"]), 5)
        self.assertEqual((counts, points), lab3.split_samples(list(reversed(data)), 4, 2, 42))
