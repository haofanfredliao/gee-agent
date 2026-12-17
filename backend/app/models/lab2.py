"""Inputs and persisted outputs for the Lab 2 workbench."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AnnualEviSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    year: int = Field(2021, ge=2019, le=2100)
    max_scene_cloud: float = Field(20, ge=0, le=100, allow_inf_nan=False)


class SceneStats(BaseModel):
    count: int
    min_cloud: float | None
    max_cloud: float | None


class AnnualEviProduct(BaseModel):
    id: str
    spec: AnnualEviSpec
    scenes: SceneStats
    scene_ids: list[str]
    recipe: str
    created_at: str


class LandUseRow(BaseModel):
    code: int
    label: str
    mean_evi: float
    valid_pixels: int


class DistrictResult(BaseModel):
    id: str
    product_id: str
    district: str
    land_use_year: int = 2021
    scale_m: float
    crs: str
    rows: list[LandUseRow]
    created_at: str


class DistrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    district: str = Field(min_length=1, max_length=80)


class Lab2AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=2400)
    product_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{24}$")
    district: str | None = Field(default=None, min_length=1, max_length=80)


class Lab2AgentResult(BaseModel):
    action: Literal["preview_scenes", "create_annual_evi", "summarize_district", "clarify"]
    message: str
    scenes: SceneStats | None = None
    product: AnnualEviProduct | None = None
    result: DistrictResult | None = None
    model: str
    model_calls: int = 1
    total_tokens: int | None = None
