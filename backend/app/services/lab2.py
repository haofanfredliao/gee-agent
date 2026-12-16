"""Deterministic Earth Engine workflows and local persistence for Lab 2."""

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from time import monotonic
from typing import TypeVar

import ee
from pydantic import BaseModel

from backend.app.core.config import _project_root
from backend.app.core.errors import WorkflowError
from backend.app.models.lab2 import AnnualEviProduct, AnnualEviSpec, DistrictResult, LandUseRow, SceneStats
from backend.app.services.annual_evi import (
    DATASET, DISTRICT_ASSET, LAND_USE_ASSET, RECIPE, SCL_RECIPE, _annual_image, _districts, _scenes,
)
from backend.app.services.earth_engine import initialize_gee, scope_key
from backend.app.services.grouped_raster import grouped_mean_counts, rows_from_groups

METHOD = {
    "dataset": DATASET,
    "boundary_asset": DISTRICT_ASSET,
    "land_use_asset": LAND_USE_ASSET,
    "scene_cloud_filter": "CLOUDY_PIXEL_PERCENTAGE < threshold (scene metadata)",
    "pixel_mask": "Lab 2 (2021): QA60 cloud/cirrus bits 10 and 11. Other years: SCL excludes classes 0, 1, 3, 8, 9, 10, 11.",
    "evi": "2.5 * (NIR - red) / (NIR + 6 * red - 7.5 * blue + 1), reflectance scale 0.0001",
    "annual_reducer": "Median of per-scene EVI, then clipped to Hong Kong",
    "district_reducer": "Lab 2 (2021): group means and valid-pixel counts at 10 m on the EVI projection; exclude land-use code 0. Other years: use the land-use scale and CRS.",
    "recipe": RECIPE,
}
LAND_USE_NAMES = {
    1: "Private Residential", 2: "Public Residential", 3: "Rural Settlement",
    11: "Commercial/Business and Office", 21: "Industrial Land",
    22: "Industrial Estates/Science and Technology Parks", 23: "Warehouse and Open Storage",
    31: "Government, Institutional and Community Facilities", 32: "Open Space and Recreation",
    41: "Roads and Transport Facilities", 42: "Railways", 43: "Airport", 44: "Port Facilities",
    51: "Cemeteries/Funeral Facilities",
    52: "Utilities", 53: "Vacant Land/Construction in Progress", 54: "Others",
    61: "Agricultural Land", 62: "Fish Ponds/Gei Wais", 71: "Woodland", 72: "Shrubland",
    73: "Grassland", 74: "Mangrove/Swamp", 81: "Badland", 83: "Rocky Shore",
    91: "Reservoirs", 92: "Streams and Nullahs",
}


def _stable_id(*parts: object) -> str:
    encoded = json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:24]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


Stored = TypeVar("Stored", AnnualEviProduct, DistrictResult)


class Lab2Store:
    def __init__(self, path: Path | None = None):
        self.path = path or _project_root() / "data" / "lab2.sqlite3"

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.execute("""CREATE TABLE IF NOT EXISTS lab2_records (
            kind TEXT NOT NULL, id TEXT NOT NULL, parent_id TEXT, payload TEXT NOT NULL,
            PRIMARY KEY (kind, id)
        )""")
        return conn

    def get(self, model: type[Stored], record_id: str) -> Stored | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT payload FROM lab2_records WHERE kind = ? AND id = ?",
                               (model.__name__, record_id)).fetchone()
        return model.model_validate_json(row[0]) if row else None

    def put(self, value: Stored, parent_id: str | None = None) -> Stored:
        with closing(self._connect()) as conn, conn:
            conn.execute("INSERT OR IGNORE INTO lab2_records VALUES (?, ?, ?, ?)",
                         (type(value).__name__, value.id, parent_id, value.model_dump_json()))
            row = conn.execute("SELECT payload FROM lab2_records WHERE kind = ? AND id = ?",
                               (type(value).__name__, value.id)).fetchone()
        return type(value).model_validate_json(row[0])

    def results(self, product_id: str) -> list[DistrictResult]:
        with closing(self._connect()) as conn:
            rows = conn.execute("SELECT payload FROM lab2_records WHERE kind = ? AND parent_id = ? ORDER BY rowid",
                                (DistrictResult.__name__, product_id)).fetchall()
        return [DistrictResult.model_validate_json(row[0]) for row in rows]


def _scene_metadata(spec: AnnualEviSpec, *, include_ids: bool) -> tuple[SceneStats, list[str]]:
    initialize_gee()
    scenes = _scenes(spec)
    request = {"count": scenes.size(), "min_cloud": scenes.aggregate_min("CLOUDY_PIXEL_PERCENTAGE"),
               "max_cloud": scenes.aggregate_max("CLOUDY_PIXEL_PERCENTAGE")}
    if include_ids:
        request["ids"] = scenes.aggregate_array("system:index").sort()
    values = ee.Dictionary(request).getInfo()
    return SceneStats(count=values["count"], min_cloud=values.get("min_cloud"), max_cloud=values.get("max_cloud")), values.get("ids", [])


