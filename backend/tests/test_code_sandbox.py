"""Unit tests for the Earth Engine Python code sandbox, layer delivery, isolation, and recovery loop."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from backend.app.agents import workbench
from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AnalysisPlan, RasterArtifact, RasterPartRecord
from backend.app.models.workbench import TaskLayer, TaskTable, WorkbenchRequest
from backend.app.models.workspace_assets import DrawingFeature, DrawingSnapshot, GeometryInput, NewAsset
from backend.app.services import code_sandbox, workspace_assets
from backend.app.services.workbench_store import WorkbenchStore


STUB_EE_MODULE = """
import time

class _StubBounds:
    def __init__(self, coords, delay=0.0, fail=False):
        self._coords = coords
        self._delay = delay
        self._fail = fail
    def coordinates(self):
        return self
    def getInfo(self):
        if self._delay:
            time.sleep(self._delay)
        if self._fail:
            raise RuntimeError("User memory limit exceeded.")
        return [self._coords]

class Geometry:
    def __init__(self, coords=None, delay=0.0, fail=False):
        if isinstance(coords, dict):
            self.geojson = coords
            self._coords = [[27.0, -30.7], [29.5, -30.7], [29.5, -28.5], [27.0, -28.5], [27.0, -30.7]]
        else:
            self.geojson = None
            self._coords = coords or [[27.0, -30.7], [29.5, -30.7], [29.5, -28.5], [27.0, -28.5], [27.0, -30.7]]
        self._delay = delay
        self._fail = fail
    def bounds(self, *args, **kwargs):
        return _StubBounds(self._coords, delay=self._delay, fail=self._fail)

class Feature:
    def __init__(self, geom=None, props=None):
        self._geom = geom or Geometry()
        self.props = props or {}
    def geometry(self, *args, **kwargs):
        return self._geom

class Image:
    def __init__(self, name="stub_img", geom=None):
        self.name = name.name if isinstance(name, Image) else name
        self._geom = geom or Geometry()
    def geometry(self):
        return self._geom

class FeatureCollection:
    def __init__(self, features=None, geom=None, fail_style=False):
        self.features = features or []
        self._geom = geom or Geometry()
        self._fail_style = fail_style
    def geometry(self, *args, **kwargs):
        return self._geom
    def style(self, **kwargs):
        if self._fail_style:
            raise ValueError("style failure")
        return Image(name=f"styled:{kwargs.get('color')}", geom=self._geom)

class ImageCollection:
    def __init__(self, asset_id="stub_ic"):
        self.asset_id = asset_id

class Projection:
    def __init__(self, crs):
        self.crs = crs

class _Serializer:
    @staticmethod
    def encode(obj):
        if isinstance(obj, Image):
            return {"type": "Image", "name": obj.name}
        if isinstance(obj, FeatureCollection):
            return {"type": "FeatureCollection", "count": len(obj.features)}
        if isinstance(obj, Projection):
            return {"type": "Projection", "crs": obj.crs}
        raise TypeError(f"Cannot serialize {type(obj).__name__}")

class _Deserializer:
    @staticmethod
    def decode(payload):
        if isinstance(payload, dict) and payload.get("type") == "Image":
            return Image(name=payload.get("name", "decoded"))
        raise TypeError(f"Cannot decode {payload!r}")

serializer = _Serializer()
deserializer = _Deserializer()

def Initialize(*args, **kwargs):
    return None
"""

STUB_GOOGLE_AUTH = """
class Credentials:
    def __init__(self, token):
        self.token = token
