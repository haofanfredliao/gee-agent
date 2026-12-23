"""Regressions for graph validation, recovery, and reusable analysis inputs."""

from contextlib import closing
from datetime import date
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import ee
from pydantic import ValidationError

from backend.app.agents import tool_dispatch, workbench
from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AnalysisPlan, MapPlan, RasterArtifact, RasterPartRecord, RasterStep
from backend.app.models.workbench import PointsArtifact, WorkbenchRequest
from backend.app.models.workspace_assets import AssetRecord, NewAsset
from backend.app.services import workspace_assets, zonal_sampling
from backend.app.services.label_points import split_samples
from evaluation.legacy_recipe_ranking import retrieve_recipes
from backend.app.services import analysis_engine as engine
from backend.app.services.workbench_store import WorkbenchStore


def parse(*steps):
    return AnalysisPlan.model_validate({"regions": [{"name": "R", "bbox": [-1, 47, -0.99, 47.01]}], "steps": steps})


def stats(node, raster):
    return {"id": node, "op": "stats", "raster": raster, "bands": ["elevation"], "metrics": ["mean"], "scale": 30}


def elevation(node, band="elevation"):
    return {"id": node, "op": "raster", "dataset": "srtm", "bands": [band]}


class AnalysisPlanTest(unittest.TestCase):
    def setUp(self):
        legacy_env = patch.dict("os.environ", {"WORKBENCH_LEGACY_EE_ROUTING": "1"})
        legacy_env.start()
        self.addCleanup(legacy_env.stop)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkbenchStore(Path(temporary.name) / "analysis.sqlite3")

    def test_invalid_graph_cannot_execute(self):
        with self.assertRaisesRegex(ValidationError, "must reference an earlier raster"):
            parse(stats("summary", "unavailable"), elevation("elevation"))
        with self.assertRaisesRegex(ValidationError, "Duplicate step"):
            parse(elevation("a"), stats("a", "a"))
        with self.assertRaisesRegex(ValidationError, "must reference an earlier raster"):
            parse({"id": "p", "op": "points"}, stats("summary", "p"))

    def test_failure_preserves_independent_output(self):
        plan = parse(elevation("wrong", "B8"), elevation("valid"), stats("blocked", "wrong"), stats("result", "valid"))
        run = workbench.new_run(WorkbenchRequest(message="Two independent operations in [-1, 47, -0.99, 47.01]"), self.store)
        valid_raster = engine.Raster("USGS/SRTMGL1_003", ("elevation",), tuple(plan.regions), (), None)
        record = RasterArtifact(id="valid", title="Elevation", dataset=valid_raster.dataset, bands=["elevation"],
                                regions=plan.regions, parts=[RasterPartRecord(label="Static", image={})], projection={})
        table = engine.TableData("Result", ["value"], [[25]], ["SRTM"])

        def raster(step, regions):
            if step.id == "wrong":
                raise WorkflowError("unsupported_band", "Band not available")
            return valid_raster

        with (patch.object(workbench, "choose_tool", return_value=("execute_analysis_plan", plan, 40)),
              patch.object(engine, "initialize_gee"), patch.object(engine, "_raster", side_effect=raster),
              patch.object(engine, "_record", return_value=record),
              patch.object(engine, "_statistics", return_value=table) as reduce):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "failed")
        self.assertEqual(run.error_code, "unsupported_band")
        self.assertEqual(run.tables[0].rows, [[25]])
        self.assertEqual(self.store.get_raster(run.id, "valid"), record)
        self.assertEqual(reduce.call_args.args[0].id, "result")

    def test_one_repair_uses_graph_validation_error(self):
        plan = parse(elevation("elev"), stats("summary", "elev"))
        run = workbench.new_run(WorkbenchRequest(message="Mean elevation in [-1, 47, -0.99, 47.01]"), self.store)
        invalid = WorkflowError("plan_invalid", "summary.raster refers to an unknown raster")
        invalid.total_tokens = 15
        with (patch.object(workbench, "choose_tool",
                           side_effect=[invalid, ("execute_analysis_plan", plan, 40)]) as choose,
              patch.object(engine, "execute_plan", return_value="complete") as execute):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        self.assertEqual(run.model_calls, 2)
        self.assertEqual(run.total_tokens, 55)
        self.assertIn("summary.raster", choose.call_args.args[4]["previous_plan_errors"])
        execute.assert_called_once()

    def test_map_only_does_not_complete_an_explicit_map_and_chart_request(self):
        region = {"name": "R", "bbox": [-1, 47, -0.99, 47.01]}
        raster = {"id": "context", "op": "raster", "dataset": "COPERNICUS/S2_SR_HARMONIZED",
                  "bands": ["B4", "B3", "B2"], "date_policy": "recent_available"}
        display = {"id": "display", "op": "show_raster", "raster": "context"}
        map_only = MapPlan(regions=[region], steps=[raster, display])
        combined = AnalysisPlan(regions=[region], chart="line", steps=[
            raster, display,
            {**raster, "id": "monthly", "bands": ["B3"], "date_policy": None, "start": "2025-08-01", "end": "2026-02-01",
             "period": "monthly"},
            {"id": "water", "op": "derive", "raster": "monthly", "index": "NDWI"},
            {"id": "stats", "op": "stats", "raster": "water", "bands": ["NDWI"], "metrics": ["mean"], "scale": 20},
        ])
        run = workbench.new_run(WorkbenchRequest(
            message="加载近期 Sentinel-2 影像到 [-1,47,-0.99,47.01]，并绘制过去半年 NDWI 区域均值折线图。"), self.store)
        with (patch.object(workbench, "choose_tool", side_effect=[
                  ("show_map", map_only, 20), ("execute_analysis_plan", combined, 40),
              ]) as choose, patch.object(engine, "execute_plan", return_value="complete") as execute):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        self.assertEqual(run.total_tokens, 60)
        self.assertEqual(run.steps[0].status, "failed")
        self.assertEqual([*choose.call_args.args[0]], ["execute_analysis_plan"])
        self.assertEqual(execute.call_args.args[1].chart, "line")
        self.assertEqual(execute.call_args.args[1].steps[2].bands, ["B3", "B8"])
        self.assertEqual(execute.call_args.args[1].steps[2].lookback_months, 6)
        self.assertIsNone(execute.call_args.args[1].steps[2].start)
        execute.assert_called_once()

    def test_calendar_months_preserve_relative_and_partial_boundaries(self):
        args = RasterStep(id="r", op="raster", dataset="a", bands=["b"], lookback_months=12, period="monthly")
        periods = engine._periods(args, date(2026, 12, 17))
        self.assertEqual(len(periods), 12)
        self.assertEqual(periods[0], ("2025-12", date(2025, 12, 1), date(2026, 1, 1)))
        self.assertEqual(periods[-1], ("2026-11", date(2026, 11, 1), date(2026, 12, 1)))
        partial = RasterStep(id="r", op="raster", dataset="a", bands=["b"], start=date(2024, 2, 12),
                             end=date(2024, 3, 1), period="monthly")
        self.assertEqual(engine._periods(partial), [("2024-02", date(2024, 2, 12), date(2024, 3, 1))])

    def test_explicit_rgb_and_index_inputs_are_completed_on_separate_sources(self):
        dataset = "LANDSAT/LC08/C02/T1_L2"
        plan = parse(
            {"id": "recent", "op": "raster", "dataset": dataset, "bands": ["SR_B5", "SR_B4"],
             "date_policy": "recent_available"},
            {"id": "map", "op": "show_raster", "raster": "recent", "bands": ["SR_B4", "SR_B3", "SR_B2"]},
            {"id": "history", "op": "raster", "dataset": dataset, "bands": ["red"],
             "lookback_months": 12, "period": "monthly"},
            {"id": "index", "op": "derive", "raster": "history", "index": "NDVI"},
            {"id": "summary", "op": "stats", "raster": "index", "bands": ["NDVI"], "metrics": ["mean"], "scale": 30},
        ).model_copy(update={"chart": "line"})
        run = workbench.new_run(WorkbenchRequest(
            message="加载近期 Landsat 真彩影像，并计算 [-1,47,-0.99,47.01] 过去一年的 NDVI 曲线。"), self.store)
        with (patch.object(workbench, "choose_tool", return_value=("execute_analysis_plan", plan, 40)),
              patch.object(engine, "execute_plan", return_value="complete") as execute):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        result = execute.call_args.args[1]
        self.assertEqual(result.steps[0].bands, ["SR_B5", "SR_B4", "SR_B3", "SR_B2"])
        self.assertEqual(result.steps[1].bands, ["SR_B4", "SR_B3", "SR_B2"])
        self.assertEqual(result.steps[2].bands, ["SR_B4", "SR_B5"])
        self.assertEqual(result.steps[0].date_policy, "recent_available")
        self.assertEqual(result.steps[2].lookback_months, 12)
        self.assertEqual(result.chart, "line")
        self.assertEqual(plan.steps[0].bands, ["SR_B5", "SR_B4"])

    def test_map_of_derived_band_does_not_request_it_from_the_source(self):
        plan = parse(
            {"id": "source", "op": "raster", "dataset": "COPERNICUS/S2_SR_HARMONIZED", "bands": ["B4"]},
            {"id": "index", "op": "derive", "raster": "source", "index": "NDVI"},
            {"id": "map", "op": "show_raster", "raster": "index", "bands": ["NDVI", "green", "blue"]},
        )
        result = engine.complete_raster_inputs(plan)
        self.assertEqual(result.steps[0].bands, ["B4", "B8", "B3", "B2"])
        self.assertEqual(result.steps[2].bands, ["NDVI", "green", "blue"])

    def test_multi_period_map_is_repaired_before_gee_analysis(self):
        source = {"id": "series", "op": "raster", "dataset": "COPERNICUS/S2_SR_HARMONIZED",
                  "bands": ["B8", "B4"], "period": "monthly", "lookback_months": 12}
        derive = {"id": "index", "op": "derive", "raster": "series", "index": "NDVI"}
        summary = {"id": "stats", "op": "stats", "raster": "index",
                   "bands": ["NDVI"], "metrics": ["mean"], "scale": 20}
        invalid = parse(source, derive, summary, {"id": "map", "op": "show_raster", "raster": "index", "bands": ["NDVI"]})
        valid = parse(source, derive, summary)
        run = workbench.new_run(WorkbenchRequest(
            message="计算 [-1,47,-0.99,47.01] 过去一年的 NDVI 均值"), self.store)
        with (patch.object(workbench, "choose_tool", side_effect=[
                  ("execute_analysis_plan", invalid, 20), ("execute_analysis_plan", valid, 40),
              ]) as choose, patch.object(engine, "execute_plan", return_value="complete") as execute):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        self.assertEqual(run.model_calls, 2)
        self.assertIn("show_raster accepts a single period", choose.call_args.args[4]["previous_plan_errors"])
        self.assertEqual([step.op for step in execute.call_args.args[1].steps], ["raster", "derive", "stats"])

    def test_multi_period_statistics_batch_preserves_order_and_nulls(self):
        plan = parse(elevation("height"), {"id": "summary", "op": "stats", "raster": "height",
                     "bands": ["elevation"], "metrics": ["mean", "min", "count"], "scale": 30})
        periods = tuple((f"2025-{month:02d}", Mock()) for month in range(1, 13))
        raster = engine.Raster("USGS/SRTMGL1_003", ("elevation",), tuple(plan.regions), periods, Mock())
        sizes = []
        requests = []
        transient = ee.EEException("Service unavailable")
        cause = Exception("HTTP 503")
        cause.resp = Mock(status=503)
        transient.__cause__ = cause

        def dictionary(data):
            sizes.append(len(data["rows"]))
            rows = [{"properties": {**row, "mean": None if row["period"] == "2025-06" else 10,
                                     "min": None if row["period"] == "2025-06" else 5, "count": 0}}
                    for row in data["rows"]]
            result = {"rows": rows, "crs": "EPSG:32630"}
            request = Mock(getInfo=Mock(side_effect=[transient, result] if len(sizes) == 2 else [result]))
            requests.append(request)
            return request

        def feature(_, values):
            return Mock(set=lambda labels: {**values, **labels})

        with (patch.object(engine, "_geometry"), patch.object(engine, "sleep"), patch.object(ee, "Reducer"),
              patch.object(ee, "Feature", side_effect=feature),
              patch.object(ee, "FeatureCollection", side_effect=lambda rows: Mock(toList=lambda count: rows)),
              patch.object(ee, "Dictionary", side_effect=dictionary)):
            table = engine._statistics(plan.steps[1], raster, tuple(plan.regions))
        self.assertEqual(sizes, [4, 4, 4])
        self.assertEqual([request.getInfo.call_count for request in requests], [1, 2, 1])
        self.assertEqual([row[1] for row in table.rows], [label for label, _ in periods])
        self.assertEqual(table.rows[5][3:], [None, None, 0])
        self.assertEqual(table.audit["crs"], "EPSG:32630")

    def test_zonal_graph_passes_selected_geometry_to_stratified_sampling(self):
        drawn = workspace_assets.asset_add(self.store, NewAsset.model_validate({
            "ref": "drawing", "title": "对照区域", "drawing": {
                "layer_id": "a" * 32, "revision": "b" * 32, "scope": "layer",
                "features": [
                    {"id": key * 32, "name": name, "geometry": {"type": "rectangle", "bounds": bounds}}
                    for key, name, bounds in (("c", "小面", [4, 52, 4.01, 52.01]), ("d", "大面", [4, 52, 4.03, 52.03]))
                ],
            },
        }))
        raster_asset = AssetRecord(id="e" * 24, title="分类图", kind="raster", ref="gee", origin="catalog",
                                   gee_id="example/classes", created_at="2026-12-17")
        with closing(self.store.connect()) as db, db:
            workspace_assets._workspace_table(db)
            workspace_assets._put(db, raster_asset)
        steps = [
            {"id": "classes", "op": "asset_raster", "asset": raster_asset.id},
            {"id": "counts", "op": "zonal_class_stats", "raster": "classes", "zones": drawn.id},
            {"id": "winner", "op": "select_zone", "from_stats": "counts", "order_by": [
                {"field": "class_count", "direction": "desc"}, {"field": "area_km2", "direction": "desc"}]},
            {"id": "points", "op": "stratified_sample", "zone": "winner", "training_per_class": 3,
             "validation_per_class": 2, "show_points": True},
        ]
        with self.assertRaisesRegex(ValidationError, "earlier zone output"):
            AnalysisPlan(steps=[*steps[:2], {**steps[3], "zone": "counts"}])
        plan = AnalysisPlan(steps=steps)
        incomplete = AnalysisPlan(steps=steps[:2])
        run = workbench.new_run(WorkbenchRequest(message="分区统计后选地类数最多的面，同分选面积最大的面，在选中区分层抽样并上图。",
                                                 asset_ids=[drawn.id, raster_asset.id]), self.store)
        image = Mock()
        selected_shape = Mock()
        raster = engine.Raster("example/classes", ("class",), (), (("静态", image),), Mock())
        artifact = RasterArtifact(id="classes", dataset=raster.dataset, title="分类图", bands=["class"], regions=[],
                                  parts=[RasterPartRecord(label="静态", image={})], projection={})
        statistics = zonal_sampling.ZonalStatistics(drawn, (
            zonal_sampling.Zone("c" * 32, "小面", 2, 1.2),
            zonal_sampling.Zone("d" * 32, "大面", 2, 2.4),
        ), image, raster.dataset, 20, None)
        # Duplicate draws and a rare class still produce disjoint sets and actual quotas.
        points = [{"properties": {"code": code}, "geometry": {"type": "Point", "coordinates": [4, latitude]}}
                  for code, latitude in [(1, 52), (1, 52), (1, 52.01), (2, 52.02)]]
        expected_counts, expected_points = split_samples(points, 3, 2, 42)
        with (patch.object(workbench, "choose_tool", side_effect=[
                  ("execute_analysis_plan", incomplete, 20), ("execute_analysis_plan", plan, 30),
              ]) as choose,
              patch.object(engine, "initialize_gee"), patch.object(engine, "_attached_raster", return_value=raster),
              patch.object(engine, "_record", return_value=artifact),
              patch.object(workspace_assets, "asset_geometry", return_value=selected_shape),
              patch.object(zonal_sampling, "statistics", return_value=statistics),
              patch.object(zonal_sampling, "sample", return_value=(expected_counts, expected_points)) as sample):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        self.assertEqual(choose.call_count, 2)
        self.assertEqual(run.steps[0].status, "failed")
        self.assertEqual(sample.call_args.args[1].geometry, selected_shape)
        self.assertEqual(sample.call_args.args[1].region.feature, "d" * 32)
        self.assertEqual(run.sample_run_id, run.id)
        self.assertEqual(run.tables[1].rows, [["大面", 2.4, 2]])
        self.assertEqual(run.tables[-1].rows, [[1, 2, 0, "否"], [2, 1, 0, "否"]])
        self.assertEqual(len(self.store.get_points(run.id).data["features"]), 3)
        self.assertEqual(run.layers[0].kind, "points")

    def test_retry_for_transient_only(self):
        class HttpCause(Exception):
            def __init__(self, status):
                self.resp = type("Response", (), {"status": status})()

        transient = ee.EEException("Too many requests")
        transient.__context__ = HttpCause(429)
        denied = ee.EEException("Permission denied")
        denied.__context__ = HttpCause(403)
        with patch.object(engine, "sleep"):
            with patch.object(engine, "_raster", side_effect=[transient, "usable"]) as run:
                self.assertEqual(engine._retry_transient(run), "usable")
                self.assertEqual(run.call_count, 2)
            with patch.object(engine, "_raster", side_effect=denied) as run:
                with self.assertRaises(WorkflowError) as exc:
                    engine._retry_transient(run)
                self.assertEqual(exc.exception.code, "gee_access_denied")
                run.assert_called_once()

    def test_intent_retrieval_crosses_sensor_names(self):
        recipes = retrieve_recipes("用 Sentinel-2 给两个区域分别做五年植被变化时序")
        self.assertEqual(recipes[0].source, "10_modis_ndvi_time_series_summary.txt")
        recipes = retrieve_recipes("卫星波段已经提好了，用留出点算混淆矩阵和分类精度")
        self.assertEqual(recipes[0].source, "few_shot_validation_error_matrix.txt")

    def test_same_source_reuses_saved_label_split(self):
        saved = workbench.new_run(WorkbenchRequest(message="Import an asset"), self.store)
        self.store.save_points(PointsArtifact(id=saved.id, label_source="demo/points", label_field="cover",
                                              data={"features": [{"properties": {"split": "training"}}]}))
        current = workbench.new_run(WorkbenchRequest(message="Use those points", parent_run_id=saved.id), self.store)
        args = parse({"id": "labels", "op": "import_points", "asset_id": "demo/points", "label_field": "cover", "seed": 87})
        with patch.object(engine, "initialize_gee"), patch.object(engine, "import_labels") as load:
            engine.execute_plan(workbench.RunContext(current, self.store), args, saved, saved, None)
        load.assert_not_called()
        self.assertEqual(current.sample_run_id, saved.id)
        self.assertEqual(current.steps[0].title, engine.TITLES["points"])

    def test_compatible_period_tables_share_one_export(self):
        run = workbench.new_run(WorkbenchRequest(message="Two annual values"), self.store)
        ctx = workbench.RunContext(run, self.store)
        merged = {}
        key = ("test", "NDVI", "mean")
        for start, end in [("2021-01-01", "2022-01-01"), ("2020-01-01", "2021-01-01")]:
            date_label = engine._table_period(f"{start} / {end}")
            engine._store_table(ctx, engine.TableData("区域统计", ["区域", "时段", "波段", "mean"],
                                                     [["A", date_label, "NDVI", 0.4]], [start], key), merged)
        self.assertEqual(len(run.tables), 1)
        self.assertEqual([row[1] for row in run.tables[0].rows], ["2020", "2021"])
        self.assertEqual(set(run.tables[0].sources), {"2021-01-01", "2020-01-01"})

    def test_combine_show_map_and_analysis_plan_renames_conflicting_ids(self):
        region = {"name": "香港", "place": "香港"}
        map_plan = MapPlan.model_validate({
            "regions": [region],
            "steps": [
                {"id": "img", "op": "raster", "dataset": "LANDSAT/LC08/C02/T1_L2",
                 "bands": ["SR_B4", "SR_B3", "SR_B2"], "date_policy": "recent_available"},
                {"id": "show", "op": "show_raster", "raster": "img", "bands": ["SR_B4", "SR_B3", "SR_B2"]},
            ],
        })
        analysis_plan = AnalysisPlan.model_validate({
            "regions": [region],
            "chart": "line",
            "steps": [
                {"id": "img", "op": "raster", "dataset": "LANDSAT/LC08/C02/T1_L2",
                 "bands": ["SR_B4", "SR_B5"], "period": "monthly", "lookback_months": 12},
                {"id": "ndvi", "op": "derive", "raster": "img", "index": "NDVI"},
                {"id": "stats", "op": "stats", "raster": "ndvi", "bands": ["NDVI"], "metrics": ["mean"], "scale": 30},
            ],
        })
        action, merged = workbench._combine_dispatch({"show_map": map_plan, "execute_analysis_plan": analysis_plan})
        self.assertEqual(action, "execute_analysis_plan")
        self.assertEqual(merged.chart, "line")
        self.assertEqual(len(merged.regions), 1)
        self.assertEqual([step.op for step in merged.steps], ["raster", "show_raster", "raster", "derive", "stats"])
        self.assertEqual(merged.steps[0].id, "m_img")
        self.assertEqual(merged.steps[1].raster, "m_img")
        self.assertEqual(merged.steps[2].id, "img")

    def test_landsat9_supported_and_unknown_dataset_repaired_before_execution(self):
        self.assertIn("landsat/lc09/c02/t1_l2", engine.DATASET_LOOKUP)
        unsupported = AnalysisPlan.model_validate({
            "regions": [{"name": "R", "bbox": [-1, 47, -0.99, 47.01]}],
            "steps": [
                {"id": "r", "op": "raster", "dataset": "LANDSAT/LC07/C02/T1_L2",
                 "bands": ["SR_B4"], "date_policy": "recent_available"},
                {"id": "s", "op": "stats", "raster": "r", "bands": ["SR_B4"], "metrics": ["mean"], "scale": 30},
            ],
        })
        valid_lc9 = AnalysisPlan.model_validate({
            "regions": [{"name": "R", "bbox": [-1, 47, -0.99, 47.01]}],
            "steps": [
                {"id": "r", "op": "raster", "dataset": "LANDSAT/LC09/C02/T1_L2",
                 "bands": ["SR_B4"], "date_policy": "recent_available"},
                {"id": "s", "op": "stats", "raster": "r", "bands": ["SR_B4"], "metrics": ["mean"], "scale": 30},
            ],
        })
        run = workbench.new_run(WorkbenchRequest(message="Mean SR_B4 in [-1, 47, -0.99, 47.01]"), self.store)
        with (patch.object(workbench, "choose_tool", side_effect=[
                  ("execute_analysis_plan", unsupported, 20), ("execute_analysis_plan", valid_lc9, 30),
              ]) as choose, patch.object(engine, "execute_plan", return_value="complete") as execute):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        self.assertEqual(run.model_calls, 2)
        self.assertIn("LANDSAT/LC07/C02/T1_L2", choose.call_args.args[4]["previous_plan_errors"])
        self.assertEqual(execute.call_args.args[1].steps[0].dataset, "LANDSAT/LC09/C02/T1_L2")

    def test_json_invalid_retry_does_not_exhaust_logic_repair_budget(self):
        plan = parse(elevation("elev"), stats("summary", "elev"))
        run = workbench.new_run(WorkbenchRequest(message="Mean elevation in [-1, 47, -0.99, 47.01]"), self.store)
        logic_err = WorkflowError("plan_invalid", "Use separate raster sources")
        logic_err.total_tokens = 15
        json_err = WorkflowError("json_invalid", "工具参数 JSON 格式不完整")
        json_err.total_tokens = 18
        with (patch.object(workbench, "choose_tool",
                           side_effect=[logic_err, json_err, ("execute_analysis_plan", plan, 40)]),
              patch.object(engine, "execute_plan", return_value="complete") as execute):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "complete")
        self.assertEqual(run.model_calls, 3)
        self.assertEqual(run.total_tokens, 73)
        execute.assert_called_once()

    def test_choose_tool_classifies_malformed_json_as_json_invalid(self):
        malformed = '{"regions": [{"name": "R", "place": "香港"}], "steps": [{"id": "a", "op": "raster"}, "chart": "line"}'
        fake_response = Mock()
        fake_response.raise_for_status = Mock()
        fake_response.json = Mock(return_value={
            "usage": {"total_tokens": 42},
            "choices": [{"message": {"tool_calls": [
                {"function": {"name": "execute_analysis_plan", "arguments": malformed}},
            ]}}],
        })
        actions = {"execute_analysis_plan": workbench.ACTIONS["execute_analysis_plan"]}
        tools = tool_dispatch.tool_definitions(actions, compact=True)
        for observer in (None, lambda title: None):
            with (patch.dict("os.environ", {"DEEPSEEK_API_KEY": "test-key"}),
                  patch.object(tool_dispatch.httpx, "post", return_value=fake_response)):
                with self.assertRaises(WorkflowError) as ctx:
                    tool_dispatch.choose_tool(actions, tools, "sys", "msg", {}, title_observer=observer)
            self.assertEqual(ctx.exception.code, "json_invalid")
            self.assertEqual(getattr(ctx.exception, "total_tokens", None), 42)


if __name__ == "__main__":
    unittest.main()
