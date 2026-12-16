"""Runtime profiles from the official public Earth Engine STAC catalogue."""

from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
import re
from time import monotonic

import httpx

from backend.app.core.errors import WorkflowError
from backend.app.models.workbench import KnowledgeSource
from backend.app.services.gee_knowledge import ReferenceQuery, read_references


@dataclass(frozen=True)
class QualityField:
    band: str
    label: str
    values: dict[int, str]
    offset: int | None = None
    width: int = 1

    @property
    def id(self) -> str:
        return (f"{self.band}:classes" if self.offset is None
                else f"{self.band}:bits:{self.offset}:{self.width}")


@dataclass(frozen=True)
class BandProfile:
    name: str
    description: str
    scale: float
    offset: float
    unit: str
    flags: tuple[dict, ...]
    classes: tuple[dict, ...]
    common_name: str = ""

    @property
    def is_quality(self):
        return bool(self.flags or self.classes or not self.unit and (
            re.search(r"(?:^|_)(?:[Qq][AaCc]\d*|[Mm]ask|[Ff]lags?)($|_)", self.name)
            or re.match(r"\s*(?:quality|confidence|classification|bitmask|flags?|saturation)\b", self.description, re.I)
        ))

    def quality_fields(self):
        if self.classes:
            yield QualityField(self.name, self.description, _values(self.classes))
        for part in self.flags:
            offset, width = part["first_bit"], part["bit_count"]
            label = part.get("description", "")
            if not 1 <= width <= 8 or not 0 <= offset <= 31 - width or re.match(r"^(unused|reserved)\b", label, re.I):
                continue
            values = _values(part.get("values", []))
            if not values and width == 1 and label:
                values = {0: "Flag clear", 1: "Flag set"}
            if values and all(0 <= value < 2**width for value in values):
                yield QualityField(self.name, label, values, offset, width)


def _values(items):
    return {item["value"]: item.get("description", "") for item in items if type(item.get("value")) is int}


@dataclass(frozen=True)
class CollectionProfile:
    id: str
    source: KnowledgeSource
    bands: dict[str, BandProfile]
    start: date
    end: date
    cadence_days: int | None
    bounds: tuple[float, float, float, float]

    def quality_fields(self):
        return {field.id: field for band in self.bands.values() for field in band.quality_fields() if field.values}

    def natural_color_bands(self) -> list[str]:
        result = []
        for color in ("red", "green", "blue"):
            candidates = [band.name for band in self.bands.values() if band.common_name.casefold() == color]
            if not candidates:
                hint = re.compile(rf"^(?:{color})(?:\s+surface reflectance)?$|\(\s*{color}\s*\)", re.I)
                candidates = [band.name for band in self.bands.values() if hint.search(band.description)]
            if len(candidates) != 1:
                raise WorkflowError("display_bands_required", "目录无法唯一确认当前影像的红、绿、蓝波段。请指定波段顺序。")
            result.append(candidates[0])
        return result

    def methods_context(self):
        fields = self.quality_fields()
        verified = {field.band for field in fields.values()}
        return {
            "id": self.id, "cadence_days": self.cadence_days,
            "signal_bands": [{"name": band.name, "description": band.description, "units": band.unit}
                             for band in self.bands.values() if not band.is_quality],
            "quality_fields": {field_id: {"description": field.label, "values": field.values}
                               for field_id, field in fields.items()},
            "unverified_quality_bands": {band.name: band.description for band in self.bands.values()
                                         if band.is_quality and band.name not in verified},
        }


def _documented_flags(article: str, band: str):
    """Extract named bit fields from the official catalogue's rendered band notes."""
    lines = article.splitlines()
    heading = f"Bitmask for {band}"
    for index, line in enumerate(lines):
        if line.strip() == heading:
            break
    else:
        return ()
    parts = []
    for line in lines[index + 1:]:
        field = re.fullmatch(r"Bits?\s+(\d+)(?:\s*[-–]\s*(\d+))?\s*:\s*(.+)", line, re.I)
        value = re.fullmatch(r"(\d+)\s*:\s*(.+)", line)
        if field:
            first = int(field[1])
            parts.append({"first_bit": first, "bit_count": int(field[2] or first) - first + 1,
                          "description": field[3], "values": []})
        elif value and parts:
            parts[-1]["values"].append({"value": int(value[1]), "description": value[2]})
        else:
            break
    return tuple(parts)