"""


class CodeSandboxTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkbenchStore(Path(temporary.name) / "sandbox.sqlite3")

    def test_sandbox_enabled_respects_auth_mode_and_explicit_override(self):
        with patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local"}, clear=False):
            with patch.dict("os.environ", {"WORKBENCH_CODE_SANDBOX_ENABLED": ""}):
                self.assertTrue(code_sandbox.sandbox_enabled())
        with patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "google", "WORKBENCH_CODE_SANDBOX_ENABLED": ""}, clear=False):
            self.assertFalse(code_sandbox.sandbox_enabled())
        with patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "google", "WORKBENCH_CODE_SANDBOX_ENABLED": "1"}, clear=False):
            self.assertTrue(code_sandbox.sandbox_enabled())
        with patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "0"}, clear=False):
            self.assertFalse(code_sandbox.sandbox_enabled())

    def test_static_verify_keeps_baseline_guards_and_drops_gee_specific_rules(self):
        # Baseline safety checks remain enforced
        self.assertTrue(any("SyntaxError" in m for m in code_sandbox.static_verify_code("def broken(:")))
        self.assertTrue(any("geemap" in m for m in code_sandbox.static_verify_code("import geemap\nprint(1)")))
        self.assertTrue(any("subprocess" in m for m in code_sandbox.static_verify_code("import subprocess\nprint(1)")))
        self.assertTrue(any("os.system" in m for m in code_sandbox.static_verify_code("os.system('ls')")))
        self.assertTrue(any("Map." in m for m in code_sandbox.static_verify_code("Map.addLayer(img)")))

        # Dataset/API-specific patterns are left to runtime execution + recovery loop
        for snippet in (
            "c = ee.Classifier.svm()",
            "img.reduceRegion(tileScale=32)",
            "ee.ImageCollection('LANDSAT/LC08/C02/T1_L2').first().select(['B2', 'B3'])",
            "p = col.median().projection()",
            "gsw = ee.Image('JRC/GSW1_4/GlobalSurfaceWater').select('occurrence').eq(0)",
        ):
            self.assertEqual(code_sandbox.static_verify_code(snippet), [], f"Unexpected static block on: {snippet}")

    def test_runtime_verify_handles_workbench_and_eval_modes(self):
        err_res = code_sandbox.SandboxRunResult(stdout="", stderr="EEException: bad band", returncode=1, seconds=1.2)
        self.assertTrue(code_sandbox.runtime_verify_output(err_res, expected_output="number", attempt=1, max_attempts=3))

        empty_res = code_sandbox.SandboxRunResult(stdout="", stderr="", returncode=0, seconds=0.5)
        self.assertTrue(code_sandbox.runtime_verify_output(empty_res, expected_output="number", attempt=1, max_attempts=3))

        # Layer-only delivery is valid in workbench mode
        layer_only = code_sandbox.SandboxRunResult(
            stdout="", stderr="", returncode=0, seconds=0.8, layers=[{"title": "Lesotho"}]
        )
        self.assertEqual(code_sandbox.runtime_verify_output(layer_only, expected_output="summary", attempt=1, max_attempts=3), [])

        zero_res = code_sandbox.SandboxRunResult(stdout="0.0", stderr="", returncode=0, seconds=0.5)
        # Eval mode guards against first-attempt silent zero
        self.assertTrue(
            code_sandbox.runtime_verify_output(zero_res, expected_output="number", attempt=1, max_attempts=3, mode="eval")
        )
        self.assertEqual(
            code_sandbox.runtime_verify_output(zero_res, expected_output="number", attempt=3, max_attempts=3, mode="eval"),
            [],
        )
        # Workbench mode allows legitimate zero without forcing retry
        self.assertEqual(
            code_sandbox.runtime_verify_output(zero_res, expected_output="number", attempt=1, max_attempts=3, mode="workbench"),
            [],
        )

    def test_sandbox_env_whitelist_strips_backend_secrets(self):
        with patch.dict(
            "os.environ",
            {
                "PATH": "/usr/bin",
                "DEEPSEEK_API_KEY": "sk-secret",
                "ATLASCLOUD_API_KEY": "atlas-secret",
                "GEMINI_API_KEY": "gemini-secret",
                "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/adc.json",
            },
            clear=True,
        ):
            env_with_token = code_sandbox._build_sandbox_env("bearer-xyz")
            self.assertEqual(env_with_token["GEE_SANDBOX_TOKEN"], "bearer-xyz")
            self.assertNotIn("DEEPSEEK_API_KEY", env_with_token)
            self.assertNotIn("ATLASCLOUD_API_KEY", env_with_token)
            self.assertNotIn("GEMINI_API_KEY", env_with_token)
            self.assertNotIn("GOOGLE_APPLICATION_CREDENTIALS", env_with_token)

            env_local = code_sandbox._build_sandbox_env(None)
            self.assertNotIn("GEE_SANDBOX_TOKEN", env_local)
            self.assertEqual(env_local["GOOGLE_APPLICATION_CREDENTIALS"], "/tmp/adc.json")

    def test_runner_top_level_execution_token_clearing_and_defensive_emit_layer(self):
        with TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            (tmp_path / "ee.py").write_text(STUB_EE_MODULE, encoding="utf-8")
            (tmp_path / "google" / "oauth2").mkdir(parents=True)
            (tmp_path / "google" / "__init__.py").write_text("", encoding="utf-8")
            (tmp_path / "google" / "oauth2" / "__init__.py").write_text("", encoding="utf-8")
            (tmp_path / "google" / "oauth2" / "credentials.py").write_text(STUB_GOOGLE_AUTH, encoding="utf-8")

            user_code = '''from __future__ import annotations
import os

multiline = """line1
line2"""
assert multiline == "line1\\nline2"
assert "GEE_SANDBOX_TOKEN" not in os.environ

# Test load_asset across modalities + unauthorized rejection
poly = load_asset("poly_1")
assert isinstance(poly, ee.Geometry)
assert poly.geojson["type"] == "Polygon"

multi = load_asset("sketch_layer")
assert isinstance(multi, ee.FeatureCollection)
assert len(multi.features) == 2 and multi.features[0].props["name"] == "Area A"

prev_img = load_asset("prev_sandbox_layer_1")
assert isinstance(prev_img, ee.Image) and prev_img.name == "prev_ndvi"

tbl = load_asset("prev_table-1")
assert tbl["headers"] == ["Metric", "Value"]

try:
    load_asset("unauthorized_999")
    raise AssertionError("Should have rejected unauthorized asset_id")
except KeyError as exc:
    assert "not authorized" in str(exc)

lesotho = ee.FeatureCollection()
roads_reuse = ee.FeatureCollection(geom=ee.Geometry(fail=True))
slow_geom = ee.Geometry(delay=2.0)
bad_style_fc = ee.FeatureCollection(fail_style=True)

emit_layer("Lesotho Boundary", lesotho, vis_params={"color": "ff0000"})
emit_layer("Lesotho Roads Reused Bounds", roads_reuse)
emit_layer("Slow Layer", ee.Image(), region=slow_geom)
emit_layer("Wrong Type", ee.ImageCollection())
emit_layer("Broken Style", bad_style_fc)
emit_table("Summary", ["Country", "Area_km2"], [["Lesotho", 30355]])
emit_answer(30355, unit="km²", label="Area")
print("Lesotho area: 30355 km2")
'''
            user_script = tmp_path / "user_script.py"
            out_json = tmp_path / "out.json"
            inputs_json = tmp_path / "inputs.json"
            runner = tmp_path / "_runner.py"
            inputs_json.write_text(
                json.dumps({
                    "poly_1": {"type": "geometry", "geojson": {"type": "Polygon", "coordinates": [[[114.1, 22.2], [114.2, 22.2], [114.2, 22.3], [114.1, 22.2]]]}},
                    "sketch_layer": {
                        "type": "feature_collection",
                        "features": [
                            {"id": "a" * 32, "name": "Area A", "geometry": {"type": "Point", "coordinates": [114.15, 22.25]}},
                            {"id": "b" * 32, "name": "Area B", "geometry": {"type": "Point", "coordinates": [114.18, 22.28]}},
                        ],
                    },
                    "prev_sandbox_layer_1": {"type": "run_raster", "image": {"type": "Image", "name": "prev_ndvi"}, "bands": ["NDVI"]},
                    "prev_table-1": {"type": "table", "title": "Prev", "headers": ["Metric", "Value"], "rows": [["NDVI", 0.65]]},
                }),
                encoding="utf-8",
            )
            user_script.write_text(user_code, encoding="utf-8")
            runner.write_text(
                code_sandbox._build_runner_source(
                    user_script_path=user_script,
                    out_json_path=out_json,
                    inputs_json_path=inputs_json,
                    project_id="test-project",
                    use_bearer_token=True,
                    assets_json="[]",
                    bounds_timeout=0.15,
                ),
                encoding="utf-8",
            )

            env = code_sandbox._build_sandbox_env("secret-token-123")
            proc = subprocess.run([sys.executable, str(runner)], capture_output=True, text=True, timeout=10, env=env)
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
            self.assertIn("Lesotho area: 30355 km2", proc.stdout)

            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["answer"], 30355)
            self.assertEqual(payload["answer_unit"], "km²")
            self.assertEqual(payload["answer_label"], "Area")
            self.assertEqual(len(payload["tables"]), 1)
            self.assertIn("bounds_seconds", payload)
            self.assertIn("import_ee_seconds", payload)
            self.assertIn("ee_init_seconds", payload)
            # Valid layer + reused-bounds FC layer + timed-out-bounds layer saved; wrong type & broken style skipped
            self.assertEqual(len(payload["layers"]), 3)
            self.assertEqual(payload["layers"][0]["title"], "Lesotho Boundary")
            self.assertTrue(payload["layers"][0]["focus"])
            self.assertIsNotNone(payload["layers"][0]["bounds"])
            self.assertEqual(payload["layers"][1]["title"], "Lesotho Roads Reused Bounds")
            self.assertEqual(payload["layers"][1]["bounds"], payload["layers"][0]["bounds"])
            self.assertTrue(payload["layers"][1]["focus"])
            self.assertEqual(payload["layers"][2]["title"], "Slow Layer")
            self.assertIsNone(payload["layers"][2]["bounds"])
            self.assertFalse(payload["layers"][2]["focus"])
            self.assertTrue(any("timed out" in w for w in payload["warnings"]))
            self.assertTrue(any("Wrong Type" in w for w in payload["warnings"]))
            self.assertTrue(any("Broken Style" in w for w in payload["warnings"]))

    def test_primary_result_does_not_extract_diagnostic_numbers(self):
        result = code_sandbox.SandboxRunResult(stdout="scenes: 12", stderr="", returncode=0, seconds=1)
        self.assertIsNone(code_sandbox._primary_result(result, "number"))
        result.stdout = "1.23e-3"
        self.assertAlmostEqual(code_sandbox._primary_result(result, "number").value, 0.00123)
        result.answer = 0
        self.assertEqual(code_sandbox._primary_result(result, "number").value, 0)
        for invalid in (float("nan"), float("inf"), True, {}):
            result.answer = invalid
            self.assertIsNone(code_sandbox._primary_result(result, "number"))

    def test_resolve_model_for_attempt_supports_tiered_escalation(self):
        with patch.dict("os.environ", {"WORKBENCH_SANDBOX_MODEL": "deepseek-flash", "WORKBENCH_SANDBOX_MODEL_TIERS": ""}, clear=False):
            self.assertEqual(code_sandbox.resolve_model_for_attempt(1).model, "deepseek-flash")
            self.assertEqual(code_sandbox.resolve_model_for_attempt(3).model, "deepseek-flash")

        with patch.dict(
            "os.environ",
            {"WORKBENCH_SANDBOX_MODEL_TIERS": "deepseek-flash, deepseek-flash, deepseek-reasoner"},
            clear=False,
        ):
            self.assertEqual(code_sandbox.resolve_model_for_attempt(1).model, "deepseek-flash")
            self.assertEqual(code_sandbox.resolve_model_for_attempt(2).model, "deepseek-flash")
            self.assertEqual(code_sandbox.resolve_model_for_attempt(3).model, "deepseek-reasoner")
            self.assertEqual(code_sandbox.resolve_model_for_attempt(5).model, "deepseek-reasoner")

    def test_execute_code_sandbox_recovers_publishes_layers_and_respects_mode(self):
        run = workbench.new_run(WorkbenchRequest(message="Compute Lesotho road density and show map"), self.store)
        req = code_sandbox.CodeSandboxRequest(objective="Compute Lesotho road density", expected_output="summary")

        llm_outputs = [
            ("```python\nMap.addLayer(img)\n```", 100),                  # Attempt 1: caught by baseline static check
            ("```python\nprint(x / 0)\n```", 120),                      # Attempt 2: fails at runtime
            ("```python\nprint('Lesotho road density: 0.42 km/km2')\n```", 130),  # Attempt 3: succeeds
        ]
        subprocess_results = [
            code_sandbox.SandboxRunResult(stdout="", stderr="ZeroDivisionError", returncode=1, seconds=0.4),
            code_sandbox.SandboxRunResult(
                stdout="Lesotho road density: 0.42 km/km2",
                answer=0.42, answer_unit="km/km²", answer_label="Density",
                stderr="",
                returncode=0,
                seconds=2.3,
                layers=[
                    {
                        "title": "Lesotho NDVI",
                        "image": {"type": "Image", "name": "ndvi"},
                        "projection": {"type": "Projection", "crs": "EPSG:4326"},
                        "visualization": {"min": 0, "max": 1, "palette": ["ffffff", "008000"]},
                        "bands": ["NDVI"],
                        "bounds": [27.0, -30.7, 29.5, -28.5],
                        "focus": True,
                        "legend": {},
                    }
                ],
            ),
        ]

        with (
            patch.dict(
                "os.environ",
                {
                    "WORKBENCH_AUTH_MODE": "local",
                    "WORKBENCH_CODE_SANDBOX_ENABLED": "1",
                    "WORKBENCH_SANDBOX_MODE": "workbench",
                    "WORKBENCH_SANDBOX_MODEL_TIERS": "deepseek-flash,deepseek-flash,deepseek-reasoner",
                },
            ),
            patch.object(workbench, "choose_tool", return_value=("run_gee_python", req, 50)),
            patch.object(code_sandbox, "current_project", return_value="test-project"),
            patch.object(code_sandbox, "_call_code_llm", side_effect=llm_outputs) as llm_mock,
            patch.object(
                code_sandbox,
                "_call_synthesis_llm",
                return_value=(
                    {
                        "reply": "莱索托路网密度约为 0.42 km/km²，左侧已叠加 Lesotho NDVI 图层供查看。",
                        "suggested_next_steps": ["按道路等级统计莱索托路网长度", "计算莱索托境内的平均高程"],
                    },
                    90,
                ),
            ) as synth_mock,
            patch.object(code_sandbox, "run_ee_subprocess", side_effect=subprocess_results) as exec_mock,
        ):
            workbench.execute_run(run, self.store)

        self.assertEqual(run.status, "complete")
        self.assertEqual(run.action, "run_gee_python")
        # Workbench mode uses synthesized collaborator reply + suggested_next_steps
        self.assertIn("0.42 km/km²", run.reply)
        primary = self.store.get(run.id).primary_result
        self.assertEqual((primary.value, primary.unit, primary.label, primary.source),
                         (0.42, "km/km²", "Density", "emit_answer"))
        self.assertEqual(run.suggested_next_steps, ["按道路等级统计莱索托路网长度", "计算莱索托境内的平均高程"])
        self.assertEqual(synth_mock.call_count, 1)
        self.assertEqual(run.model_calls, 5)
        self.assertEqual(run.total_tokens, 490)
        self.assertEqual(exec_mock.call_count, 2)
        # Verify tier escalation reached attempt 3
        self.assertEqual(llm_mock.call_args_list[0].kwargs["model_config"].model, "deepseek-flash")
        self.assertEqual(llm_mock.call_args_list[2].kwargs["model_config"].model, "deepseek-reasoner")
        # Verify layer published into WorkbenchStore and attached to run.layers
        self.assertEqual(len(run.layers), 1)
        self.assertEqual(run.layers[0].title, "Lesotho NDVI")
        self.assertTrue(run.layers[0].focus)
        self.assertEqual(run.layers[0].bounds, (27.0, -30.7, 29.5, -28.5))
        self.assertEqual(run.layers[0].legend, {"0": "#ffffff", "1": "#008000"})
        saved_raster = self.store.get_raster(run.id, "sandbox_layer_1")
        self.assertIsNotNone(saved_raster)
        self.assertEqual(saved_raster.visualization, {"min": 0, "max": 1, "palette": ["ffffff", "008000"]})

    def test_execute_code_sandbox_eval_mode_formats_numeric_answer_and_bypasses_synthesis(self):
        run = workbench.new_run(WorkbenchRequest(message="Compute rainfall mean"), self.store)
        req = code_sandbox.CodeSandboxRequest(objective="Compute rainfall mean", expected_output="number")
        with (
            patch.dict(
                "os.environ",
                {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1", "WORKBENCH_SANDBOX_MODE": "eval"},
            ),
            patch.object(workbench, "choose_tool", return_value=("run_gee_python", req, 20)),
            patch.object(code_sandbox, "current_project", return_value="test-project"),
            patch.object(code_sandbox, "_call_code_llm", return_value=("```python\nprint(158.897)\n```", 80)),
            patch.object(code_sandbox, "_call_synthesis_llm") as synth_mock,
            patch.object(
                code_sandbox,
                "run_ee_subprocess",
                return_value=code_sandbox.SandboxRunResult(stdout="158.897", stderr="", returncode=0, seconds=1.0),
            ),
        ):
            workbench.execute_run(run, self.store)

        self.assertEqual(run.status, "complete")
        self.assertEqual(run.reply, "Answer: 158.897")
        self.assertEqual(run.suggested_next_steps, [])
        self.assertEqual(synth_mock.call_count, 0)

    def test_synthesis_failure_gracefully_falls_back_to_raw_stdout(self):
        run = workbench.new_run(WorkbenchRequest(message="Compute area"), self.store)
        req = code_sandbox.CodeSandboxRequest(objective="Compute area", expected_output="summary")
        with (
            patch.dict(
                "os.environ",
                {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1", "WORKBENCH_SANDBOX_MODE": "workbench"},
            ),
            patch.object(workbench, "choose_tool", return_value=("run_gee_python", req, 20)),
            patch.object(code_sandbox, "current_project", return_value="test-project"),
            patch.object(code_sandbox, "_call_code_llm", return_value=("```python\nprint('Area: 64.06 km2')\n```", 80)),
            patch.object(code_sandbox, "_call_synthesis_llm", side_effect=RuntimeError("timeout")),
            patch.object(
                code_sandbox,
                "run_ee_subprocess",
                return_value=code_sandbox.SandboxRunResult(stdout="Area: 64.06 km2", stderr="", returncode=0, seconds=1.0),
            ),
        ):
            workbench.execute_run(run, self.store)

        self.assertEqual(run.status, "complete")
        self.assertEqual(run.reply, "Area: 64.06 km2")
        self.assertEqual(run.suggested_next_steps, [])

    def test_registered_workflow_analysis_plan_passes_through_authorize_plan(self):
        bad_viewport_plan = AnalysisPlan.model_validate({
            "regions": [],
            "viewport_quote": "fabricated viewport quote not in message",
            "steps": [
                {"id": "e", "op": "raster", "dataset": "srtm", "bands": ["elevation"]},
                {"id": "s", "op": "stats", "raster": "e", "bands": ["elevation"], "metrics": ["mean"], "scale": 30},
            ],
        })
        run = workbench.new_run(WorkbenchRequest(message="Run Lab 2 workflow"), self.store)
        with patch.object(
            workbench,
            "choose_tool",
            side_effect=[
                ("registered_workflow", workbench.RegisteredWorkflow(reference="Lab 2"), 20),
                ("execute_analysis_plan", bad_viewport_plan, 30),
            ],
        ):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "needs_input")
        self.assertEqual(run.error_code, "region_required")

    def test_error_summary_preserves_user_script_tail_over_runpy_header(self):
        self.assertEqual(code_sandbox.SandboxModelConfig().max_tokens, 16384)
        long_tb = (
            "Execution error:\n"
            + "Traceback (most recent call last):\n"
            + '  File "/tmp/gee_sandbox_abc/_runner.py", line 133, in <module>\n'
            + "    runpy.run_path('/tmp/gee_sandbox_abc/user_script.py', init_globals=_SANDBOX_GLOBALS)\n"
            + '  File "<frozen runpy>", line 294, in run_path\n'
            + ("    " + "x" * 120 + "\n") * 4
            + '  File "/tmp/gee_sandbox_abc/user_script.py", line 42, in <module>\n'
            + "    val = col.reduceRegion().getInfo()\n"
            + "ee.ee_exception.EEException: User memory limit exceeded.\n"
        )
        summary = code_sandbox._error_summary(long_tb, limit=200)
        self.assertIn("user_script.py", summary)
        self.assertIn("User memory limit exceeded.", summary)
        self.assertNotIn("_runner.py", summary)

    def test_build_sandbox_assets_cards_omit_raw_vertices_and_include_last_turn_outputs(self):
        # 1. User drawing with polygon vertices
        drawing = DrawingSnapshot(
            layer_id="1" * 32,
            revision="2" * 32,
            scope="feature",
            features=[
                DrawingFeature(
                    id="3" * 32,
                    name="多边形 1",
                    geometry=GeometryInput(
                        type="polygon",
                        vertices=[(114.10, 22.25), (114.20, 22.25), (114.20, 22.35), (114.10, 22.35)],
                    ),
                )
            ],
        )
        poly_asset = workspace_assets.asset_add(
            self.store, NewAsset(ref="drawing", title="草图 / 多边形 1", save=False, drawing=drawing)
        )

        # 2. Previous turn with sandbox_layer_1 + table-1
        prev_run = workbench.new_run(WorkbenchRequest(message="Compute NDVI"), self.store)
        artifact = RasterArtifact(
            id="sandbox_layer_1",
            title="HK NDVI",
            dataset="Google Earth Engine (Python Sandbox)",
            bands=["NDVI"],
            regions=[],
            parts=[RasterPartRecord(label="sandbox", image={"type": "Image", "name": "hk_ndvi"})],
            projection={"type": "Projection", "crs": "EPSG:4326"},
            visualization={"min": 0, "max": 1},
        )
        self.store.save_raster(prev_run.id, artifact)
        prev_run.layers.append(
            TaskLayer(
                kind="raster",
                title="HK NDVI",
                url=f"/api/workbench/runs/{prev_run.id}/rasters/sandbox_layer_1",
                bounds=(113.8, 22.1, 114.5, 22.6),
            )
        )
        prev_run.tables.append(
            TaskTable(id="table-1", title="NDVI Stats", headers=["Metric", "Value"], rows=[["Mean", 0.52]], sources=["GEE"])
        )
        self.store.save(prev_run)

        # Verify frontend's auto asset registration for sandbox_layer_1 succeeds
        linked_asset = workspace_assets.asset_add(
            self.store, NewAsset(ref="run_raster", run_id=prev_run.id, output_id="sandbox_layer_1", save=False)
        )
        self.assertEqual(linked_asset.kind, "raster")

        cards, inputs = code_sandbox.build_sandbox_assets(self.store, [poly_asset], [prev_run])
        cards_json = json.dumps(cards, ensure_ascii=False)
        # Prompt cards have bounds but NEVER raw vertices or serialized image JSON
        self.assertNotIn("vertices", cards_json)
        self.assertNotIn("hk_ndvi", cards_json)
        card_by_id = {c["asset_id"]: c for c in cards}
        self.assertIn(poly_asset.id, card_by_id)
        self.assertEqual(card_by_id[poly_asset.id]["return_type"], "ee.Geometry")
        self.assertEqual(card_by_id[poly_asset.id]["bounds"], [114.1, 22.25, 114.2, 22.35])
        self.assertIn("prev_sandbox_layer_1", card_by_id)
        self.assertEqual(card_by_id["prev_sandbox_layer_1"]["source"], "last_turn_output")
        self.assertEqual(card_by_id["prev_sandbox_layer_1"]["return_type"], "ee.Image")
        self.assertIn("prev_table-1", card_by_id)
        self.assertEqual(card_by_id["prev_table-1"]["return_type"], "dict")
        # Read-only inputs sidecar carries real geometry + serialized image + table rows
        self.assertEqual(inputs[poly_asset.id]["type"], "geometry")
        self.assertEqual(inputs["prev_sandbox_layer_1"]["image"], {"type": "Image", "name": "hk_ndvi"})
        self.assertEqual(inputs["prev_table-1"]["rows"], [["Mean", 0.52]])

    def test_large_vector_describe_asset_skips_full_geometry_bounds(self):
        with patch.object(workspace_assets, "initialize_gee"), patch.object(
            workspace_assets.ee.data,
            "getAsset",
            return_value={"type": "TABLE", "id": "projects/sat-io/open-datasets/GRIP4/Africa", "name": "projects/earthengine-legacy/assets/projects/sat-io/open-datasets/GRIP4/Africa"},
        ):
            asset = workspace_assets.asset_add(
                self.store, NewAsset(ref="gee", gee_id="projects/sat-io/open-datasets/GRIP4/Africa", save=False)
            )

        class _FakeHugeFC:
            def limit(self, n):
                return self
            def getInfo(self):
                return {"features": [{"properties": {"GP_RTP": 1, "Shape_Leng": 12.3}}]}
            def size(self):
                class _Size:
                    def getInfo(self_inner):
                        return 1_532_578
                return _Size()
            def geometry(self, *args, **kwargs):
                raise AssertionError("Should not call geometry() on huge FeatureCollection")

        with (
            patch.object(workspace_assets, "initialize_gee"),
            patch.object(workspace_assets.ee, "FeatureCollection", return_value=_FakeHugeFC()),
        ):
            details = workspace_assets.describe_asset(self.store, asset.id)

        self.assertIsNone(details["bounds"])
        self.assertEqual(details["feature_count"], 1_532_578)
        self.assertEqual(details["fields"], ["GP_RTP", "Shape_Leng"])

        # Also verify gee_read surfaces clear memory limit error
        with patch.object(workspace_assets, "initialize_gee"):
            def _boom():
                raise workspace_assets.ee.EEException("User memory limit exceeded.")
            with self.assertRaises(WorkflowError) as ctx_err:
                workspace_assets.gee_read(_boom)
            self.assertEqual(ctx_err.exception.code, "gee_memory_limit")

    def test_single_track_routing_hides_legacy_ee_actions_and_supports_rollback_switch(self):
        captured: list[tuple[set[str], str]] = []

        def fake_choose(actions, tools, system, message, details, **kwargs):
            captured.append((set(actions.keys()), system))
            return "run_gee_python", code_sandbox.CodeSandboxRequest(objective="Compute NDVI"), 25

        run = workbench.new_run(WorkbenchRequest(message="算一下这个多边形范围内的ndvi值"), self.store)
        ctx = workbench.RunContext(run, self.store)

        # 1. Default mode (sandbox ON, WORKBENCH_LEGACY_EE_ROUTING unset): single-track routing
        with (
            patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1", "WORKBENCH_LEGACY_EE_ROUTING": ""}),
            patch.object(workbench, "choose_tool", side_effect=fake_choose),
        ):
            self.assertTrue(workbench.single_track_routing_enabled())
            workbench._dispatch(ctx, {}, [])
            workbench._dispatch(ctx, {"map_layers": {"L1": {"title": "NDVI"}}}, [])

        base_actions, base_sys = captured[0]
        display_actions, _ = captured[1]
        self.assertEqual(
            base_actions,
            {"run_gee_python", "answer_direct", "workspace_help", "inspect_assets", "research_gee", "clarify", "registered_workflow"},
        )
        self.assertNotIn("execute_analysis_plan", base_actions)
        self.assertNotIn("show_map", base_actions)
        self.assertNotIn("find_event_and_show", base_actions)
        self.assertNotIn("research_and_show_map", base_actions)
        self.assertIn("raster_display", display_actions)
        self.assertNotIn("execute_analysis_plan", base_sys)

        # 2. Rollback switch ON: legacy EE actions restored
        captured.clear()
        with (
            patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1", "WORKBENCH_LEGACY_EE_ROUTING": "1"}),
            patch.object(workbench, "choose_tool", side_effect=fake_choose),
        ):
            self.assertFalse(workbench.single_track_routing_enabled())
            workbench._dispatch(ctx, {}, [])
        self.assertIn("execute_analysis_plan", captured[0][0])
        self.assertIn("run_gee_python", captured[0][0])

        # 3. Sandbox OFF (e.g. production google mode): safely falls back to legacy routing
        captured.clear()
        with (
            patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "google", "WORKBENCH_CODE_SANDBOX_ENABLED": "0", "WORKBENCH_LEGACY_EE_ROUTING": ""}),
            patch.object(workbench, "choose_tool", side_effect=fake_choose),
        ):
            self.assertFalse(workbench.single_track_routing_enabled())
            workbench._dispatch(ctx, {}, [])
        self.assertIn("execute_analysis_plan", captured[0][0])
        self.assertNotIn("run_gee_python", captured[0][0])

    def test_build_sandbox_assets_parents_newest_first_and_distinguishes_inherited_refs(self):
        drawing = DrawingSnapshot(
            layer_id="a" * 32,
            revision="b" * 32,
            scope="feature",
            features=[
                DrawingFeature(
                    id="c" * 32,
                    name="多边形 1",
                    geometry=GeometryInput(type="polygon", vertices=[(114.1, 22.2), (114.2, 22.2), (114.2, 22.3)]),
                )
            ],
        )
        poly = workspace_assets.asset_add(
            self.store, NewAsset(ref="drawing", title="多边形 1", save=False, drawing=drawing)
        )
        # Turn 1 (older): attached poly, produced table-old
        turn1 = workbench.new_run(WorkbenchRequest(message="求中心", asset_ids=[poly.id]), self.store)
        turn1.tables.append(TaskTable(id="table-old", title="Old", headers=["A"], rows=[[1]], sources=["GEE"]))
        self.store.save(turn1)

        # Turn 2 (newer): failed/clarify with no outputs and no explicit refs
        turn2 = workbench.new_run(WorkbenchRequest(message="追问", parent_run_id=turn1.id), self.store)
        self.store.save(turn2)

        # parents from _conversation is newest-first: [turn2, turn1]
        cards, inputs = code_sandbox.build_sandbox_assets(self.store, [], [turn2, turn1])
        card_by_id = {c["asset_id"]: c for c in cards}
        self.assertIn("prev_table-old", card_by_id)
        self.assertEqual(card_by_id["prev_table-old"]["source"], "last_turn_output")
        self.assertIn(poly.id, card_by_id)
        self.assertEqual(card_by_id[poly.id]["source"], "last_turn_reference")
        self.assertIn(poly.id, inputs)

        # If user attaches a new asset explicitly, explicit_reference is distinguished from last_turn_reference
        cards2, _ = code_sandbox.build_sandbox_assets(self.store, [poly], [turn2, turn1])
        self.assertEqual({c["asset_id"]: c["source"] for c in cards2}[poly.id], "explicit_reference")

    def test_staging_api_key_middleware_allows_direct_requests_only_when_configured(self):
        import asyncio
        from cryptography.fernet import Fernet
        from starlette.responses import JSONResponse
        from backend.app.api.workspace_access import WorkspaceAccessMiddleware
        from backend.app.services.earth_engine import current_project, scope_key, scoped_tile_headers
        from backend.app.services.workbench_auth import AccountStore, GoogleConfig

        with TemporaryDirectory() as tmp:
            cfg = GoogleConfig("cid", "csec", "https://staging.example.com/api/auth/google/callback", Fernet(Fernet.generate_key()))
            accounts = AccountStore(cfg, Path(tmp))

            async def inner_app(scope, receive, send):
                resp = JSONResponse({
                    "path": scope["path"],
                    "scope_key": scope_key(),
                    "project": current_project(),
                    "auth": scoped_tile_headers(),
                })
                await resp(scope, receive, send)

            mw = WorkspaceAccessMiddleware(inner_app, accounts)

            def call_mw(method: str, path: str, headers: list[tuple[bytes, bytes]]):
                sent: list[dict] = []
                scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "headers": headers, "state": {}}

                async def receive():
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def send(msg):
                    sent.append(msg)

                asyncio.run(mw(scope, receive, send))
                status = next(m["status"] for m in sent if m["type"] == "http.response.start")
                body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
                return status, json.loads(body.decode())

            # 1. Disabled by default (production safety)
            with patch.dict("os.environ", {"WORKBENCH_STAGING_API_KEY": ""}, clear=False):
                status, _ = call_mw("POST", "/api/workbench/runs", [(b"authorization", b"Bearer test-key")])
                self.assertEqual(status, 401)

            # 2. Wrong key rejected
            with patch.dict("os.environ", {"WORKBENCH_STAGING_API_KEY": "real-staging-secret"}, clear=False):
                status, _ = call_mw("POST", "/api/workbench/runs", [(b"authorization", b"Bearer wrong-secret")])
                self.assertEqual(status, 401)

                # 3. Valid key + X-GEE-Access-Token bypasses Cookie & Origin cleanly
                status, data = call_mw(
                    "POST",
                    "/api/workbench/runs",
                    [
                        (b"authorization", b"Bearer real-staging-secret"),
                        (b"x-gee-access-token", b"gee-tok-123"),
                        (b"x-gee-project", b"hku-geods-gee-project"),
                    ],
                )
                self.assertEqual(status, 200)
                self.assertEqual(data["path"], "/api/workbench/runs")
                self.assertEqual(data["scope_key"], "staging_api")
                self.assertEqual(data["project"], "hku-geods-gee-project")
                self.assertEqual(data["auth"]["Authorization"], "Bearer gee-tok-123")

    def test_extract_gee_asset_ids_and_build_sandbox_context_preserves_original_query(self):
        code = (
            "roads = ee.FeatureCollection('projects/sat-io/open-datasets/GRIP4/Africa')\n"
            "countries = ee.FeatureCollection('USDOS/LSIB_SIMPLE/2017')\n"
            "img = ee.Image('USGS/SRTMGL1_003')\n"
        )
        ids = code_sandbox.extract_gee_asset_ids(code)
        self.assertEqual(ids, ["projects/sat-io/open-datasets/GRIP4/Africa", "USDOS/LSIB_SIMPLE/2017", "USGS/SRTMGL1_003"])

        parent = workbench.new_run(WorkbenchRequest(message="计算莱索托 GRIP4 路网长度"), self.store)
        parent.recent_gee_assets = ["projects/sat-io/open-datasets/GRIP4/Africa", "USDOS/LSIB_SIMPLE/2017"]
        parent.reply = "RAW_HISTORY_SHOULD_NOT_LEAK"
        self.store.save(parent)

        original_q = "按 GRIP4 道路等级分组统计莱索托境内各等级道路长度（公里）"
        prompt, resolved = code_sandbox.build_sandbox_context(original_q, None, [parent])
        self.assertTrue(prompt.startswith(original_q))
        self.assertNotIn("RAW_HISTORY_SHOULD_NOT_LEAK", prompt)
        self.assertEqual(
            resolved["recent_gee_assets"],
            ["projects/sat-io/open-datasets/GRIP4/Africa", "USDOS/LSIB_SIMPLE/2017"],
        )

    def test_early_stop_channels_and_5_to_3_state_mapping(self):
        # 1. Pre-code early stop: needs_input -> outer needs_input, 0 subprocess calls
        run1 = workbench.new_run(WorkbenchRequest(message="加载我私有项目里的自定义路网"), self.store)
        req = code_sandbox.CodeSandboxRequest(objective="Load private roads", expected_output="summary")
        with (
            patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1"}),
            patch.object(workbench, "choose_tool", return_value=("run_gee_python", req, 20)),
            patch.object(code_sandbox, "current_project", return_value="test-project"),
            patch.object(
                code_sandbox,
                "_call_code_llm",
                return_value=('```json\n{"outcome": "needs_input", "message": "请提供私有路网的完整 GEE Asset ID。"}\n```', 40),
            ),
            patch.object(code_sandbox, "run_ee_subprocess") as exec_mock,
        ):
            workbench.execute_run(run1, self.store)
        self.assertEqual(run1.status, "needs_input")
        self.assertIn("GEE Asset ID", run1.reply)
        self.assertEqual(exec_mock.call_count, 0)

        # 2. Pre-code early stop: unsupported -> outer complete via Synthesizer
        run2 = workbench.new_run(WorkbenchRequest(message="查这个区域内有哪些星巴克门店"), self.store)
        with (
            patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1"}),
            patch.object(workbench, "choose_tool", return_value=("run_gee_python", req, 20)),
            patch.object(code_sandbox, "current_project", return_value="test-project"),
            patch.object(
                code_sandbox,
                "_call_code_llm",
                return_value=('```json\n{"outcome": "unsupported", "message": "GEE 不包含 POI/门店名称库。"}\n```', 40),
            ),
            patch.object(
                code_sandbox,
                "_call_synthesis_llm",
                return_value=({"reply": "Earth Engine 不含 POI 门店库，可改为分析该区域的土地覆盖构成。", "suggested_next_steps": ["统计该区域土地覆盖占比"]}, 50),
            ),
            patch.object(code_sandbox, "run_ee_subprocess") as exec_mock2,
        ):
            workbench.execute_run(run2, self.store)
        self.assertEqual(run2.status, "complete")
        self.assertIn("土地覆盖", run2.reply)
        self.assertEqual(exec_mock2.call_count, 0)

        # 3. Runtime request_clarification in real subprocess writes schema_version=1 + outcome=no_data
        with TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            (tmp_path / "ee.py").write_text(STUB_EE_MODULE, encoding="utf-8")
            user_script = tmp_path / "user_script.py"
            out_json = tmp_path / "out.json"
            inputs_json = tmp_path / "inputs.json"
            runner = tmp_path / "_runner.py"
            inputs_json.write_text("{}", encoding="utf-8")
            user_script.write_text('request_clarification("指定时间窗内无无云影像。", reason="no_data")\n', encoding="utf-8")
            runner.write_text(
                code_sandbox._build_runner_source(
                    user_script_path=user_script,
                    out_json_path=out_json,
                    inputs_json_path=inputs_json,
                    project_id="test-project",
                    use_bearer_token=False,
                    assets_json="[]",
                ),
                encoding="utf-8",
            )
            proc = subprocess.run([sys.executable, str(runner)], capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}")
            payload = json.loads(out_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 1)
            self.assertEqual(payload["outcome"], "no_data")
            self.assertEqual(payload["early_stop"]["message"], "指定时间窗内无无云影像。")

    def test_consecutive_missing_asset_errors_trip_circuit_breaker_on_attempt_2(self):
        run = workbench.new_run(WorkbenchRequest(message="计算未知资产长度"), self.store)
        req = code_sandbox.CodeSandboxRequest(objective="Compute unknown asset", expected_output="summary")
        missing_res = code_sandbox.SandboxRunResult(
            stdout="",
            stderr="ee.ee_exception.EEException: Asset 'projects/foo/bar' not found.",
            returncode=1,
            seconds=1.2,
            outcome="execution_error",
        )
        with (
            patch.dict("os.environ", {"WORKBENCH_AUTH_MODE": "local", "WORKBENCH_CODE_SANDBOX_ENABLED": "1"}),
            patch.object(workbench, "choose_tool", return_value=("run_gee_python", req, 20)),
            patch.object(code_sandbox, "current_project", return_value="test-project"),
            patch.object(code_sandbox, "_call_code_llm", return_value=("```python\nprint(1)\n```", 40)),
            patch.object(code_sandbox, "run_ee_subprocess", return_value=missing_res) as exec_mock,
        ):
            workbench.execute_run(run, self.store)
        self.assertEqual(run.status, "needs_input")
        self.assertEqual(exec_mock.call_count, 2)  # Stopped after 2 consecutive missing-asset errors (did not burn attempt 3)

    def test_clicked_suggestion_request_accepted_and_logged(self):
        parent = workbench.new_run(WorkbenchRequest(message="首轮"), self.store)
        req = WorkbenchRequest(
            message="按道路等级统计",
            parent_run_id=parent.id,
            clicked_suggestion={"source_run_id": parent.id, "text": "按道路等级统计"},
        )
        with patch("builtins.print") as print_mock:
            child = workbench.new_run(req, self.store)
        self.assertEqual(child.parent_run_id, parent.id)
        logged = [call.args[0] for call in print_mock.call_args_list if call.args and "suggestion_clicked" in str(call.args[0])]
        self.assertEqual(len(logged), 1)
        self.assertIn(parent.id, logged[0])

    def test_long_message_over_2400_chars_is_accepted(self):
        long_msg = "Calculate NDVI " + ("a" * 3500)
        req = WorkbenchRequest(message=long_msg)
        self.assertEqual(len(req.message), len(long_msg))


if __name__ == "__main__":
    unittest.main()
