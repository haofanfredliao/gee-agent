"""Workspace references to Earth Engine data and task outputs."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

AssetId = Annotated[str, Field(pattern=r"^[a-f0-9]{24}$")]
GeeId = Annotated[str, Field(min_length=3, max_length=250, pattern=r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")]
Bounds = tuple[float, float, float, float]
Position = tuple[float, float]
DrawingId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Kind = Literal["raster", "collection", "vector", "points", "region", "table", "chart"]
Origin = Literal["project", "shared", "catalog", "agent", "drawn"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ChartSpec(Input):
    kind: Literal["line", "bar"]
    x: str = Field(min_length=1, max_length=100)
    y: str = Field(min_length=1, max_length=100)
    group: str | None = Field(default=None, max_length=100)


class GeometryInput(Input):
    type: Literal["point", "rectangle", "line", "polygon"]
    coordinates: Position | None = None
    bounds: Bounds | None = None
    vertices: list[Position] | None = Field(default=None, max_length=500)
    geodesic: bool | None = None

    @model_validator(mode="after")
    def validate_coordinates(self):
        if self.type == "point" and self.coordinates and self.bounds is None and self.vertices is None and self.geodesic is None:
            lon, lat = self.coordinates
            if -180 <= lon <= 180 and -85 <= lat <= 85:
                return self
        if self.type == "rectangle" and self.bounds and self.coordinates is None and self.vertices is None and self.geodesic in (None, False):
            w, s, e, n = self.bounds
            if -180 <= w < e <= 180 and -85 <= s < n <= 85 and e - w <= 5 and n - s <= 5:
                return self
        if self.type in {"line", "polygon"} and self.vertices and self.coordinates is None and self.bounds is None:
            minimum = 2 if self.type == "line" else 3
            if len(set(self.vertices)) >= minimum and all(-180 <= x <= 180 and -85 <= y <= 85 for x, y in self.vertices):
                return self
        raise ValueError("Supply valid WGS84 geometry coordinates")


class DrawingFeature(Input):
    id: DrawingId
    name: str = Field(min_length=1, max_length=80)
    geometry: GeometryInput


class DrawingSnapshot(Input):
    layer_id: DrawingId
    revision: DrawingId
    scope: Literal["layer", "feature"] = "layer"
    features: list[DrawingFeature] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def validate_features(self):
        if len({feature.id for feature in self.features}) != len(self.features):
            raise ValueError("Drawing feature IDs must be unique")
        if self.scope == "feature" and len(self.features) != 1:
            raise ValueError("A feature reference must contain exactly one feature")
        return self


class NewAsset(Input):
    ref: Literal["gee", "geometry", "drawing", "run_raster", "run_table", "run_points", "legacy_evi", "chart"]
    title: str | None = Field(default=None, min_length=1, max_length=120)
    save: bool = True
    gee_id: GeeId | None = None
    run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    output_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,40}$")
    geometry: GeometryInput | None = None
    drawing: DrawingSnapshot | None = None
    chart: ChartSpec | None = None

    @model_validator(mode="after")
    def validate_drawing(self):
        if (self.ref == "drawing") != (self.drawing is not None) or self.drawing and self.geometry:
            raise ValueError("A drawing must supply a drawing snapshot")
        return self


class AssetRecord(BaseModel):
    id: AssetId
    title: str
    kind: Kind
    origin: Origin
    created_at: str
    saved: bool = True
    ref: str
    gee_id: str | None = None
    run_id: str | None = None
    output_id: str | None = None
    geometry: GeometryInput | None = None
    drawing: DrawingSnapshot | None = None
    chart: ChartSpec | None = None
    metadata: dict = Field(default_factory=dict)


class AssetEdit(Input):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    saved: bool | None = None


class Inspection(Input):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-85, le=85)