def preview_scenes(spec: AnnualEviSpec) -> SceneStats:
    return _scene_metadata(spec, include_ids=False)[0]


def create_annual_evi(spec: AnnualEviSpec, store: Lab2Store) -> AnnualEviProduct:
    scenes, scene_ids = _scene_metadata(spec, include_ids=True)
    if not scenes.count:
        raise WorkflowError("no_scenes", "No Sentinel-2 scenes match the year and scene cloud limit.")
    if len(scene_ids) != scenes.count or len(set(scene_ids)) != scenes.count:
        raise WorkflowError("invalid_scene_ids", "Earth Engine did not return a unique ID for every scene.", 502)
    recipe = RECIPE if spec.year == 2021 else SCL_RECIPE
    product_id = _stable_id(recipe, spec.model_dump(), scene_ids)
    return store.put(AnnualEviProduct(id=product_id, spec=spec, scenes=scenes, scene_ids=scene_ids,
                                     recipe=recipe, created_at=_now()))


def get_product(store: Lab2Store, product_id: str) -> AnnualEviProduct:
    product = store.get(AnnualEviProduct, product_id)
    if product is None:
        raise WorkflowError("product_not_found", "Select an existing annual EVI product or create one first.", 404)
    return product


def _build_tile_fetcher(product: AnnualEviProduct):
    initialize_gee()
    return _annual_image(product).getMapId({
        "min": 0, "max": 0.75, "palette": ["f7edcd", "a0bd62", "176b4b", "003c2e"],
    })["tile_fetcher"]


@lru_cache(maxsize=16)
def _cached_tile_fetcher(product_json: str, window: int, _workspace: str | None):
    # Refresh map IDs periodically. Pixel data still comes from GEE on demand.
    return _build_tile_fetcher(AnnualEviProduct.model_validate_json(product_json))


def tile_fetcher(product: AnnualEviProduct):
    if scope_key():
        initialize_gee()
    return _cached_tile_fetcher(product.model_dump_json(), int(monotonic() // 1200), scope_key())


def districts_geojson() -> dict:
    initialize_gee()
    return _districts().map(lambda f: ee.Feature(f.geometry().simplify(100), f.toDictionary(["NAME_EN", "NAME_TC"]))).getInfo()


def summarize_district(product: AnnualEviProduct, district: str, store: Lab2Store) -> DistrictResult:
    saved = store.get(DistrictResult, _stable_id(product.id, district, LAND_USE_ASSET))
    if saved:
        return saved
    initialize_gee()
    matches = _districts().filter(ee.Filter.Or(
        ee.Filter.inList("NAME_EN", [district, f"{district} District"]), ee.Filter.eq("NAME_TC", district),
    ))
    name = matches.aggregate_first("NAME_EN").getInfo()
    if not name:
        raise WorkflowError("district_not_found", "Select an official Hong Kong district on the map.", 404)
    result_id = _stable_id(product.id, name, LAND_USE_ASSET)
    if name != district:
        saved = store.get(DistrictResult, result_id)
        if saved:
            return saved

    land_use = ee.Image(LAND_USE_ASSET).select([0]).rename("land_use").toInt()
    evi = _annual_image(product)
    if product.recipe == RECIPE:
        # Preserve the original reduceRegion grid, which comes from the first band (annual EVI).
        land_use = land_use.updateMask(land_use.gt(0))
        scale = 10
        crs = evi.projection().crs()
        reduction_grid = {"scale": scale}
    else:
        projection = land_use.projection()
        scale = projection.nominalScale()
        crs = projection.crs()
        reduction_grid = {"scale": scale, "crs": crs}
    stats = grouped_mean_counts(evi, land_use, matches.geometry(), paired=True, **reduction_grid)
    output = ee.Dictionary({"stats": stats, "scale_m": scale, "crs": crs}).getInfo()
    rows = []
    for group in rows_from_groups(output["stats"]):
        code = int(group["code"])
        count = int(group["count"])
        if count and group.get("mean") is not None:
            rows.append(LandUseRow(code=code, label=LAND_USE_NAMES.get(code, f"Land use {code}"),
                                   mean_evi=group["mean"], valid_pixels=count))
    if not rows:
        raise WorkflowError("no_valid_pixels", f"No valid EVI and land-use pixels overlap in {name}.")
    return store.put(DistrictResult(id=result_id, product_id=product.id, district=name, rows=rows,
                                    scale_m=output["scale_m"], crs=output["crs"], created_at=_now()), product.id)
