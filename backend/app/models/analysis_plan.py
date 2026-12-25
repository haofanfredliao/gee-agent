"""Validated operations for the Earth Engine analysis planner."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.app.models.workspace_assets import AssetId, DrawingId

NodeId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,23}$")]
Band = Annotated[str, Field(min_length=1, max_length=40)]
Stat = Literal["mean", "min", "max", "count", "stdDev"]


class AnalysisInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SavedRegion(AnalysisInput):
    source: Literal["raster", "points"]
    artifact: NodeId | None = Field(default=None, description="Referenced raster ID. Omit for the current saved point set")
    area: str | None = Field(default=None, min_length=1, max_length=80, description="Exact name of a saved area when selecting a subset")

    @model_validator(mode="after")
    def validate_source(self):
        if bool(self.artifact) != (self.source == "raster"):
            raise ValueError("Supply an artifact ID for a raster reference only")
        return self


class Region(AnalysisInput):
    name: str = Field(min_length=1, max_length=80, description="Display label, not a geocoding input")
    bbox: tuple[float, float, float, float] | None = Field(
        default=None, description="[west, south, east, north] in WGS84",
    )
    district: str | None = Field(default=None, min_length=1, max_length=80, description="Exact user wording for an administrative boundary")
    place: str | None = Field(default=None, min_length=2, max_length=100, description="Exact user wording for an approximate map location")
    asset: AssetId | None = Field(default=None, description="Attached region or vector asset ID; use the actual geometry")
    provenance_quote: str | None = Field(default=None, min_length=2, max_length=100, description="Exact location text from the current user message when the place is translated")
    feature: DrawingId | None = Field(default=None, description="Optional feature ID within an attached drawing")
    cloud_feature: str | None = Field(default=None, min_length=1, max_length=200,
        description="Verified feature ID within an attached Earth Engine vector asset")
    saved: SavedRegion | None = Field(default=None, description="Use the actual extent of a referenced saved raster or point set")

    @model_validator(mode="after")
    def validate_region(self):
        if sum(map(bool, (self.bbox, self.district, self.asset, self.place, self.saved))) != 1:
            raise ValueError("Supply exactly one bbox, named place, administrative district, attached asset, or saved region")
        if (self.feature or self.cloud_feature) and not self.asset:
            raise ValueError("A feature ID requires a drawing asset")
        if self.feature and self.cloud_feature:
            raise ValueError("A region can reference only one feature")
        if self.bbox:
            west, south, east, north = self.bbox
            if not (-180 <= west < east <= 180 and -85 <= south < north <= 85):
                raise ValueError("Invalid bounding box")
            if east - west > 5 or north - south > 5:
                raise ValueError("The bounding box is too large for interactive analysis")
        return self


class Step(AnalysisInput):
    id: NodeId


class RasterStep(Step):
    op: Literal["raster"]
    dataset: str = Field(min_length=1, max_length=120)
    bands: list[Band] = Field(min_length=1, max_length=10)
    start: date | None = None
    end: date | None = Field(default=None, description="Exclusive end date")
    date_policy: Literal["recent_available"] | None = Field(default=None, description="Use only when the user delegates choosing an available period")
    lookback_months: int | None = Field(default=None, ge=1, le=72,
        description="Use for relative ranges: number of complete calendar months before the current month. Leave start/end/date_policy empty.")
    reducer: Literal["mean", "median"] = "median"
    period: Literal["single", "monthly", "yearly"] = "single"

    @model_validator(mode="after")
    def validate_dates(self):
        if self.date_policy and (self.start or self.end or self.period != "single"):
            raise ValueError("Automatic periods use one available window without explicit dates")
        if self.lookback_months and (self.start or self.end or self.date_policy):
            raise ValueError("Choose explicit dates, lookback_months, or date_policy, without combining them")
        if self.period == "monthly" and not (self.start or self.lookback_months):
            raise ValueError("Monthly periods need explicit dates or lookback_months")
        if bool(self.start) != bool(self.end):
            raise ValueError("Provide both start and end dates or neither")
        if self.start and (not self.start < self.end or (self.end - self.start).days > 366 * 6):
            raise ValueError("Use a positive date range up to six years")
        return self


class ReuseRasterStep(Step):
    op: Literal["reuse_raster"]
    artifact: NodeId = Field(description="Artifact ID from current_rasters in context")


class AssetRasterStep(Step):
    op: Literal["asset_raster"]
    asset: AssetId = Field(description="Raster or collection from attached_assets")
    bands: list[Band] = Field(default_factory=list, max_length=20, description="Use original asset band names; omit to use its bands")
    start: date | None = None
    end: date | None = Field(default=None, description="Exclusive end date for an attached collection")
    date_policy: Literal["recent_available"] | None = None
    reducer: Literal["mean", "median", "mosaic"] = "median"

    @model_validator(mode="after")
    def validate_dates(self):
        if self.date_policy and (self.start or self.end):
            raise ValueError("Choose dates or an automatic period")
        if bool(self.start) != bool(self.end) or self.start and self.start >= self.end:
            raise ValueError("Supply a valid start and end date together")
        return self


class AssetTableStep(Step):
    op: Literal["asset_table"]
    asset: AssetId = Field(description="Show the source table of an attached table or saved chart")


class ReadPointStep(Step):
    op: Literal["read_point"]
    asset: AssetId = Field(description="Attached raster or vector layer")
    point: AssetId = Field(description="Attached drawn point")


class ShowRasterStep(Step):
    op: Literal["show_raster"]
    raster: NodeId = Field(description="Earlier raster node to display on the map")
    bands: list[Band] = Field(default_factory=list, max_length=3, description="One band or three RGB bands; omit for default rendering")


class SampleRasterPointsStep(Step):
    op: Literal["sample_raster_points"]
    raster: NodeId
    points: AssetId = Field(description="Attached drawing snapshot or point set; sample its point features only")
    feature: DrawingId | None = Field(default=None, description="Optional exact point ID within a drawing")
    bands: list[Band] = Field(default_factory=list, max_length=10)
    scale: float | None = Field(default=None, ge=0.05, le=5000, description="Omit to read at the raster's native scale")


Column = Annotated[str, Field(min_length=1, max_length=100)]


class ReadFeatureRowsStep(Step):
    op: Literal["read_feature_rows"]
    asset: AssetId | None = Field(default=None, description="Attached vector, point set or table ID")
    source: Literal["current"] | None = Field(default=None, description="Use only for a request referring to the current conversation's saved point set")
    split: Literal["training", "validation"] | None = Field(default=None, description="Filter to an explicitly requested split of saved points")

    @model_validator(mode="after")
    def validate_source(self):
        if bool(self.asset) == bool(self.source):
            raise ValueError("Supply one attached asset or the explicitly referenced current point set")
        return self


class RasterValue(AnalysisInput):
    band: Band | None = Field(default=None, description="Leave empty only for an unambiguous single-band raster")
    field: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", description="New column to hold this raster value")


class ExtractRasterValuesStep(Step):
    op: Literal["extract_raster_values"]
    raster: NodeId = Field(description="Earlier single-image raster node")
    rows: NodeId = Field(description="Earlier point rows. Preserve their existing properties and geometry.")
    values: list[RasterValue] = Field(min_length=1, max_length=10)
    scale: float | None = Field(default=None, ge=0.05, le=5000, description="Defaults to the raster's analysis grid")
    show_table: bool = Field(default=False, description="Also deliver point-by-point values when consumed by a later step")

    @model_validator(mode="after")
    def validate_fields(self):
        if len({item.field for item in self.values}) != len(self.values):
            raise ValueError("Use distinct output field names")
        return self


class CompareLabelsStep(Step):
    op: Literal["compare_labels"]
    rows: NodeId = Field(description="Earlier rows containing two paired categorical columns")
    reference_field: Column
    prediction_field: Column

    @model_validator(mode="after")
    def validate_fields(self):
        if self.reference_field == self.prediction_field:
            raise ValueError("Use distinct reference and prediction fields")
        return self


class AnnualEviStep(Step):
    op: Literal["annual_evi"]
    year: int | None = Field(default=None, ge=2019, le=2100)
    max_scene_cloud: float | None = Field(default=None, ge=0, le=100)
    source: Literal["reuse_or_create", "current", "new"] = "reuse_or_create"


class TransformStep(Step):
    op: Literal["derive"]
    raster: NodeId
    index: Literal["slope", "NDVI", "NDWI", "EVI"]


class StatsStep(Step):
    op: Literal["stats"]
    raster: NodeId
    bands: list[Band] = Field(min_length=1, max_length=10)
    metrics: list[Stat] = Field(min_length=1, max_length=5)
    scale: int = Field(ge=10, le=5000)


class GroupStatsStep(Step):
    op: Literal["group_stats"]
    raster: NodeId = Field(description="Earlier raster step ID carrying the values to summarize")
    categories: NodeId = Field(description="Earlier raster step ID carrying integer group codes")
    band: Band = Field(description="Numeric band in the values raster")
    class_band: Band = Field(description="Categorical band in the grouping raster")
    scale: int = Field(ge=10, le=5000)
    grid: Literal["classes", "values"] = "classes"
    exclude_codes: list[int] = Field(default_factory=list, max_length=16)
    layout: Literal["rows", "compare"] = "rows"


class ZonalClassStatsStep(Step):
    op: Literal["zonal_class_stats"]
    raster: NodeId = Field(description="Earlier categorical raster node, e.g. asset_raster")
    zones: AssetId = Field(description="Attached polygon collection or drawing ID. Each feature is a separate zone.")
    band: Band | None = Field(default=None, description="Categorical band. Omit for a single-band raster.")
    name_field: str | None = Field(default=None, min_length=1, max_length=100, description="Existing zone label field")
    scale: float | None = Field(default=None, ge=0.05, le=5000, description="Defaults to the class raster's native scale")
    exclude_codes: list[int] = Field(default_factory=list, max_length=16)


class ZoneOrdering(AnalysisInput):
    field: Literal["class_count", "area_km2"]
    direction: Literal["asc", "desc"]


class SelectZoneStep(Step):
    op: Literal["select_zone"]
    from_stats: NodeId = Field(description="Earlier zonal_class_stats node. Select the first zone after sorting.")
    order_by: list[ZoneOrdering] = Field(min_length=1, max_length=2, description="Ordered priorities; second rule breaks ties")


class StratifiedSampleStep(Step):
    op: Literal["stratified_sample"]
    zone: NodeId = Field(description="Earlier select_zone node; use its geometry, category band, grid and exclusions")
    training_per_class: int = Field(ge=1, le=250)
    validation_per_class: int = Field(ge=1, le=250)
    seed: int = Field(42, ge=0, le=2_147_483_647)
    show_points: bool = Field(default=False, description="Add the sampled points to the map when requested")


class PointsStep(Step):
    op: Literal["points"]
    source: Literal["current", "latest", "asset"] = "current"
    asset: AssetId | None = Field(default=None, description="Attached saved training/validation point set for source asset")


class ImportPointsStep(Step):
    op: Literal["import_points"]
    asset_id: str = Field(pattern=r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$", max_length=240)
    label_field: str = Field(min_length=1, max_length=100)
    split_field: str | None = Field(default=None, description="Existing training or validation property")
    label_year: int | None = Field(default=None, ge=1900, le=2100)
    train_fraction: float = Field(default=0.7, ge=0.2, le=0.9)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    replace: bool = Field(default=False, description="True only when the user requests a new import or a new split for the same asset")


class FeaturesStep(Step):
    op: Literal["sample_features"]
    raster: NodeId
    points: NodeId
    bands: list[Band] = Field(min_length=1, max_length=10)
    scale: int = Field(ge=10, le=1000)


class TrainStep(Step):
    op: Literal["train_rf"]
    samples: NodeId
    trees: int = Field(default=50, ge=10, le=200)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)


class ClassifyStep(Step):
    op: Literal["classify"]
    model: NodeId
    raster: NodeId


class AssessStep(Step):
    op: Literal["assess"]
    model: NodeId
    min_accuracy: float | None = Field(default=None, ge=0, le=1)
    min_kappa: float | None = Field(default=None, ge=-1, le=1)
    min_validation_per_class: int | None = Field(default=None, ge=1)


AnalysisStep = Annotated[
    RasterStep | ReuseRasterStep | AssetRasterStep | AssetTableStep | ReadPointStep | SampleRasterPointsStep | AnnualEviStep | TransformStep | StatsStep | GroupStatsStep | PointsStep
    | ImportPointsStep | FeaturesStep | TrainStep | ClassifyStep | AssessStep | ShowRasterStep
    | ZonalClassStatsStep | SelectZoneStep | StratifiedSampleStep | ReadFeatureRowsStep | ExtractRasterValuesStep | CompareLabelsStep,
    Field(discriminator="op"),
]

OUTPUT_KIND = {
    "raster": "raster", "reuse_raster": "raster", "annual_evi": "raster", "derive": "raster",
    "points": "points", "import_points": "points", "sample_features": "samples", "train_rf": "model",
    "stats": "table", "group_stats": "table", "asset_raster": "raster", "asset_table": "table",
    "read_point": "table", "sample_raster_points": "table", "assess": "table", "classify": "raster",
    "show_raster": "map",
    "zonal_class_stats": "zone_stats", "select_zone": "zone", "stratified_sample": "points",
    "read_feature_rows": "feature_rows", "extract_raster_values": "feature_rows", "compare_labels": "table",
}
INPUT_KIND = {
    "derive": {"raster": "raster"}, "stats": {"raster": "raster"}, "sample_raster_points": {"raster": "raster"},
    "group_stats": {"raster": "raster", "categories": "raster"},
    "sample_features": {"raster": "raster", "points": "points"}, "train_rf": {"samples": "samples"},
    "classify": {"model": "model", "raster": "raster"}, "assess": {"model": "model"},
    "show_raster": {"raster": "raster"},
    "zonal_class_stats": {"raster": "raster"}, "select_zone": {"from_stats": "zone_stats"},
    "stratified_sample": {"zone": "zone"},
    "extract_raster_values": {"raster": "raster", "rows": "feature_rows"}, "compare_labels": {"rows": "feature_rows"},
}


def dependencies(step: AnalysisStep) -> set[str]:
    return {getattr(step, field) for field in INPUT_KIND.get(step.op, {})}


class AnalysisPlan(AnalysisInput):
    regions: list[Region] = Field(default_factory=list, max_length=4)
    steps: list[AnalysisStep] = Field(min_length=1, max_length=9)
    viewport_quote: str | None = Field(default=None, min_length=2, max_length=120, description="Exact user wording limiting the geographic scope to the current view")
    chart: Literal["line", "bar"] | None = Field(default=None, description="Chart to render from the resulting table when requested")

    @model_validator(mode="after")
    def validate_graph(self):
        if len({item.name for item in self.regions}) != len(self.regions):
            raise ValueError("Region names must be unique")
        outputs = {}
        for step in self.steps:
            if step.id in outputs:
                raise ValueError(f"Duplicate step id: {step.id}")
            for field, kind in INPUT_KIND.get(step.op, {}).items():
                ref = getattr(step, field)
                if outputs.get(ref) != kind:
                    raise ValueError(f"{step.id}.{field} must reference an earlier {kind} output")
            outputs[step.id] = OUTPUT_KIND[step.op]
        if sum(isinstance(step, (ImportPointsStep, StratifiedSampleStep)) for step in self.steps) > 1 and any(
                isinstance(step, StratifiedSampleStep) for step in self.steps):
            raise ValueError("Only one new point set can be saved per analysis when using stratified_sample")
        if not any(step.op in {"stats", "group_stats", "classify", "assess", "annual_evi", "import_points", "asset_table", "read_point", "sample_raster_points", "show_raster", "zonal_class_stats", "select_zone", "stratified_sample", "extract_raster_values", "compare_labels"} for step in self.steps):
            raise ValueError("Include an explicit output, such as show_raster for a map or stats for a table")
        if self.chart and not any(step.op in {"stats", "group_stats", "asset_table", "assess", "sample_raster_points", "zonal_class_stats", "stratified_sample"} for step in self.steps):
            raise ValueError("A chart needs a table-producing step, such as stats")
        return self


class MapPlan(AnalysisPlan):
    """A display-only request may prepare imagery but has no analytical table output."""

    steps: list[Annotated[RasterStep | AssetRasterStep | ReuseRasterStep | TransformStep | AnnualEviStep | ShowRasterStep,
                          Field(discriminator="op")]] = Field(min_length=2, max_length=9)
    chart: None = None

    @model_validator(mode="after")
    def validate_map_outputs(self):
        if not any(step.op == "show_raster" for step in self.steps):
            raise ValueError("A map-only plan needs show_raster and may use only raster preparation steps")
        used = {step.id for step in self.steps if step.op == "show_raster"}
        for step in reversed(self.steps):
            if step.id in used:
                used.update(dependencies(step))
        if len(used) != len(self.steps):
            raise ValueError("Every step in a map-only task must contribute to a displayed layer")
        return self


class RasterPartRecord(BaseModel):
    label: str
    image: dict


class RasterSummary(BaseModel):
    id: NodeId
    title: str
    dataset: str
    bands: list[str]
    periods: list[str]
    regions: list[str]


class RasterArtifact(BaseModel):
    id: NodeId
    title: str
    dataset: str
    bands: list[str]
    regions: list[Region]
    parts: list[RasterPartRecord]
    projection: dict
    visualization: dict | None = None
    classes: list[int] = Field(default_factory=list)
    class_metadata: list[dict] = Field(default_factory=list)
    asset_type: Literal["Image", "FeatureCollection"] = "Image"
    vector_geom_type: Literal["point", "line", "polygon", "mixed"] | None = None
    vector_collection: dict | None = None
    vector_style: dict | None = None
    bounds: tuple[float, float, float, float] | None = None
    processing: list[str] = Field(default_factory=list)
    recipe: str | None = None

    def summary(self) -> RasterSummary:
        return RasterSummary(id=self.id, title=self.title, dataset=self.dataset, bands=self.bands,
                             periods=[part.label for part in self.parts], regions=[region.name for region in self.regions])
