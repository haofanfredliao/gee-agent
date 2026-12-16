"""Deliverables and their allowed effects at the workbench entry point."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from backend.app.agents import workbench
from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import MapPlan
from backend.app.models.workbench import KnowledgeSource, WorkbenchRequest
from backend.app.services import analysis_engine, workspace_assets
from backend.app.services.gee_knowledge import ReferenceQuery
from backend.app.services.workbench_store import WorkbenchStore


class WorkbenchIntentTest(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = WorkbenchStore(Path(temporary.name) / "workbench.sqlite3")

    def run_request(self, message, action, args, parent=None):
        run = workbench.new_run(WorkbenchRequest(message=message, parent_run_id=parent), self.store)
        with patch.object(workbench, "choose_tool", return_value=(action, args, 40)):
            workbench.execute_run(run, self.store)
        return run

    def test_conversation_title_travels_with_the_existing_tool_call_and_survives_followups(self):
        endpoint = "https://api.deepseek.com/chat/completions"

        def response(arguments):
            function = {"name": "answer_direct", "arguments": json.dumps(arguments)}
            return httpx.Response(200, request=httpx.Request("POST", endpoint),
                                  json={"choices": [{"message": {"tool_calls": [{"function": function}]}}]})

        first = workbench.new_run(WorkbenchRequest(message="请解释植被指数 NDVI 的含义。"), self.store)
        with (patch.dict("os.environ", {"DEEPSEEK_API_KEY": "fixture"}),
              patch("backend.app.agents.tool_dispatch.httpx.post", side_effect=[
                  response({"reply": "衡量植被绿度。", "conversation_title": "  **NDVI 植被指数**  "}),
                  response({"reply": "-1 到 1。"}),
              ]) as post):
            workbench.execute_run(first, self.store)
            followup = workbench.new_run(WorkbenchRequest(message="取值范围呢？", parent_run_id=first.id, asset_ids=[]), self.store)
            workbench.execute_run(followup, self.store)

        def schema(index):
            tools = post.call_args_list[index].kwargs["json"]["tools"]
            return next(tool["function"]["parameters"]["properties"] for tool in tools if tool["function"]["name"] == "answer_direct")

        self.assertIn("conversation_title", schema(0))
        self.assertNotIn("conversation_title", schema(1))
        self.assertEqual(post.call_count, 2)
        self.assertEqual((first.status, first.model_calls, followup.status, followup.model_calls), ("complete", 1, "complete", 1))
        self.assertEqual([item.conversation_title for item in self.store.recent()], ["NDVI 植被指数"] * 2)

    def test_direct_answer_with_earlier_task_never_calls_gee_executor(self):
        parent = workbench.new_run(WorkbenchRequest(message="统计影像"), self.store)
        with (
            patch.object(analysis_engine, "execute_plan") as compute,
            patch.object(workspace_assets, "project_assets") as list_cloud,
        ):
            run = self.run_request("你能看到我的资产吗？", "workspace_help", workbench.WorkspaceHelp(topic="visibility"), parent.id)
        compute.assert_not_called()
        list_cloud.assert_not_called()
        self.assertEqual((run.intent, run.status), ("answer", "complete"))
        self.assertFalse(run.tables or run.layers)

    def test_directory_request_calls_metadata_only(self):
        catalog = {"items": [{"title": "研究范围", "kind": "vector", "gee_id": "projects/my/assets/region"}]}
        with (
            patch.object(analysis_engine, "execute_plan") as compute,
            patch.object(workspace_assets, "project_assets", return_value=catalog) as list_cloud,
        ):
            run = self.run_request("列出当前项目矢量", "inspect_assets", workbench.InspectAssets(source="project", kind="vector"))
        list_cloud.assert_called_once_with(None, None)
        compute.assert_not_called()
        self.assertEqual(run.intent, "inspect_workspace")
        self.assertIn("研究范围", run.reply)
        self.assertFalse(run.tables or run.layers)

    def test_document_lookup_has_source_and_no_data_effects(self):
        source = KnowledgeSource(title="Usage", url="https://developers.google.com/earth-engine/guides/usage")
        selection = workbench.ResearchQuestion(sources=[ReferenceQuery(kind="guide", key="usage")])
        answer = workbench.EvidenceAnswer(reply="可核查的答案。", used_sources=[1])
        run = workbench.new_run(WorkbenchRequest(message="GEE 的用量怎么查？"), self.store)
        with (
            patch.object(analysis_engine, "execute_plan") as compute,
            patch.object(workspace_assets, "project_assets") as list_cloud,
            patch.object(workbench.gee_knowledge, "read_references", return_value=[(source, "Usage details")]),
            patch.object(workbench, "choose_tool", side_effect=[
                ("research_gee", selection, 40), ("answer_from_sources", answer, 60)]),
        ):
            workbench.execute_run(run, self.store)
        compute.assert_not_called()
        list_cloud.assert_not_called()
        self.assertEqual((run.intent, run.model_calls), ("knowledge", 2))
        self.assertEqual((run.sources[0].url, run.sources[0].index), (source.url, 1))
        self.assertFalse(run.tables or run.layers)

    def test_explicit_research_and_display_can_use_both_submitted_tools(self):
        source = KnowledgeSource(title="Dataset", url="https://developers.google.com/earth-engine/datasets/catalog/USGS_SRTMGL1_003")
        lookup = workbench.ResearchQuestion(sources=[ReferenceQuery(kind="dataset", key="USGS/SRTMGL1_003")])
        plan = MapPlan(regions=[{"name": "科隆", "place": "科隆"}], steps=[
            {"id": "dem", "op": "raster", "dataset": "USGS/SRTMGL1_003", "bands": ["elevation"]},
            {"id": "view", "op": "show_raster", "raster": "dem"},
        ])
        action, request = workbench._combine_dispatch({"research_gee": lookup, "show_map": plan})
        evidence = workbench.EvidenceAnswer(reply="目录说明。", used_sources=[1])
        run = workbench.new_run(WorkbenchRequest(message="查目录后把高程图放在科隆"), self.store)
        with (patch.object(workbench.gee_knowledge, "read_references", return_value=[(source, "Dataset details")]),
              patch.object(workbench, "choose_tool", side_effect=[(action, request, 20),
                  ("answer_from_sources", evidence, 15)]) as choose,
              patch.object(analysis_engine, "execute_plan", return_value="已上图。") as compute):
            workbench.execute_run(run, self.store)
        compute.assert_called_once()
        self.assertIs(choose.call_args.args[0]["answer_from_sources"][0], workbench.EvidenceAnswer)
        self.assertEqual((run.intent, run.status, run.model_calls, run.analysis_plan), ("map", "complete", 2, plan))

    def test_map_plan_requires_a_reachable_display_and_rejects_statistics(self):
        dem = {"id": "dem", "op": "raster", "dataset": "USGS/SRTMGL1_003", "bands": ["elevation"]}
        layer = {"id": "layer", "op": "show_raster", "raster": "dem"}
        plan = MapPlan(steps=[dem, layer])
        self.assertEqual([step.op for step in plan.steps], ["raster", "show_raster"])
        for steps in ([dem], [dem, layer, {**dem, "id": "unused"}], [
            dem, layer, {"id": "summary", "op": "stats", "raster": "dem", "bands": ["elevation"],
                         "metrics": ["mean"], "scale": 30},
        ]):
            with self.assertRaises(ValidationError):
                MapPlan(steps=steps)

    def test_new_public_map_cannot_drop_the_requested_geographic_scope(self):
        run = workbench.new_run(WorkbenchRequest(message="加载科隆的 SRTM 高程图"), self.store)
        plan = MapPlan(steps=[
            {"id": "dem", "op": "raster", "dataset": "USGS/SRTMGL1_003", "bands": ["elevation"]},
            {"id": "view", "op": "show_raster", "raster": "dem"},
        ])
        with self.assertRaises(WorkflowError) as captured:
            workbench._authorize_plan(plan, run)
        self.assertEqual(captured.exception.code, "region_required")

    def test_reference_endpoint_is_public_and_path_scoped(self):
        self.assertIn("/datasets/catalog/MODIS_061_MOD13Q1", ReferenceQuery(kind="dataset", key="MODIS/061/MOD13Q1").url)
        for key in ("../apps", "https://outside.invalid", "apps?redirect=/"):
            with self.assertRaises(ValidationError):
                ReferenceQuery(kind="guide", key=key)
