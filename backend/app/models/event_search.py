"""Contracts for finding a persistent observation and matching another collection."""

from datetime import date
from typing import Literal

from pydantic import Field, model_validator

from backend.app.models.analysis_plan import AnalysisInput, Band, Region
from backend.app.models.workspace_assets import GeeId


class EventSearchRequest(AnalysisInput):
    source: GeeId = Field(description="Canonical Earth Engine collection containing the signal to search")
    targets: list[GeeId] = Field(min_length=1, max_length=2, description="Canonical collections suitable for the requested comparison imagery")
    direction: Literal["high", "low"] = "high"
    observations: int = Field(default=3, ge=2, le=6, description="Consecutive nominal observation periods")
    region: Region | None = Field(default=None, description="Explicit user-supplied search region only")
    scope: Literal["delegated", "region", "viewport"] = "delegated"
    viewport_quote: str | None = Field(default=None, min_length=2, max_length=120,
                                       description="Exact user wording that makes the current view the search area")
    start: date | None = None
    end: date | None = Field(default=None, description="Exclusive end of the search; omit both dates if delegated")
    tolerance_days: int = Field(default=0, ge=0, le=16, description="Zero stays within the event window; use greater only when explicitly permitted")

    @model_validator(mode="after")
    def validate_scope(self):
        if (self.scope == "region") != bool(self.region):
            raise ValueError("A region is required for regional search and only accepted for regional search")
        if (self.scope == "viewport") != bool(self.viewport_quote):
            raise ValueError("Quote the requested viewport search scope")
        if bool(self.start) != bool(self.end) or self.start and not self.start < self.end:
            raise ValueError("Provide a start and exclusive end or leave both open")
        if self.start and (self.end - self.start).days > 366:
            raise ValueError("Limit an interactive event search to one year")
        if self.source in self.targets or len(set(self.targets)) != len(self.targets):
            raise ValueError("Use distinct source and comparison collections")
        return self


class BandMask(AnalysisInput):
    band: Band
    encoding: Literal["bits", "classes"] = "bits"
    offset: int = Field(default=0, ge=0, le=30)
    width: int = Field(default=1, ge=1, le=8)
    values: list[int] = Field(min_length=1, max_length=16)
    mode: Literal["keep", "exclude"] = "keep"

    @model_validator(mode="after")
    def validate_width(self):
        if self.encoding == "bits" and (
            self.offset + self.width > 31 or any(not 0 <= value < 2**self.width for value in self.values)
        ):
            raise ValueError("Mask values must fit in the selected bit field")
        return self


class ComparisonBands(AnalysisInput):
    dataset: GeeId
    bands: list[Band] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def validate_bands(self):
        if len(self.bands) not in {1, 3} or len(set(self.bands)) != len(self.bands):
            raise ValueError("Comparison imagery requires one band or three distinct RGB bands")
        return self


class ComparisonStyle(ComparisonBands):
    masks: list[BandMask] = Field(default_factory=list, max_length=10)


class EventMethod(AnalysisInput):
    band: Band = Field(description="Numeric magnitude for the phenomenon, not a confidence or QA code")
    masks: list[BandMask] = Field(default_factory=list, max_length=5)
    threshold: float | None = Field(default=None, description="Physical-value threshold only when requested")
    comparison: list[ComparisonStyle] = Field(min_length=1, max_length=2)


class QualityChoice(AnalysisInput):
    field: str = Field(min_length=1, max_length=130, description="Copy one exact ID from the collection's quality_fields")
    values: list[int] = Field(min_length=1, max_length=16, description="Select documented values for that field")
    mode: Literal["keep", "exclude"] = "keep"


class ComparisonChoice(ComparisonBands):
    masks: list[QualityChoice] = Field(default_factory=list, max_length=10)


class EventMethodChoice(AnalysisInput):
    band: Band = Field(description="Numeric signal band from the source's signal_bands")
    masks: list[QualityChoice] = Field(default_factory=list, max_length=5)
    threshold: float | None = Field(default=None, description="Physical-value threshold only when requested")
    comparison: list[ComparisonChoice] = Field(min_length=1, max_length=2)


class QualityReference(AnalysisInput):
    dataset: GeeId
    band: Band
