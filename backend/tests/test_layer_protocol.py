"""Tests for Batch 1 layer data protocol: layer_kind, vector identity, real band names, legend sanitization, and errors."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ee

from backend.app.core.errors import WorkflowError
from backend.app.models.workbench import WorkbenchRun
from backend.app.models.workspace_assets import NewAsset
from backend.app.services import code_sandbox, layer_styles, workspace_assets
from backend.app.services.workbench_store import WorkbenchStore


class _DummyCtx:
    def __init__(self, store: WorkbenchStore, run: WorkbenchRun):
        self.store = store
        self.run = run


class LayerProtocolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = WorkbenchStore(Path(self.tmp.name) / "workbench.sqlite3")
        self.run = WorkbenchRun(
            id="a" * 32,
            message="test",
            created_at="2026-12-23T00:00:00Z",
            status="running",
        )
        self.store.save(self.run)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sanitize_legend_strips_title_placeholder_and_unwraps_items(self):
        self.assertEqual(code_sandbox.sanitize_legend({"title": "IOR Legend"}), {})
        self.assertEqual(
            code_sandbox.sanitize_legend({"title": "Land Use", "items": {"Forest": "00aa00", "Water": "#0000ff", "unit": "class"}}),
            {"Forest": "#00aa00", "Water": "#0000ff"},
        )
        self.assertEqual(
            code_sandbox.sanitize_legend({"Bad": "not-a-color", "Good": "rgb(10, 20, 30)"}),
            {"Good": "rgb(10, 20, 30)"},
        )

    def test_publish_vector_layer_preserves_feature_collection_identity(self):
        ctx = _DummyCtx(self.store, self.run)
        warnings = code_sandbox._publish_sandbox_layers(
            ctx,
            [
                {
                    "title": "研究区边界",
                    "image": {"result": "0", "values": {}},
                    "projection": {"result": "0", "values": {}},
                    "visualization": {},
                    "bands": [],
                    "bounds": [113.8, 22.1, 114.5, 22.6],
                    "focus": True,
                    "legend": {"title": "研究区边界"},
                    "asset_type": "FeatureCollection",
                    "layer_kind": "vector",
                    "vector_collection": {"result": "fc0", "values": {}},
                    "vector_style": {"color": "#e11d48", "width": 2.0, "fillColor": "#e11d48", "fillOpacity": 0.15, "pointSize": 4.0},
                }
            ],
        )
        self.assertEqual(warnings, [])
        self.assertEqual(len(self.run.layers), 1)
        layer = self.run.layers[0]
        self.assertEqual(layer.layer_kind, "vector")
        self.assertEqual(layer.asset_type, "FeatureCollection")
        self.assertEqual(layer.legend, {})
        self.assertEqual(layer.metadata["bands"], [])

        artifact = self.store.get_raster(self.run.id, "sandbox_layer_1")
        self.assertIsNotNone(artifact)
        self.assertEqual(artifact.asset_type, "FeatureCollection")
        self.assertEqual(artifact.vector_collection, {"result": "fc0", "values": {}})

        asset = workspace_assets.asset_add(
            self.store,
            NewAsset(ref="run_raster", run_id=self.run.id, output_id="sandbox_layer_1", save=True),
        )
        self.assertEqual(asset.kind, "vector")
        self.assertEqual(asset.metadata.get("asset_type"), "FeatureCollection")
        self.assertEqual(asset.metadata.get("layer_kind"), "vector")

        source = layer_styles.source_for(self.store, f"/api/workbench/runs/{self.run.id}/rasters/sandbox_layer_1")
        self.assertTrue(source.is_vector)
        prof = layer_styles.profile(self.store, source)
        self.assertEqual(prof["kind"], "vector")
        self.assertEqual(prof["layerKind"], "vector")
        self.assertEqual(prof["bands"], [])

    def test_publish_singleband_raster_preserves_real_band_name_and_class_metadata(self):
        ctx = _DummyCtx(self.store, self.run)
        code_sandbox._publish_sandbox_layers(
            ctx,
            [
                {
                    "title": "Iron Oxide Ratio (IOR)",
                    "image": {"result": "0", "values": {}},
                    "projection": {"result": "0", "values": {}},
                    "visualization": {"min": 0.5, "max": 2.5, "palette": ["ffffff", "ff0000"]},
                    "bands": ["IOR"],
                    "bounds": [113.8, 22.1, 114.5, 22.6],
                    "focus": True,
                    "legend": {},
                    "asset_type": "Image",
                    "layer_kind": "raster_singleband",
                },
                {
                    "title": "LUM_end2021_mode",
                    "image": {"result": "0", "values": {}},
                    "projection": {"result": "0", "values": {}},
                    "visualization": {},
                    "bands": ["b1"],
                    "bounds": [113.8, 22.1, 114.5, 22.6],
                    "focus": False,
                    "legend": {},
                    "asset_type": "Image",
                    "layer_kind": "raster_singleband",
                    "class_metadata": [
                        {"value": 1, "label": "Forest", "color": "#228b22"},
                        {"value": 2, "label": "Urban", "color": "#cc3333"},
                    ],
                },
            ],
        )
        ior_layer, lum_layer = self.run.layers
        self.assertEqual(ior_layer.layer_kind, "raster_singleband")
        self.assertEqual(ior_layer.metadata["bands"], ["IOR"])
        self.assertEqual(ior_layer.legend, {"0.5": "#ffffff", "2.5": "#ff0000"})

        ior_source = layer_styles.source_for(self.store, f"/api/workbench/runs/{self.run.id}/rasters/sandbox_layer_1")
        ior_profile = layer_styles.profile(self.store, ior_source)
        self.assertEqual(ior_profile["layerKind"], "raster_singleband")
        self.assertEqual(ior_profile["bands"], ["IOR"])
        self.assertTrue(ior_profile["discoverClasses"])

        lum_source = layer_styles.source_for(self.store, f"/api/workbench/runs/{self.run.id}/rasters/sandbox_layer_2")
        lum_profile = layer_styles.profile(self.store, lum_source)
        self.assertEqual(lum_profile["kind"], "categorical")
        self.assertEqual(len(lum_profile["classes"]), 2)
        self.assertEqual(lum_profile["classes"][0]["label"], "Forest")

    def test_style_request_supports_diverging_and_vector_modes(self):
        div_req = layer_styles.StyleRequest(mode="diverging", bands=["IOR"], minimum=-1.0, maximum=1.0)
        self.assertEqual(div_req.mode, "diverging")
        ocean_req = layer_styles.StyleRequest(mode="ocean", bands=["IOR"], reverse=True, stretch="p2_98")
        self.assertEqual(ocean_req.mode, "ocean")
        self.assertTrue(ocean_req.reverse)
        self.assertEqual(ocean_req.stretch, "p2_98")
        brand_req = layer_styles.StyleRequest(mode="brand", custom_colors={"1": "#1E9E63"}, hidden_values=[0])
        self.assertEqual(brand_req.custom_colors["1"], "#1E9E63")
        vec_req = layer_styles.StyleRequest(
            mode="vector",
            vector_style=layer_styles.VectorStyleSpec(
                color="#0F4C81", width=3, stroke_opacity=0.8, line_type="dashed",
                fill_color="#6AD4F5", fill_opacity=0.0, point_size=5,
            ),
        )
        self.assertEqual(vec_req.vector_style.fill_opacity, 0.0)
        self.assertEqual(vec_req.vector_style.line_type, "dashed")

    def test_gee_read_surfaces_concise_real_error(self):
        with patch.object(workspace_assets, "initialize_gee", return_value=None):
            with self.assertRaises(WorkflowError) as ctx:
                workspace_assets.gee_read(lambda: (_ for _ in ()).throw(ee.EEException("Image.select: Band pattern 'band' did not match any bands.")))
        self.assertIn("Band pattern 'band' did not match", str(ctx.exception))

    def test_sampling_roi_uses_artifact_bounds_when_regions_empty(self):
        ctx = _DummyCtx(self.store, self.run)
        code_sandbox._publish_sandbox_layers(
            ctx,
            [
                {
                    "title": "MODIS EVI median",
                    "image": {"result": "0", "values": {}},
                    "projection": {"result": "0", "values": {}},
                    "visualization": {"min": 0, "max": 6000},
                    "bands": ["EVI"],
                    "bounds": [15.0, 30.0, 16.0, 31.0],
                    "focus": True,
                    "legend": {},
                    "asset_type": "Image",
                    "layer_kind": "raster_singleband",
                }
            ],
        )
        artifact = self.store.get_raster(self.run.id, "sandbox_layer_1")
        self.assertEqual(artifact.bounds, (15.0, 30.0, 16.0, 31.0))
        source = layer_styles.source_for(self.store, f"/api/workbench/runs/{self.run.id}/rasters/sandbox_layer_1")
        captured = {}

        class _FakeGeom:
            pass

        class _FakeImage:
            def geometry(self):
                raise AssertionError("should not fall back to unbounded image.geometry() when artifact.bounds exists")

        with patch.object(ee.Geometry, "Rectangle", side_effect=lambda coords, **kw: captured.update({"coords": coords, "kw": kw}) or _FakeGeom()):
            roi = layer_styles._sampling_roi(self.store, source, _FakeImage())
        self.assertIsInstance(roi, _FakeGeom)
        self.assertEqual(captured["coords"], [15.0, 30.0, 16.0, 31.0])
        self.assertEqual(captured["kw"].get("geodesic"), False)
        self.store.save(self.run)
        legacy = layer_styles.source_for(self.store, source.id)
        legacy.artifact.bounds = None
        with patch.object(ee.Geometry, "Rectangle", return_value="legacy") as rectangle:
            self.assertEqual(layer_styles._sampling_roi(self.store, legacy, _FakeImage()), "legacy")
            self.assertEqual(rectangle.call_args.args[0], captured["coords"])



if __name__ == "__main__":
    unittest.main()
