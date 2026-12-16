"""Guards against scope leakage and non-consecutive event evidence."""

from datetime import date
from http.client import IncompleteRead
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from backend.app.agents import workbench
from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AnalysisPlan, Region
from backend.app.models.event_search import EventMethodChoice, EventSearchRequest, QualityReference
from backend.app.models.workbench import KnowledgeSource, WorkbenchRequest
from backend.app.services import geocoding
from backend.app.services.event_search import _windows, resolve_method
from backend.app.services.public_catalog import BandProfile, CollectionProfile
from backend.app.services.workbench_store import WorkbenchStore


class EventPlanningTest(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = WorkbenchStore(Path(temp.name) / "workbench.sqlite3")

    def test_course_or_event_specific_facts_are_not_in_initial_model_request(self):
        text = (workbench.SYSTEM + str(workbench.TOOLS)).casefold()
        for banned in ("hong kong", "tuen mun", "lab 3", "mod14a1", "firemask", "maxfrp"):
            self.assertNotIn(banned, text)

    def test_unrelated_sample_cannot_leak_to_planner_even_with_viewport(self):
        run = workbench.new_run(WorkbenchRequest(message="寻找连续几期高值", viewport=(114.0, 22.3, 114.2, 22.5)), self.store)
        with (patch.object(self.store, "latest_sample_run") as sample,
              patch.object(workbench, "choose_tool", return_value=(
                  "clarify", workbench.DrawingClarification(question="需要哪类数据？"), 10)) as choose):
            workbench.execute_run(run, self.store)
        sample.assert_not_called()
        details = choose.call_args.args[4]
        self.assertNotIn("latest_sample_district", details)
        self.assertNotIn("viewport", details)

    def test_named_and_numeric_scope_need_user_evidence(self):
        run = workbench.new_run(WorkbenchRequest(message="帮我找一个候选"), self.store)
        for region in (Region(name="Hong Kong", place="Hong Kong"),
                       Region(name="Region", bbox=[114, 22, 114.1, 22.1])):
            with self.assertRaises(WorkflowError):
                workbench._authorize_region(region, run)
        run.message = "在科隆找一个候选"
        scope = Region(name="Cologne", place="Cologne", provenance_quote="科隆")
        self.assertEqual(workbench._authorize_region(scope, run).place, "科隆")

    def test_saved_label_is_not_geocoded_and_new_explicit_coordinates_take_priority(self):
        boxes = {("raster", "elev"): (Region(name="plot B", bbox=[10, 44, 10.05, 44.04]),)}
        run = workbench.new_run(WorkbenchRequest(message="Reuse the raster for that same plot B"), self.store)
        model_region = Region(name="plot B", place="plot B")
        saved = workbench._authorize_region(model_region, run, previous=boxes)
        self.assertEqual(saved.saved.model_dump(), {"source": "raster", "artifact": "elev", "area": "plot B"})
        run.message = "Reuse the raster but move the analysis to [10.1, 44, 10.15, 44.04]"
        with self.assertRaises(WorkflowError):
            workbench._authorize_region(saved, run, previous=boxes)
        target = Region(name="new area", bbox=[10.1, 44, 10.15, 44.04])
        self.assertEqual(workbench._authorize_region(target, run, previous=boxes), target)

    def test_scope_repair_does_not_replace_the_analysis_graph(self):
        run = workbench.new_run(WorkbenchRequest(message="给我把科隆的地形加载到地图上"), self.store)
        plan = workbench.MapPlan(regions=[Region(name="Cologne", bbox=[6, 50, 7, 51])], steps=[
            {"id": "height", "op": "raster", "dataset": "srtm", "bands": ["elevation"]},
            {"id": "map", "op": "show_raster", "raster": "height"},
        ])
        repair = workbench.RegionRepair(regions=[Region(name="科隆", place="科隆")])
        with patch.object(workbench, "choose_tool", side_effect=[("show_map", plan, 40),
                                                                 ("repair_regions", repair, 20)]) as choose:
            action, corrected = workbench._dispatch(workbench.RunContext(run, self.store), {}, [])
        self.assertEqual(action, "show_map")
        self.assertEqual(corrected.steps, plan.steps)
        self.assertEqual(corrected.regions, repair.regions)
        self.assertEqual(set(choose.call_args.args[0]), {"repair_regions"})
        self.assertEqual(run.model_calls, 2)

    def test_ambiguous_place_yields_choices_without_choosing_a_box(self):
        run = workbench.new_run(WorkbenchRequest(message="加载 Springfield 附近"), self.store)
        candidates = [("Springfield A", (-90, 38, -89.9, 38.1), "OSM"),
                      ("Springfield B", (-80, 40, -79.9, 40.1), "OSM")]
        with patch.object(workbench.region_resolution, "search_map_locations", return_value=candidates):
            with self.assertRaises(WorkflowError):
                workbench.region_resolution.resolve_named(workbench.RunContext(run, self.store),
                                                           Region(name="Springfield", place="Springfield"))
        self.assertEqual([result.label for result in run.place_choices], ["Springfield A", "Springfield B"])

    def test_public_place_matches_primary_names_and_retries_incomplete_response(self):
        def result(label, name, rank, bounds, names):
            return dict(display_name=label, name=name, place_rank=rank, boundingbox=bounds,
                        lon=1, lat=1, namedetails=names)

        candidates = [result("Pine station", "Pine", 30, [1.5, 1.6, 1.5, 1.6], {}),
                      result("Pine County", "Pine County", 12, [3, 4, 3, 4], {"alt_name": "Pine"}),
                      result("Pine, Near Coast", "Pin", 16, [1, 2, 1, 2], {"name:en": "Pine"}),
                      result("Pine, Far Coast", "Pine", 16, [5, 6, 5, 6], {})]
        self.addCleanup(geocoding._search_map_locations.cache_clear)
        with patch.dict("os.environ", WORKBENCH_PLACE_SEARCH_URL=geocoding.NOMINATIM_SEARCH_URL), patch.object(
                geocoding, "nominatim_search", side_effect=[IncompleteRead(b""), candidates]) as search:
            actual = geocoding.search_map_locations("Pine")
            self.assertEqual(search.call_count, 2)
        self.assertEqual([item[0] for item in actual], ["Pine, Near Coast", "Pine, Far Coast"])

    def test_map_district_is_available_only_when_the_user_references_the_selection(self):
        district = "A selected district"
        run = workbench.new_run(WorkbenchRequest(message="先问我要比较哪个地区", district=district), self.store)
        with patch.object(workbench, "choose_tool", return_value=(
            "clarify", workbench.DrawingClarification(question="需要哪个地区？"), 10,
        )) as choose:
            workbench.execute_run(run, self.store)
        self.assertIsNone(choose.call_args.args[4]["map_district"])
        option = Region(name=district, district=district)
        with self.assertRaises(WorkflowError):
            workbench._authorize_region(option, run)
        run.message = "用当前选中的行政区"
        self.assertEqual(workbench._authorize_region(option, run), option)

    def test_delegated_discovery_cannot_smuggle_a_location(self):
        with self.assertRaises(ValidationError):
            EventSearchRequest(source="aaa/bbb", targets=["aaa/ccc"], region=Region(name="Region", place="A city"))

    def test_unrelated_question_does_not_activate_an_open_compatibility_product(self):
        run = workbench.new_run(WorkbenchRequest(message="EVI 是什么", product_id="b" * 24), self.store)
        self.assertFalse(workbench._uses_connected_product(run))
        run.message = "沿用已有的年度 EVI"
        self.assertTrue(workbench._uses_connected_product(run))

    def test_generic_vegetation_request_cannot_use_unselected_compatibility_method(self):
        run = workbench.new_run(WorkbenchRequest(message="生成一个年度 EVI 栅格"), self.store)
        plan = AnalysisPlan(steps=[{"id": "evi", "op": "annual_evi", "year": 2024}])
        with self.assertRaises(WorkflowError):
            workbench._authorize_plan(plan, run)

    def test_consecutive_windows_reject_calendar_gaps(self):
        dates = [date(2024, 3, day) for day in (1, 2, 4, 5, 6)]
        self.assertEqual(list(_windows(dates, 3, 1)), [tuple(dates[-3:])])

    def test_workspace_help_can_merge_multiple_read_only_topics(self):
        reply = workbench.WorkspaceHelp.merge_read_only_calls([
            workbench.WorkspaceHelp(topic="capabilities"),
            workbench.WorkspaceHelp(topics=["visibility", "capabilities"]),
        ])
        self.assertEqual(reply.requested_topics(), ["capabilities", "visibility"])

    def event_inputs(self, flags=True):
        field = {"first_bit": 3, "bit_count": 2, "description": "Reliability", "values": [
            {"value": 0, "description": "Invalid"}, {"value": 2, "description": "Reliable"},
        ]}
        source_bands = [BandProfile("measurement", "Observed quantity", .1, 0, "mm", (), ()),
                        BandProfile("encoded", "Quality flag", 1, 0, "", (field,) if flags else (), ())]
        target_bands = [BandProfile("red", "Reflectance", 1, 0, "", (), ()),
                        BandProfile("scene_class", "Pixel class", 1, 0, "", (), ({"value": 5, "description": "Cloud"},))]
        profiles = [CollectionProfile(identifier, KnowledgeSource(title=identifier, url=f"https://example.org/{identifier}"),
                                      {band.name: band for band in bands}, date(2023, 1, 1), date(2025, 1, 1), 1,
                                      (-180, -85, 180, 85))
                    for identifier, bands in [("sample/source", source_bands), ("sample/target", target_bands)]]
        args = EventSearchRequest(source="sample/source", targets=["sample/target"])
        choice = EventMethodChoice(band="measurement", masks=[{"field": "encoded:bits:3:2", "values": [2]}],
                                   comparison=[{"dataset": "sample/target", "bands": ["red"], "masks": [
                                       {"field": "scene_class:classes", "values": [5], "mode": "exclude"},
                                   ]}])
        return profiles, args, choice

    def test_compile_exact_documented_fields_without_a_model_offset(self):
        profiles, _, choice = self.event_inputs()
        method = resolve_method(choice, profiles[0], profiles[1:])
        mask = method.masks[0]
        self.assertEqual((mask.band, mask.encoding, mask.offset, mask.width, mask.values), ("encoded", "bits", 3, 2, [2]))
        classified = method.comparison[0].masks[0]
        self.assertEqual((classified.encoding, classified.values, classified.mode), ("classes", [5], "exclude"))

    def test_rejected_value_repairs_only_method_without_repeating_catalog_or_execution(self):
        profiles, args, choice = self.event_inputs()
        wrong = choice.model_copy(deep=True)
        wrong.masks[0].values = [3]
        run = workbench.new_run(WorkbenchRequest(message="用这套数据查连续高值"), self.store)
        with (patch.object(workbench, "choose_tool", side_effect=[("find_event_and_show", args, 20),
                  ("prepare_event_search", wrong, 30), ("prepare_event_search", choice, 40)]) as choose,
              patch.object(workbench.public_catalog, "collection_profile", side_effect=lambda key: next(
                  profile for profile in profiles if profile.id == key)) as catalog,
              patch.object(workbench.event_search, "execute_event_search", return_value="找到对照") as execute):
            workbench.execute_run(run, self.store)
        execute.assert_called_once()
        self.assertEqual(catalog.call_count, 2)
        self.assertEqual((run.status, run.model_calls, run.total_tokens), ("complete", 3, 90))
        feedback = choose.call_args.args[4]["validation_feedback"]
        self.assertEqual((feedback["path"], feedback["received"], set(feedback["allowed"])), ("masks.0.values", [3], {0, 2}))
        self.assertEqual(run.steps[-2].parameters["allowed_options"], {0: "Invalid", 2: "Reliable"})

    def test_missing_metadata_can_be_checked_once_in_official_band_notes(self):
        profiles, args, choice = self.event_inputs(flags=False)
        ctx = workbench.RunContext(workbench.new_run(WorkbenchRequest(message="需要用可靠观测"), self.store), self.store)
        case = QualityReference(dataset=args.source, band="encoded")
        document = "Bitmask for encoded\nBits 3-4: Reliability\n0: Invalid\n2: Reliable\nBitmask for other\nBit 0: Unrelated"
        with (patch.object(workbench, "choose_tool", side_effect=[("verify_event_quality", case, 10),
                  ("prepare_event_search", choice, 20)]) as choose,
              patch.object(workbench.public_catalog, "read_references", return_value=[(profiles[0].source, document)]) as read):
            method, _ = workbench._event_method(ctx, args, profiles)
        read.assert_called_once()
        self.assertIn("verify_event_quality", choose.call_args_list[0].args[0])
        self.assertNotIn("verify_event_quality", choose.call_args.args[0])
        self.assertEqual(method.masks[0].values, [2])

    def test_quality_lookup_does_not_treat_numeric_uncertainty_as_missing_classes(self):
        self.assertFalse(BandProfile("ST_QA", "Uncertainty of the Surface Temperature band", .01, 0, "K", (), ()).is_quality)