def verify_quality_band(profile: CollectionProfile, name: str) -> CollectionProfile:
    band = profile.bands[name]
    document = read_references([ReferenceQuery(kind="dataset", key=profile.id)], f"Bitmask for {name}")
    if not document:
        raise WorkflowError("event_quality_unverified", f"无法读取 {profile.id} 的官方质量说明。")
    _, article = document[0]
    flags = _documented_flags(article, name)
    updated = replace(band, flags=flags) if flags else band
    if not any(updated.quality_fields()):
        raise WorkflowError("event_quality_unverified", f"官方目录未能核实 {profile.id} 的 {name} 质量字段。")
    return replace(profile, bands={**profile.bands, name: updated})


@lru_cache(maxsize=64)
def _document(dataset: str, cache_period: int) -> dict:
    parts = dataset.split("/")
    if len(parts) < 2 or any(not re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in parts):
        raise WorkflowError("catalog_id_invalid", "请指定 Earth Engine 公共目录中的完整数据集 ID。")
    slug = "_".join(parts)
    url = f"https://earthengine-stac.storage.googleapis.com/catalog/{parts[0]}/{slug}.json"
    try:
        response = httpx.get(url, timeout=8)
        response.raise_for_status()
        data = response.json()
        if data["id"] != dataset or data["gee:type"] not in {"image", "image_collection", "table", "feature_collection"}:
            raise ValueError("Expected the requested public dataset")
        return data
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 404:
            raise WorkflowError("catalog_not_found", "官方目录没有这个数据集。", 404) from exc
        raise WorkflowError("catalog_unavailable", "暂时无法连接 Earth Engine 官方目录。", 502) from exc
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise WorkflowError("catalog_unavailable", "暂时无法读取 Earth Engine 官方目录。", 502) from exc


def dataset_document(dataset: str) -> dict:
    return _document(dataset, int(monotonic() // 1800))


@lru_cache(maxsize=64)
def _get(dataset: str, cache_period: int) -> CollectionProfile:
    slug = dataset.replace("/", "_")
    try:
        data = _document(dataset, cache_period)
        if data["gee:type"] != "image_collection":
            raise ValueError("Expected the requested public image collection")
        raw_bands = data["summaries"]["eo:bands"]
        bands = {band["name"]: BandProfile(
            band["name"], " ".join(band.get("description", "").split())[:190],
            float(band.get("gee:scale", 1)), float(band.get("gee:offset", 0)), band.get("gee:units", ""),
            tuple(band.get("gee:bitmask", {}).get("bitmask_parts", [])),
            tuple(band.get("gee:classes", [])),
            band.get("common_name", ""),
        ) for band in raw_bands}
        first, last = data["extent"]["temporal"]["interval"][0]
        bounds = tuple(map(float, data["extent"]["spatial"]["bbox"][0]))
        interval = data.get("gee:interval", {})
        interval_unit = interval.get("unit", "").casefold()
        interval_count = interval.get("interval", 0)
        cadence = int(interval_count) if interval_count and interval_unit in {"day", "days"} else None
        source = KnowledgeSource(title=data["title"],
                                 url=f"https://developers.google.com/earth-engine/datasets/catalog/{slug}")
        return CollectionProfile(dataset, source, bands, date.fromisoformat(first[:10]),
                                 date.fromisoformat(last[:10]), cadence, bounds)
    except (httpx.HTTPError, KeyError, ValueError, TypeError, IndexError) as exc:
        raise WorkflowError("catalog_unavailable", f"无法核实公开影像集 {dataset} 的目录与波段信息。") from exc


def collection_profile(dataset: str) -> CollectionProfile:
    return _get(dataset, int(monotonic() // 1800))
