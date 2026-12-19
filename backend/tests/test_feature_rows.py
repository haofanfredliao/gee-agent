import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from pydantic import ValidationError

from backend.app.agents import workbench
from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AnalysisPlan, RasterArtifact
from backend.app.models.workbench import WorkbenchRequest
from backend.app.models.workspace_assets import NewAsset
from backend.app.services import analysis_engine, feature_rows, workspace_assets
from backend.app.services.workbench_store import WorkbenchStore


class FeatureRowsTest(unittest.TestCase):
    def test_matrix_tracks_direction_and_disjoint_exclusions(self):
        result = {"pairs": {'[2,2]': 52, '[2.0,2.0]': 10, '[2,9]': 10, '[9,2]': 4, '[9,9]': 14},
                  "provided": 112, "in_scope": 100, "with_prediction": 97, "paired": 92, "valid": 90,
                  "too_many": False}
        labels, matrix, accuracy, kappa, classes = feature_rows.confusion(result)
        self.assertEqual((labels, matrix), ([2, 9], [[62, 10], [4, 14]]))
        self.assertAlmostEqual(accuracy, 76 / 90)
        self.assertAlmostEqual(kappa, (76 * 90 - 5184) / (90 * 90 - 5184))
        self.assertEqual(classes[0], [2, 62 / 72, 62 / 66, 72, 66])
        step = AnalysisPlan.model_validate({"steps": [
            {"op": "read_feature_rows", "id": "records", "source": "current"},
            {"op": "compare_labels", "id": "accuracy", "rows": "records",
             "reference_field": "survey", "prediction_field": "mapped"},
        ]}).steps[1]
        with patch.object(feature_rows, "compare_labels", return_value=result):
            tables = analysis_engine._compare_labels(step, feature_rows.FeatureRows(Mock(), Mock(), ("Point table",)))
        self.assertEqual([row[1] for row in tables[0].rows[:7]], [112, 100, 12, 3, 5, 2, 90])

    def test_categorical_text_and_undefined_metrics(self):
        labels, _, accuracy, kappa, classes = feature_rows.confusion({
            "pairs": {'["grass","orchard"]': 2}, "valid": 2,
        })
        self.assertEqual(labels, ["grass", "orchard"])
        self.assertEqual((accuracy, kappa), (0, 0))
        self.assertEqual(classes, [["grass", 0, None, 2, 0], ["orchard", None, 0, 0, 2]])
        self.assertEqual(feature_rows.confusion({"pairs": {'["grass","grass"]': 2}, "valid": 2})[2:4], (1, None))
        self.assertEqual(feature_rows.confusion({"pairs": {}, "valid": 0})[2:4], (None, None))

    def test_compare_requires_two_fields_and_rows(self):
        read = {"op": "read_feature_rows", "id": "records", "source": "current"}
        compare = {"op": "compare_labels", "id": "accuracy", "rows": "records",
                   "reference_field": "truth", "prediction_field": "guess"}
        with self.assertRaisesRegex(ValidationError, "earlier feature_rows"):
            AnalysisPlan.model_validate({"steps": [compare, read]})
        with self.assertRaisesRegex(ValidationError, "distinct reference and prediction"):
            AnalysisPlan.model_validate({"steps": [read, {**compare, "prediction_field": "truth"}]})

    def test_raster_extraction_names_reducer_outputs_and_retains_source_metadata(self):
        source = feature_rows.FeatureRows(Mock(), Mock(), ("Survey points",))
        raster = Mock()
        grid = Mock()
        with patch.object(feature_rows, "ee") as api:
            api.Dictionary.return_value.getInfo.return_value = {"non_points": 0, "collision": 0, "scale": 30}
            reducers = [Mock(), Mock()]
            api.Reducer.first.side_effect = reducers
            enriched = feature_rows.extract_values(source, raster, grid,
                                                  [("B4", "red"), ("B5", "nir")], None, "Multispectral")
        reducers[0].setOutputs.assert_called_once_with(["red"])
        reducers[1].setOutputs.assert_called_once_with(["nir"])
        combined = reducers[0].setOutputs.return_value.combine
        combined.assert_called_once_with(reducers[1].setOutputs.return_value, sharedInputs=False)
        args = api.Image.cat.return_value.reduceRegions.call_args.kwargs
        self.assertIs(args["collection"], source.collection)
        self.assertIs(args["reducer"], combined.return_value)
        self.assertIs(args["crs"], grid)
        self.assertIs(enriched.before_scope, source.before_scope)
        self.assertEqual(enriched.added_fields, ("red", "nir"))

    def test_polygon_filters_explicit_points_and_other_refs_do_not_become_the_scope(self):
        with TemporaryDirectory() as directory:
            store = WorkbenchStore(Path(directory) / "feature-rows.sqlite3")
            area = workspace_assets.asset_add(store, NewAsset(ref="geometry", title="West plots", geometry={
                "type": "polygon", "vertices": [[-83, 34], [-82.9, 34], [-82.9, 34.1]],
            }))
            points = workspace_assets.asset_add(store, NewAsset(ref="geometry", title="Survey", geometry={
                "type": "point", "coordinates": [-83, 34],
            }))
            area_ref = {"name": "West plots", "asset": area.id}
            for regions, include_zonal in (([], False), ([area_ref], False), ([], True)):
                with self.subTest(regions=regions, include_zonal=include_zonal):
                    steps = [
                        {"op": "read_feature_rows", "id": "records", "asset": points.id},
                        {"op": "compare_labels", "id": "accuracy", "rows": "records",
                         "reference_field": "survey", "prediction_field": "mapped"},
                    ]
                    if include_zonal:
                        steps.extend([
                            {"op": "raster", "id": "classification", "dataset": "some classes", "bands": ["cover"]},
                            {"op": "zonal_class_stats", "id": "areaStats", "raster": "classification", "zones": area.id},
                        ])
                    plan = AnalysisPlan.model_validate({"regions": regions, "steps": steps})
                    run = workbench.new_run(WorkbenchRequest(message="Compare survey and mapped labels",
                                                              asset_ids=[points.id, area.id]), store)
                    raster = analysis_engine.Raster("some classes", ("cover",), (), (("静态", Mock()),), None)
                    artifact = RasterArtifact(id="classification", title="Categories", dataset=raster.dataset,
                                              bands=["cover"], regions=[], parts=[], projection={})
                    with (patch.object(workbench, "choose_tool", return_value=("execute_analysis_plan", plan, 1)),
                          patch.object(analysis_engine, "initialize_gee"),
                          patch.object(analysis_engine, "_geometry", return_value="provided polygon"),
                          patch.object(analysis_engine, "_raster", return_value=raster),
                          patch.object(analysis_engine, "_record", return_value=artifact),
                          patch.object(analysis_engine.zonal_sampling, "statistics", return_value=[]),
                          patch.object(feature_rows, "read_rows",
                                       return_value=feature_rows.FeatureRows(Mock(), Mock(), ("Survey",))) as read,
                          patch.object(feature_rows, "compare_labels", return_value={
                              "pairs": {"[1,1]": 75}, "provided": 90, "in_scope": 80,
                              "with_prediction": 80, "paired": 75, "valid": 75,
                          })):
                        workbench.execute_run(run, store)
                    self.assertEqual(run.status, "complete", run.reply)
                    self.assertEqual(run.model_calls, 1)
                    self.assertEqual(read.call_args.args[1].id, points.id)
                    self.assertIsNone(read.call_args.args[2])
                    self.assertEqual(read.call_args.args[4], "provided polygon" if regions else None)
                    comparison = next(step for step in run.steps if "valid_pairs" in step.parameters)
                    self.assertEqual(comparison.parameters["valid_pairs"], 75)
                    run.asset_ids = [area.id]
                    with self.assertRaisesRegex(WorkflowError, "attached asset ID"):
                        workbench._authorize_plan(plan, run)
