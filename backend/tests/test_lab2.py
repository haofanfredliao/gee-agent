"""Regression tests for the Lab 2 workflow contract without cloud accounts."""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import ee
from ee.apitestcase import ApiTestCase
from fastapi.testclient import TestClient

from backend.app.agents import lab2 as agent
from backend.app.api.routes_lab2 import lab2_store
from backend.app.main import app
from backend.app.models.lab2 import AnnualEviProduct, DistrictResult, LandUseRow, SceneStats
from backend.app.services import lab2


def district_result(product, district, store):
    return store.put(DistrictResult(id=district.lower().replace(" ", "-"), product_id=product.id,
                                    district=district, scale_m=10, crs="EPSG:32650", created_at="fixture",
                                    rows=[LandUseRow(code=71, label="Woodland", mean_evi=.49, valid_pixels=42)]), product.id)


class Lab2ContractTest(unittest.TestCase):
    def setUp(self):
        self.workdir = TemporaryDirectory()
        self.addCleanup(self.workdir.cleanup)
        self.path = Path(self.workdir.name) / "workbench.db"
        app.dependency_overrides[lab2_store] = lambda: lab2.Lab2Store(self.path)
        self.addCleanup(app.dependency_overrides.pop, lab2_store)
        self.client = TestClient(app)

    def test_create_then_reuse_across_agent_and_controls_and_restore(self):
        stats = SceneStats(count=2, min_cloud=.1, max_cloud=8.0)
        with patch.object(lab2, "_scene_metadata", return_value=(stats, ["a", "b"])):
            self.assertEqual(self.client.post("/api/lab2/scenes", json={}).json(), stats.model_dump())
            product = self.client.post("/api/lab2/products", json={}).json()
            again = self.client.post("/api/lab2/products", json={}).json()
        self.assertEqual(product["id"], again["id"])
        self.assertEqual(product["recipe"], lab2.RECIPE)
        path = f'/api/lab2/products/{product["id"]}/districts'
        with patch.object(lab2, "summarize_district", side_effect=district_result):
            first = self.client.post(path, json={"district": "Yuen Long"}).json()
        with patch.object(agent, "select_action", return_value=("summarize_district", agent.SummaryArgs(), 100)), \
                patch.object(agent, "summarize_district", side_effect=district_result), \
                patch.object(agent, "create_annual_evi") as recreate:
            turn = self.client.post("/api/lab2/agent", json={"message": "统计刚选的区", "product_id": product["id"],
                                                           "district": "Sha Tin"})
        self.assertEqual(turn.status_code, 200, turn.text)
        second = turn.json()["result"]
        self.assertEqual(second["district"], "Sha Tin")
        self.assertEqual(second["product_id"], first["product_id"])
        recreate.assert_not_called()
        with TestClient(app) as reconnected:
            self.assertEqual([row["district"] for row in reconnected.get(path).json()], ["Yuen Long", "Sha Tin"])
            response = reconnected.get(f'/api/lab2/results/{second["id"]}/csv')
        rows = list(csv.DictReader(response.content.decode("utf-8-sig").splitlines()))
        self.assertEqual(rows[0]["district"], "Sha Tin")
        self.assertEqual(rows[0]["valid_pixels"], "42")

    def test_empty_scenes_and_auth_failures_are_actionable(self):
        with patch.object(lab2, "_scene_metadata", return_value=(SceneStats(count=0, min_cloud=None, max_cloud=None), [])):
            response = self.client.post("/api/lab2/products", json={"max_scene_cloud": 0})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"]["code"], "no_scenes")
        with patch.object(lab2, "districts_geojson", side_effect=ee.EEException("Please authorize access to Earth Engine")):
            response = self.client.get("/api/lab2/districts")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "gee_auth_required")

    def test_reuse_refuses_to_silently_change_year(self):
        stats = SceneStats(count=1, min_cloud=1, max_cloud=1)
        with patch.object(lab2, "_scene_metadata", return_value=(stats, ["a"])):
            product = self.client.post("/api/lab2/products", json={}).json()
        with patch.object(agent, "select_action", return_value=("summarize_district", agent.SummaryArgs(year=2024), 100)):
            response = self.client.post("/api/lab2/agent", json={"message": "统计 2024 年", "product_id": product["id"],
                                                               "district": "Sha Tin"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"]["code"], "product_parameters_conflict")

    def test_saved_district_stats_do_not_require_earth_engine(self):
        store = lab2.Lab2Store(self.path)
        stats = SceneStats(count=1, min_cloud=1, max_cloud=1)
        with patch.object(lab2, "_scene_metadata", return_value=(stats, ["a"])):
            product = lab2.create_annual_evi(lab2.AnnualEviSpec(), store)
        cached = district_result(product, "Yuen Long", store).model_copy(update={
            "id": lab2._stable_id(product.id, "Yuen Long", lab2.LAND_USE_ASSET),
        })
        store.put(cached, product.id)
        with patch.object(lab2, "initialize_gee") as initialize:
            self.assertEqual(lab2.summarize_district(product, "Yuen Long", store), cached)
            initialize.assert_not_called()


class Lab2GraphTest(ApiTestCase):
    def setUp(self):
        original_install = ee.data._install_cloud_api_resource
        self.addCleanup(setattr, ee.data, "_install_cloud_api_resource", original_install)
        super().setUp()

    def test_evi_is_per_scene_and_annual_median_uses_saved_scene_ids(self):
        product = AnnualEviProduct(id="fixture", spec={}, scenes={"count": 1, "min_cloud": 1, "max_cloud": 1},
                                   scene_ids=["saved-scene"], recipe=lab2.RECIPE, created_at="fixture")
        graph = lab2._annual_image(product).serialize()
        for field in ("saved-scene", "Collection.map", "reduce.median", "QA60", "bitwiseAnd", "B8", "B4", "B2", "Image.clip"):
            self.assertIn(field, graph)
        self.assertNotIn('"SCL"', graph)
        legacy = lab2._annual_image(product.model_copy(update={"recipe": lab2.SCL_RECIPE})).serialize()
        self.assertIn('"SCL"', legacy)

    def test_district_graph_uses_course_scale_and_excludes_nonpositive_land_use(self):
        product = AnnualEviProduct(id="fixture", spec={}, scenes={"count": 1, "min_cloud": 1, "max_cloud": 1},
                                   scene_ids=["saved-scene"], recipe=lab2.RECIPE, created_at="fixture")
        output = {"stats": {"paired": [{"code": 71, "mean": .49, "count": 31}]}, "scale_m": 10, "crs": "EPSG:4326"}
        with (
            TemporaryDirectory() as folder,
            patch.object(ee.data, "computeValue", side_effect=["Yuen Long District", output]) as compute,
            patch.object(ee.Image, "reduceRegion", autospec=True, side_effect=ee.Image.reduceRegion) as reduce_region,
        ):
            result = lab2.summarize_district(product, "Yuen Long", lab2.Lab2Store(Path(folder) / "test.db"))
        self.assertEqual(result.district, "Yuen Long District")
        self.assertEqual(result.rows[0].valid_pixels, 31)
        graph = compute.call_args.args[0].serialize()
        for field in (lab2.LAND_USE_ASSET, "Yuen Long District", "Reducer.group", "Reducer.mean", "Reducer.count", "Image.gt"):
            self.assertIn(field, graph)
        self.assertEqual(reduce_region.call_args.kwargs["scale"], 10)
        self.assertNotIn("crs", reduce_region.call_args.kwargs)
