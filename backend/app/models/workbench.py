"""Task progress and outputs shared by every workbench workflow."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.models.analysis_plan import AnalysisPlan, NodeId, RasterSummary, Region
from backend.app.models.event_search import EventSearchRequest
from backend.app.models.workspace_assets import AssetId, DrawingId

Cell = str | int | float | None


class RasterOutputRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    artifact_id: NodeId

    @property
    def url(self) -> str:
        return f"/api/workbench/runs/{self.run_id}/rasters/{self.artifact_id}"

    @classmethod
    def from_url(cls, url: str):
        if match := re.fullmatch(r"/api/workbench/runs/([a-f0-9]{32})/rasters/([A-Za-z][A-Za-z0-9_]{0,23})", url):
            return cls(run_id=match[1], artifact_id=match[2])
        return None


class SuggestionClick(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    source_run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    text: str = Field(min_length=1, max_length=500)


class WorkbenchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=8000)
    district: str | None = Field(default=None, min_length=1, max_length=80)
    product_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")
    parent_run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    asset_ids: list[AssetId] | None = Field(default=None, max_length=10)
    viewport: tuple[float, float, float, float] | None = None
    selected_raster: RasterOutputRef | None = None
    clicked_suggestion: SuggestionClick | None = None


class TaskTable(BaseModel):
    id: str
    title: str
    headers: list[str]
    rows: list[list[Cell]]
    sources: list[str] = Field(default_factory=list)


LayerKind = Literal["raster_singleband", "raster_multiband", "vector"]


class TaskLayer(BaseModel):
    kind: Literal["raster", "points"]
    layer_kind: LayerKind | None = None
    source_asset_id: str | None = None
    asset_type: Literal["FeatureCollection", "Image", "ImageCollection"] | None = None
    title: str
    url: str
    legend: dict[str, str] = Field(default_factory=dict)
    bounds: tuple[float, float, float, float] | None = None
    focus: bool = False
    visible: bool = True
    metadata: dict = Field(default_factory=dict)
    replaces: str | None = None


class KnowledgeSource(BaseModel):
    title: str
    url: str
    index: int | None = None


class PlaceChoice(BaseModel):
    label: str
    bounds: tuple[float, float, float, float]
    source: str


class TaskStep(BaseModel):
    id: str
    title: str
    status: Literal["running", "complete", "failed"] = "running"
    seconds: float | None = None
    error: str | None = None
    inputs: list["AnalysisSource"] = Field(default_factory=list)
    parameters: dict = Field(default_factory=dict)


class AnalysisSource(BaseModel):
    asset_id: AssetId
    title: str
    feature_id: DrawingId | None = None
    revision: DrawingId | None = None
    dataset: str | None = None


class RunOutput(BaseModel):
    ref: Literal["run_table", "run_raster", "run_points", "legacy_evi"]
    title: str
    output_id: str | None = None
    source_run_id: str | None = None


class RunSummary(BaseModel):
    id: str
    message: str
    conversation_title: str | None = Field(default=None, max_length=80)
    created_at: str
    status: Literal["queued", "running", "complete", "needs_input", "failed"] = "queued"
    outputs: list[RunOutput] = Field(default_factory=list)


class ConversationSummary(BaseModel):
    id: str
    latest: RunSummary
    first_message: str


class ConversationPage(BaseModel):
    items: list[ConversationSummary]
    before: str | None = None


class PrimaryResult(BaseModel):
    value: int | float | str
    unit: str | None = None
    label: str | None = None
    source: Literal["emit_answer", "stdout"]


class WorkbenchRun(RunSummary):
    primary_result: PrimaryResult | None = None
    action: str | None = None
    intent: Literal["answer", "knowledge", "inspect_workspace", "map", "analysis", "clarify"] | None = None
    sources: list[KnowledgeSource] = Field(default_factory=list)
    viewport: tuple[float, float, float, float] | None = None
    selected_raster: RasterOutputRef | None = None
    asset_ids: list[AssetId] = Field(default_factory=list)
    references: list[AnalysisSource] = Field(default_factory=list)
    geometry_choices: list[AnalysisSource] = Field(default_factory=list)
    place_choices: list[PlaceChoice] = Field(default_factory=list)
    parent_run_id: str | None = None
    sample_run_id: str | None = None
    selected_district: str | None = None
    product_id: str | None = None
    steps: list[TaskStep] = Field(default_factory=list)
    tables: list[TaskTable] = Field(default_factory=list)
    layers: list[TaskLayer] = Field(default_factory=list)
    rasters: list[RasterSummary] = Field(default_factory=list)
    retrieved_cases: list[str] = Field(default_factory=list)
    analysis_plan: AnalysisPlan | None = None
    resolved_regions: list[Region] = Field(default_factory=list)
    event_request: EventSearchRequest | None = None
    reply: str = ""
    suggested_next_steps: list[str] = Field(default_factory=list)
    recent_gee_assets: list[str] = Field(default_factory=list)
    error_code: str | None = None
    model_calls: int = 0
    total_tokens: int | None = None
    model_usage: dict[str, int] = Field(default_factory=dict)
    model_seconds: float | None = None
    execution_seconds: float | None = None
    quality: "ClassificationQuality | None" = None


class ClassSupport(BaseModel):
    code: int
    training: int
    held_out: int


class ClassificationQuality(BaseModel):
    status: Literal["unassessed", "measured", "pass", "below_threshold", "insufficient_evidence"]
    label_source: str | None = None
    label_year: int | None = None
    image_period: str
    overall_accuracy: float | None = None
    kappa: float | None = None
    thresholds: dict[str, float] = Field(default_factory=dict)
    class_support: list[ClassSupport] = Field(default_factory=list)
    findings: list[str] = Field(default_factory=list)


class PointsArtifact(BaseModel):
    id: str
    data: dict
    label_source: str | None = None
    label_year: int | None = None
    label_field: str | None = None
    regions: list[Region] = Field(default_factory=list)
