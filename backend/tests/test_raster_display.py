"""Regression coverage for styling a previously published raster."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.app.agents import workbench
from backend.app.models.analysis_plan import RasterArtifact
from backend.app.models.workbench import RasterOutputRef, TaskLayer, WorkbenchRequest, WorkbenchRun
from backend.app.models.workspace_assets import AssetRecord
from backend.app.services import layer_styles, raster_display
from backend.app.services.workbench_store import WorkbenchStore


class RasterDisplayTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkbenchStore(Path(temporary.name) / "workspace.sqlite3")

    def published(self, run_id, *, previous=None, replaces=None):
        identity = RasterOutputRef(run_id=run_id, artifact_id="result")
        layer = TaskLayer(kind="raster", title="An existing raster", url=identity.url, replaces=replaces,
                          metadata={"bands": ["red", "green", "blue"]})
        run = WorkbenchRun(id=run_id, message="Publish imagery", created_at="2026-01-01T00:00:00Z", status="complete",
                           parent_run_id=previous, layers=[layer])
        self.store.save(run)
        self.store.save_raster(run.id, RasterArtifact(id="result", title="Saved raster", dataset="example/collection",
            bands=["red"], regions=[], projection={}, parts=[{"label": "2026-01-01", "image": {}}],
            visualization={"bands": ["red"], "min": [0], "max": [1], "palette": ["black", "white"]}))
        return run, identity

    def test_old_display_is_available_to_followups_with_the_rendered_bands(self):
        previous, ref = self.published("a" * 32)
        run = workbench.new_run(WorkbenchRequest(message="刚才那张图用了哪些显示波段？", parent_run_id=previous.id), self.store)
        choice = raster_display.RasterDisplayRequest(mode="inspect", target="layer-1")
        with (patch.object(workbench, "choose_tool", return_value=("raster_display", choice, 20)) as choose,
              patch.object(workbench.event_search, "execute_event_search") as search,
              patch.object(raster_display.engine, "initialize_gee") as initialize):
            workbench.execute_run(run, self.store)
        search.assert_not_called()
        initialize.assert_not_called()
        self.assertEqual(choose.call_args.args[4]["map_layers"]["layer-1"]["displayed_bands"], ["red"])
        self.assertEqual((run.status, run.intent, run.steps[-1].parameters["source_layer"]), ("complete", "answer", ref.url))
        self.assertIn("单波段", run.reply)

    def test_unrelated_layer_can_only_appear_when_selected_or_linked(self):
        previous, ref = self.published("a" * 32)
        _, other = self.published("b" * 32)
        implicit = raster_display.layer_targets(self.store, [previous], None, [])
        selected = raster_display.layer_targets(self.store, [previous], other, [])
        self.assertEqual([item.ref for item in implicit.values()], [ref])
        self.assertEqual([item.ref for item in selected.values()], [other, ref])

    def test_manual_style_keeps_source_and_is_visible_to_the_display_tool(self):
        previous, ref = self.published("a" * 32)
        original = self.store.get_raster(ref.run_id, ref.artifact_id)
        source = layer_styles.source_for(self.store, ref.url)
        style = layer_styles.StyleRequest(mode="heat", bands=["red"], minimum=0, maximum=20)
        with patch.object(layer_styles.assets, "gee_read"):
            published = layer_styles.apply(self.store, source, style)
        self.assertIn("?display=", published["tile_url"])
        self.assertEqual(layer_styles.current(self.store, ref.url, source.tile_url), published)
        target, = raster_display.layer_targets(self.store, [previous], None, []).values()
        self.assertEqual(target.visualization["max"], [20])
        self.assertEqual(target.artifact, original)
        other_workspace = WorkbenchStore(self.store.path.with_name("other.sqlite3"))
        self.assertNotIn("display", layer_styles.current(other_workspace, ref.url, source.tile_url))
        layer_styles.apply(self.store, source, layer_styles.StyleRequest(mode="original"))
        self.assertNotIn("display", layer_styles.current(self.store, ref.url, source.tile_url))

    def test_sparse_codes_use_a_render_only_mapping_with_corresponding_legend(self):
        _, ref = self.published("a" * 32)
        source = layer_styles.source_for(self.store, ref.url)
        classes = [{"value": code, "label": str(code), "color": color}
                   for code, color in [(10, "#001122"), (40, "#112233"), (95, "#334455")]]
        with patch.object(layer_styles.assets, "gee_read"):
            result = layer_styles.apply(self.store, source, layer_styles.StyleRequest(mode="contrast"),
                                        info={"classes": classes, "classBand": "red"})
        self.assertEqual(result["display"]["values"], [10, 40, 95])
        self.assertEqual(list(result["display"]["legend"]), ["10", "40", "95"])
        self.assertEqual(result["display"]["visualization"]["max"], [2])

    def test_course_asset_uses_named_categories_and_replaces_a_saved_gray_ramp(self):
        asset = AssetRecord(id="e" * 24, ref="gee", kind="raster", origin="shared", title="Land use",
                            gee_id=layer_styles.LAND_USE_ASSET, created_at="2026-01-01T00:00:00Z",
                            metadata={"bands": ["b1"]})
        source = layer_styles.Source(layer_styles.asset_url(asset.id), asset=asset)
        layer_styles._save(self.store, source.id, "old", {"mode": "gray"})
        with patch.object(layer_styles.assets, "gee_read"):
            layer_styles.default_class_style(self.store, asset)
            result = layer_styles.current(self.store, source.id, source.tile_url)
            self.assertEqual(result["display"]["mode"], "classes")
            self.assertEqual(len(set(result["display"]["legend"].values())), len(layer_styles.LAND_USE_NAMES))
            self.assertNotIn(0, result["display"]["values"])
            self.assertIn("71 · Woodland", result["display"]["legend"])

    def test_rgb_scene_with_an_auxiliary_class_band_keeps_imagery_controls(self):
        _, ref = self.published("a" * 32)
        source = layer_styles.source_for(self.store, ref.url)
        source.artifact.visualization["bands"] = ["red", "green", "blue"]
        doc = {"summaries": {"eo:bands": [
            {"name": "quality", "gee:classes": [{"value": 1, "color": "445566"}]},
        ]}}
        with (patch.object(layer_styles, "_catalog_data", return_value=doc),
              patch.object(layer_styles, "_bands", return_value=["red", "green", "blue", "quality"])):
            info = layer_styles._profile(self.store, source)
        self.assertEqual(info["kind"], "imagery")
        self.assertEqual(info["classes"], [])

    def test_new_display_supersedes_old_in_conversation_but_preserves_history(self):
        previous, old = self.published("a" * 32)
        revision, new = self.published("b" * 32, previous=previous.id, replaces=old.url)
        items = raster_display.layer_targets(self.store, [revision, previous], None, [])
        self.assertEqual([item.ref for item in items.values()], [new])
        self.assertIsNotNone(self.store.get_raster(old.run_id, old.artifact_id))

    def test_ambiguous_followup_needs_a_layer_choice(self):
        first, _ = self.published("a" * 32)
        second, _ = self.published("b" * 32, previous=first.id)
        run = workbench.new_run(WorkbenchRequest(message="把那张影像调亮些", parent_run_id=second.id), self.store)
        choice = raster_display.RasterDisplayRequest(mode="brighten")
        with (patch.object(workbench, "choose_tool", return_value=("raster_display", choice, 20)),
              patch.object(raster_display.engine, "initialize_gee") as initialize):
            workbench.execute_run(run, self.store)
        initialize.assert_not_called()
        self.assertEqual((run.status, run.error_code), ("needs_input", "map_layer_required"))
