import unittest

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AssessStep, ImportPointsStep
from backend.app.models.workbench import ClassSupport, ClassificationQuality
from backend.app.services.analysis_quality import assess_quality
from backend.app.services.label_points import normalize_labels


class AnalysisQualityTest(unittest.TestCase):
    def test_quality_gate_is_separate_from_execution(self):
        base = ClassificationQuality(status="unassessed", image_period="2020-01-01 / 2021-01-01",
                                     label_year=2020, class_support=[
                                         ClassSupport(code=17, training=11, held_out=0),
                                         ClassSupport(code=23, training=12, held_out=0),
                                     ])
        def criteria(**kwargs):
            return AssessStep(id="score", op="assess", model="fit", **kwargs)

        measured = assess_quality(base, criteria(), {17: 4, 23: 3}, 0.7, 0.55)
        self.assertEqual(measured.status, "measured")
        self.assertEqual(measured.class_support[1].held_out, 3)
        self.assertEqual(assess_quality(base, criteria(min_accuracy=0.8), {17: 4, 23: 3}, 0.7, 0.55).status,
                         "below_threshold")
        self.assertEqual(assess_quality(base, criteria(min_kappa=0.3), {17: 4, 23: 3}, 0.7, 0.55).status,
                         "pass")
        self.assertEqual(assess_quality(base, criteria(min_validation_per_class=5), {17: 7, 23: 4}, 0.98, 0.9).status,
                         "insufficient_evidence")
        self.assertEqual(assess_quality(base, criteria(), {}, None, None).status, "insufficient_evidence")

    def test_label_import_reproducible_with_new_taxonomy(self):
        args = ImportPointsStep(id="labelled", op="import_points", asset_id="datasets/city/points", label_field="category",
                                label_year=2020, train_fraction=.6, seed=20)
        points = [{"geometry": {"type": "Point", "coordinates": [index / 100, 38]},
                   "properties": {"category": 501 if index < 5 else 702}}
                  for index in range(10)]
        one = normalize_labels("run", args, points)
        self.assertEqual(one, normalize_labels("run", args, list(reversed(points))))
        self.assertEqual(one.label_source, "datasets/city/points")
        self.assertEqual(one.label_year, 2020)
        self.assertEqual(sum(feature["properties"]["split"] == "training" for feature in one.data["features"]), 6)
        with self.assertRaises(WorkflowError) as exc:
            normalize_labels("run", args.model_copy(update={"label_field": "absent"}), points)
        self.assertEqual(exc.exception.code, "invalid_label_field")
