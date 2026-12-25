"""Per-workspace map presentation for saved raster sources."""

from colorsys import hsv_to_rgb
from contextlib import closing
from dataclasses import dataclass, replace
from itertools import cycle
import json
import re
from typing import Literal
from uuid import uuid4

import ee
from pydantic import Field, model_validator

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AnalysisInput, Band, RasterArtifact
from backend.app.models.workbench import RasterOutputRef, TaskLayer, WorkbenchRun
from backend.app.models.workspace_assets import AssetRecord, Bounds
from backend.app.services import analysis_engine as engine, public_catalog, raster_display, workspace_assets as assets
from backend.app.services.annual_evi import LAND_USE_ASSET
from backend.app.services.earth_engine import current_project
from backend.app.services.lab2 import LAND_USE_NAMES
from backend.app.services.read_cache import ReadCache

PALETTES = {
    "ocean": ["#dbeafe", "#8ab4dc", "#0f4c81", "#0b3b66", "#072442"],
    "vegetation": ["#dcfce7", "#7ed6a8", "#1e9e63", "#157649", "#0d4a2e"],
    "desert": ["#fef3c7", "#f2c97e", "#e09f3e", "#b4761f", "#784a0e"],
    "urban": ["#f1f5f9", "#cbd5e1", "#6c7a89", "#3e4c59", "#0b111a"],
    "glacier": ["#e0f7fe", "#a6e8fa", "#6ad4f5", "#0ea5e9", "#0369a1"],
    "gray": ["#171a20", "#f5f7fa"],
    "terrain": ["#223c63", "#338562", "#a4bd73", "#d2ad79", "#f6f3ee"],
    "sequential": ["#332288", "#4477aa", "#55b9ad", "#d6db75", "#f6e8a5"],
    "diverging": ["#2166ac", "#67a9cf", "#f7f7f7", "#ef8a62", "#b2182b"],
    "heat": ["#181041", "#781e74", "#d44354", "#fa9a45", "#ffffb5"],
}
BRAND_CYCLE = [
    "#0f4c81", "#1e9e63", "#e09f3e", "#6c7a89", "#6ad4f5",
    "#8ab4dc", "#7ed6a8", "#f2c97e", "#3e4c59", "#0ea5e9",
    "#0b3b66", "#157649", "#b4761f", "#cbd5e1", "#0369a1",
]
CONTRAST = ["#0072b2", "#e69f00", "#009e73", "#cc79a7", "#d55e00", "#56b4e9",
            "#a0a0a0", "#6b3894", "#eecc40", "#69272c", "#95ca68", "#272727",
            "#f379bc", "#486e26", "#a8501e", "#032e92", "#6ee5cb", "#bd2b38",
            "#bc9fda", "#00635d", "#fa8e68", "#9d734b", "#5c83ac", "#607008",
            "#b658b4", "#b6d3ff", "#f9cfa1", "#45476c", "#62a206", "#f54c7a",
            "#0cbabb", "#728a42"]
CLASS_MODES = {"classes", "contrast", "brand"}
MAX_DISCOVERED_CLASSES = 64
MAX_CLASS_PIXELS = 40_000_000
_profiles = ReadCache(ttl=120, max_entries=128)
_styled_maps = ReadCache(ttl=1200, max_entries=32)
_unique_values = ReadCache(ttl=1200, max_entries=64)
StyleMode = Literal[
    "original", "ocean", "vegetation", "desert", "urban", "glacier",
    "gray", "terrain", "sequential", "diverging", "heat",
    "classes", "contrast", "brand", "true_color", "false_color", "rgb", "vector",
]


class VectorStyleSpec(AnalysisInput):
    color: str = Field(default="#0f4c81", pattern=r"^#?[0-9a-fA-F]{6}$")
    width: float = Field(default=2.0, ge=0.0, le=12.0)
    stroke_opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    line_type: Literal["solid", "dashed"] = "solid"
    fill_color: str = Field(default="#6ad4f5", pattern=r"^#?[0-9a-fA-F]{6}$")
    fill_opacity: float = Field(default=0.25, ge=0.0, le=1.0)
    point_size: float = Field(default=5.0, ge=1.0, le=20.0)


class StyleRequest(AnalysisInput):
    sampling_bounds: Bounds | None = None
    mode: StyleMode
    bands: list[Band] = Field(default_factory=list, max_length=3)
    minimum: float | None = Field(default=None, allow_inf_nan=False)
    maximum: float | None = Field(default=None, allow_inf_nan=False)
    stretch: Literal["auto", "p2_98", "original", "custom"] | None = None
    reverse: bool = False
    vector_style: VectorStyleSpec | None = None
    hidden_values: list[int] = Field(default_factory=list, max_length=64)
    custom_colors: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_style(self):
        if (self.minimum is None) != (self.maximum is None) or (
                self.minimum is not None and self.minimum >= self.maximum):
            raise ValueError("显示范围需要两个数值，且最小值须小于最大值。")
        if self.mode == "vector":
            if self.bands or self.minimum is not None:
                raise ValueError("矢量样式不使用波段或连续值范围。")
            return self
        if self.mode in PALETTES and len(self.bands) != 1:
            raise ValueError("色带需要选择一个波段。")
        if self.mode == "rgb" and (len(self.bands) != 3 or len(set(self.bands)) != 3):
            raise ValueError("RGB 显示需要三个不同的波段。")
        if self.mode not in {*PALETTES, "rgb"} and self.bands:
            raise ValueError("该样式使用其预设波段。")
        if self.minimum is not None and self.mode not in {*PALETTES, "rgb", "true_color", "false_color"}:
            raise ValueError("该样式没有连续值范围。")
        return self


@dataclass(frozen=True)
class Source:
    id: str
    asset: AssetRecord | None = None
    artifact: RasterArtifact | None = None
    target: raster_display.LayerTarget | None = None
    sampling_bounds: Bounds | None = None

    @property
    def dataset(self) -> str | None:
        return self.artifact.dataset if self.artifact else self.asset.gee_id

    @property
    def is_vector(self) -> bool:
        if self.artifact and self.artifact.asset_type == "FeatureCollection":
            return True
        if self.asset and self.asset.kind == "vector":
            return True
        return False

    @property
    def tile_url(self):
        return self.id + "/tiles/{z}/{x}/{y}.png"

    def feature_collection(self, store):
        if self.artifact and self.artifact.vector_collection:
            return ee.FeatureCollection(ee.deserializer.decode(self.artifact.vector_collection))
        if self.asset and self.asset.gee_id:
            return ee.FeatureCollection(self.asset.gee_id)
        raise WorkflowError("vector_source_missing", "找不到该矢量图层的原始要素集合。", 404)

    def image(self, store, bands):
        if self.artifact:
            raster = engine._restore(self.artifact)
            if self.target and self.target.scene and not set(bands) <= set(raster.bands):
                profile = public_catalog.collection_profile(raster.dataset)
                raster, _ = raster_display._scene_with_bands(self.target, raster, bands, profile)
                if raster.regions:
                    return raster.parts[0][1].clip(engine._union(raster.regions, store))
            return raster.parts[0][1]
        return assets.asset_images(store, self.asset)[0][1]


def _run_source(store, run_id, artifact_id, asset=None):
    artifact = store.get_raster(run_id, artifact_id)
    if not artifact:
        raise WorkflowError("layer_not_found", "未找到对应的分析影像。", 404)
    url = f"/api/workbench/runs/{run_id}/rasters/{artifact_id}"
    owner: WorkbenchRun | None = store.get(run_id)
    layer: TaskLayer | None = next((entry for entry in owner.layers if entry.url == url), None) if owner else None
    target = raster_display.LayerTarget(RasterOutputRef(run_id=run_id, artifact_id=artifact_id), layer, owner, artifact) if layer else None
    return Source(asset_url(asset.id) if asset else url, asset=asset, artifact=artifact, target=target)


def asset_url(asset_id):
    return f"/api/workbench/assets/{asset_id}"


def source_for(store, source_id):
    if ref := RasterOutputRef.from_url(source_id):
        return _run_source(store, ref.run_id, ref.artifact_id)
    if not re.fullmatch(r"/api/workbench/assets/[a-f0-9]{24}", source_id):
        raise WorkflowError("layer_not_found", "未找到对应的图层。", 404)
    asset = assets.asset_get(store, source_id.split("/")[-1])
    if asset.kind not in {"raster", "collection", "vector"}:
        raise WorkflowError("layer_not_raster", "此图层不支持样式配置。")
    if asset.ref == "run_raster":
        return _run_source(store, asset.run_id, asset.output_id, asset)
    return Source(source_id, asset=asset)


def _catalog_data(source):
    if source.dataset and not source.dataset.startswith(("projects/", "users/")) and "/" in source.dataset:
        try:
            return public_catalog.dataset_document(source.dataset)
        except WorkflowError:
            pass
    return {}


def _bands(store, source, metadata):
    if source.is_vector:
        return []
    if source.artifact:
        original = [b for b in (source.artifact.bands or []) if b]
        if not original or original == ["band"]:
            try:
                discovered = assets.gee_read(lambda: source.image(store, []).bandNames().getInfo())
                if isinstance(discovered, list) and discovered:
                    original = [str(b) for b in discovered if str(b).strip()]
            except WorkflowError:
                pass
        if source.target and source.target.scene:
            return list(dict.fromkeys([*original, *[row["name"] for row in metadata if "name" in row]]))
        return original
    known = source.asset.metadata.get("bands")
    return known or assets.gee_read(lambda: source.image(store, []).bandNames().getInfo())


def _rgb(rows, bands):
    found = {}
    tags = {
        "red": r"^(?:red)(?:\s+surface reflectance)?$|\(\s*red\s*\)",
        "green": r"^(?:green)(?:\s+surface reflectance)?$|\(\s*green\s*\)",
        "blue": r"^(?:blue)(?:\s+surface reflectance)?$|\(\s*blue\s*\)",
        "nir": r"^(?:near[ -]infrared|nir)(?:\s+surface reflectance)?$|\(\s*(?:near[ -]infrared|nir)\s*\)",
    }
    for tag, pattern in tags.items():
        present = [row["name"] for row in rows if row.get("name") in bands and row.get("common_name") == tag]
        if not present:
            present = [row["name"] for row in rows if row.get("name") in bands and
                       re.search(pattern, " ".join(row.get("description", "").split()), re.I)]
        if len(present) == 1:
            found[tag] = present[0]
    presets = {}
    for mode, tags in (("true_color", ("red", "green", "blue")), ("false_color", ("nir", "red", "green"))):
        if all(tag in found for tag in tags):
            presets[mode] = [found[tag] for tag in tags]
    return presets


def _class_colors(count):
    colors = CONTRAST[:count]
    index = 0
    while len(colors) < count:
        hue = (index * 0.61803398875) % 1
        rgb = hsv_to_rgb(hue, (.64, .82)[index % 2], (.67, .88, .98)[index % 3])
        color = "#" + "".join(f"{round(channel * 255):02x}" for channel in rgb)
        if color not in colors:
            colors.append(color)
        index += 1
    return colors


def _classes(source, rows, bands):
    if source.artifact and source.artifact.class_metadata and bands:
        items = []
        fallback_colors = _class_colors(len(source.artifact.class_metadata))
        for entry, fallback in zip(source.artifact.class_metadata, fallback_colors):
            color = str(entry.get("color", "")).strip()
            items.append({
                "value": int(entry["value"]),
                "label": str(entry.get("label") or entry["value"]),
                "color": color if color.startswith("#") else (f"#{color}" if re.fullmatch(r"[a-fA-F0-9]{6}", color) else fallback),
            })
        return bands[0], items
    if source.artifact and source.artifact.classes:
        colors = (source.artifact.visualization or {}).get("palette") or CONTRAST
        return bands[0], [{"value": index, "label": str(code), "color": color}
                          for (index, code), color in zip(enumerate(source.artifact.classes), cycle(colors))]
    if source.dataset == LAND_USE_ASSET and bands:
        return bands[0], [{"value": code, "label": f"{code} · {label}", "color": color}
                          for (code, label), color in zip(LAND_USE_NAMES.items(), _class_colors(len(LAND_USE_NAMES)))]
    for name in bands:
        for row in rows:
            if row.get("name") != name:
                continue
            values = [entry for entry in row.get("gee:classes", []) if type(entry.get("value")) is int]
            if values:
                items = []
                values.sort(key=lambda item: item["value"])
                for entry, fallback in zip(values, _class_colors(len(values))):
                    color = str(entry.get("color", "")).lstrip("#")
                    label = str(entry.get("description", "")).strip()
                    items.append({"value": entry["value"], "label": f'{entry["value"]} · {label}' if label else str(entry["value"]),
                                  "color": f"#{color}" if re.fullmatch(r"[a-fA-F0-9]{6}", color) else fallback})
                return name, items
    return None, []


def profile(store, source):
    return _profiles.read((store.path, current_project(), source.id), lambda: _profile(store, source))


def _default_vector_style(source: Source) -> dict:
    raw = (source.artifact.vector_style if source.artifact and source.artifact.vector_style else
           (source.asset.metadata.get("vector_style") if source.asset else None)) or {}
    return {
        "color": raw.get("color", "#0f4c81"),
        "width": float(raw.get("width", 2.0)),
        "strokeOpacity": float(raw.get("strokeOpacity", raw.get("stroke_opacity", 1.0))),
        "lineType": raw.get("lineType", raw.get("line_type", "solid")),
        "fillColor": raw.get("fillColor", raw.get("fill_color", "#6ad4f5")),
        "fillOpacity": float(raw.get("fillOpacity", raw.get("fill_opacity", 0.25))),
        "pointSize": float(raw.get("pointSize", raw.get("point_size", 5.0))),
    }


def _classify_vector_geom_types(names) -> str:
    canonical = set()
    for raw in names:
        t = str(raw or "").strip()
        if t in ("Point", "MultiPoint"):
            canonical.add("point")
        elif t in ("LineString", "MultiLineString", "LinearRing"):
            canonical.add("line")
        elif t in ("Polygon", "MultiPolygon"):
            canonical.add("polygon")
        elif t == "GeometryCollection":
            canonical.add("mixed")
    if not canonical:
        return "mixed"
    return next(iter(canonical)) if len(canonical) == 1 else "mixed"


def detect_vector_geom_type(store, source: Source) -> str:
    if source.artifact and source.artifact.vector_geom_type in {"point", "line", "polygon", "mixed"}:
        return source.artifact.vector_geom_type
    if source.asset:
        known = source.asset.metadata.get("vector_geom_type")
        if known in {"point", "line", "polygon", "mixed"}:
            return known
        if source.asset.kind == "points":
            return "point"
        if source.asset.kind == "region":
            return "polygon"
    try:
        def _sample():
            fc = source.feature_collection(store)
            hist = fc.filter(ee.Filter.notNull([".geo"])).limit(50).map(lambda f: ee.Feature(None, {"_gt": f.geometry().type()})).aggregate_histogram("_gt").getInfo()
            return _classify_vector_geom_types(hist.keys() if isinstance(hist, dict) else [])
        return assets.gee_read(_sample)
    except WorkflowError:
        return "mixed"


def _profile(store, source):
    if source.is_vector:
        return {
            "kind": "vector",
            "layerKind": "vector",
            "vectorGeomType": detect_vector_geom_type(store, source),
            "bands": [],
            "presets": {},
            "classBand": None,
            "classes": [],
            "units": {},
            "terrain": [],
            "discoverClasses": False,
            "vectorStyle": _default_vector_style(source),
        }
    doc = _catalog_data(source)
    rows = doc.get("summaries", {}).get("eo:bands", [])
    bands = _bands(store, source, rows)
    shown = (source.artifact.visualization or {}).get("bands", bands) if source.artifact else bands[:1]
    class_band, categories = _classes(source, rows, shown[:1] or bands[:1]) if len(shown) != 3 else (None, [])
    units = {band["name"]: band["gee:units"] for band in rows if band.get("gee:units") and band["name"] in bands
             and (float(band.get("gee:scale", 1)) == 1 and float(band.get("gee:offset", 0)) == 0 or
                  source.target and source.target.scene)}
    terrain = [band for band in bands if re.search(r"elevation|^dem$", band, re.I)]
    presets = _rgb(rows, bands)
    rgb = len(shown) == 3 or presets or (not doc and len(bands) >= 3)
    kind = "categorical" if categories else "imagery" if rgb else "continuous"
    layer_kind = "raster_multiband" if kind == "imagery" else "raster_singleband"
    discover = bool(not categories and not terrain and len(bands) == 1)
    return {"kind": kind, "layerKind": layer_kind, "bands": bands, "presets": presets, "classBand": class_band,
            "classes": categories, "units": units, "terrain": terrain, "discoverClasses": discover}


def _table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workbench_layer_styles (
        version TEXT PRIMARY KEY, source TEXT NOT NULL, payload TEXT NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS workbench_layer_style_source ON workbench_layer_styles (source)")


def _read(store, source_id, version=None):
    with closing(store.connect()) as db, db:
        _table(db)
        if version:
            row = db.execute("SELECT version, payload FROM workbench_layer_styles WHERE source=? AND version=?",
                             (source_id, version)).fetchone()
        else:
            row = db.execute("SELECT version, payload FROM workbench_layer_styles WHERE source=? ORDER BY rowid DESC LIMIT 1",
                             (source_id,)).fetchone()
    return (row[0], json.loads(row[1])) if row else (None, None)


def _save(store, source_id, version, payload, *, initial=False):
    with closing(store.connect()) as db, db:
        _table(db)
        db.execute("BEGIN IMMEDIATE")
        if initial and db.execute("SELECT 1 FROM workbench_layer_styles WHERE source=?", (source_id,)).fetchone():
            return
        db.execute("INSERT INTO workbench_layer_styles VALUES (?, ?, ?)", (version, source_id, json.dumps(payload)))
        db.execute("""DELETE FROM workbench_layer_styles WHERE source=? AND rowid NOT IN
                   (SELECT rowid FROM workbench_layer_styles WHERE source=? ORDER BY rowid DESC LIMIT 8)""",
                   (source_id, source_id))


def current(store, source_id, tile_url):
    version, saved = _read(store, source_id)
    if not saved or saved["mode"] == "original":
        return {"tile_url": tile_url}
    return {"tile_url": f"{tile_url}?display={version}", "display": saved}


def saved_display(store, source_id):
    _, saved = _read(store, source_id)
    if saved and saved["mode"] != "original":
        return saved


def default_class_style(store, asset):
    if asset.ref != "gee" or (asset.gee_id != LAND_USE_ASSET and
                               (asset.origin != "catalog" or len(asset.metadata.get("bands", [])) != 1)):
        return
    source_id = asset_url(asset.id)
    _, saved = _read(store, source_id)
    if saved and saved["mode"] in CLASS_MODES:
        return
    source = Source(source_id, asset=asset)
    info = profile(store, source)
    if info["classes"]:
        try:
            apply(store, source, StyleRequest(mode="classes"), info=info, initial=not saved)
        except WorkflowError:
            pass


def _select_with_singleband_fallback(image, bands: list[str]):
    """Selects requested bands; for single-band images, safely falls back to select([0]) if band name is mismatched."""
    if len(bands) == 1:
        try:
            return image.select(bands)
        except ee.EEException:
            return image.select([0]).rename(bands)
    return image.select(bands)


def _tile_image(store, source, saved):
    if saved.get("mode") == "vector":
        vs = saved.get("vector_style") or _default_vector_style(source)
        fc = source.feature_collection(store)
        stroke_hex = str(vs.get("color", "#0f4c81")).lstrip("#")
        stroke_op = float(vs.get("strokeOpacity", vs.get("stroke_opacity", 1.0)))
        stroke_width = float(vs.get("width", 2.0))
        stroke_alpha = f"{max(0, min(255, round(stroke_op * 255))):02x}"
        fill_hex = str(vs.get("fillColor", vs.get("fill_color", "#6ad4f5"))).lstrip("#")
        fill_op = float(vs.get("fillOpacity", vs.get("fill_opacity", 0.25)))
        fill_alpha = f"{max(0, min(255, round(fill_op * 255))):02x}"
        line_type = "dashed" if vs.get("lineType", vs.get("line_type")) == "dashed" else "solid"
        styled = fc.style(
            color=f"{stroke_hex}{stroke_alpha}" if stroke_op > 0 and stroke_width > 0 else "00000000",
            fillColor=f"{fill_hex}{fill_alpha}" if fill_op > 0 else "00000000",
            width=stroke_width,
            lineType=line_type,
            pointSize=float(vs.get("pointSize", vs.get("point_size", 5.0))),
        )
        return styled.getMapId({"format": "png"})["tile_fetcher"]
    bands = saved["visualization"]["bands"]
    raw_image = source.image(store, bands)

    def render(image):
        if values := saved.get("values"):
            hidden = saved.get("hidden_values", [])
            if hidden:
                image = image.updateMask(image.remap(hidden, [0] * len(hidden), 1))
            indexes = list(range(len(values)))
            if saved.get("class_discovery") == "sampled" or (saved.get("sampling_bounds") and saved.get("class_discovery") == "exact"):
                # Reserve a neutral color for valid classes missing from the coarse histogram.
                image = image.remap(values, indexes, len(values)).updateMask(image.mask())
            else:
                image = image.remap(values, indexes)
            image = image.rename(bands)
        return image.getMapId({**saved["visualization"], "format": "png"})["tile_fetcher"]

    try:
        return render(raw_image.select(bands))
    except ee.EEException as exc:
        if len(bands) == 1 and "band pattern" in str(exc).lower():
            return render(raw_image.select([0]).rename(bands))
        raise


def tile_fetcher(store, source_id, version):
    def load():
        _, saved = _read(store, source_id, version)
        if not saved or saved["mode"] == "original":
            raise WorkflowError("style_not_found", "找不到该图层的显示版本。请刷新图层。", 404)
        return assets.gee_read(lambda: _tile_image(store, source_for(store, source_id), saved))

    return _styled_maps.read((store.path, current_project(), source_id, version), load)


def _sampling_roi(store, source: Source, image):
    """Resolves a bounded sampling ROI for stretch / unique-value reducers without rewriting analysis bounds."""
    if source.sampling_bounds is not None:
        west, south, east, north = source.sampling_bounds
        if not (-180 <= west < east <= 180 and -90 <= south < north <= 90 and east - west < 180):
            raise WorkflowError("style_viewport", "请放大到局部区域后重新选择视野。")
        return ee.Geometry.Rectangle(list(source.sampling_bounds), proj="EPSG:4326", geodesic=False)
    if source.artifact and source.artifact.regions:
        return engine._union(source.artifact.regions, store)
    for bounds in (
        source.artifact.bounds if source.artifact else None,
        source.target.layer.bounds if source.target else None,
        source.asset.metadata.get("bounds") if source.asset else None,
    ):
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
            continue
        try:
            west, south, east, north = map(float, bounds)
        except (ValueError, TypeError):
            continue
        if -180 <= west < east <= 180 and -90 <= south < north <= 90 and east - west < 180:
            return ee.Geometry.Rectangle([west, south, east, north], proj="EPSG:4326", geodesic=False)
    return image.geometry()


def _ranges(store, source, bands, common_stretch, percentiles=(5, 95)):
    p_low, p_high = percentiles
    raw_image = source.image(store, bands)
    image = _select_with_singleband_fallback(raw_image, bands)
    roi = _sampling_roi(store, source, image)
    projection = image.select([0]).projection()
    try:
        ranges = image.reduceRegion(ee.Reducer.percentile([p_low, p_high]), roi, projection.nominalScale(), projection,
                                    bestEffort=True, maxPixels=150_000, tileScale=4).getInfo()
    except ee.EEException as exc:
        if len(bands) == 1 and "band pattern" in str(exc).lower():
            image = raw_image.select([0]).rename(bands)
            projection = image.projection()
            ranges = image.reduceRegion(ee.Reducer.percentile([p_low, p_high]), roi, projection.nominalScale(), projection,
                                        bestEffort=True, maxPixels=150_000, tileScale=4).getInfo()
        else:
            raise
    lows, highs = [], []
    for band in bands:
        low, high = ranges.get(f"{band}_p{p_low}"), ranges.get(f"{band}_p{p_high}")
        if low is None or high is None:
            raise WorkflowError("no_valid_pixels", "无法从此影像估计显示范围。可以手填最小值和最大值。")
        lows.append(low)
        highs.append(high if high > low else low + 1)
    return ([min(lows)] * len(bands), [max(highs)] * len(bands)) if common_stretch else (lows, highs)


def _discover_classes(store, source, band):
    def read():
        raw_image = source.image(store, [band])
        try:
            image = raw_image.select([band])
            btypes = image.bandTypes().getInfo()
            target_band = band
        except ee.EEException as exc:
            if "band pattern" in str(exc).lower():
                image = raw_image.select([0])
                btypes = image.bandTypes().getInfo()
                target_band = next(iter(btypes.keys()), band)
            else:
                raise
        if btypes[target_band]["precision"] != "int":
            raise WorkflowError("style_classes_required", "按唯一值显示需要整数编码的单波段栅格。")
        projection = image.projection()
        roi = _sampling_roi(store, source, image)

        def histogram(best_effort):
            statistics = image.reduceRegion(ee.Reducer.frequencyHistogram().unweighted(), roi,
                                            projection.nominalScale(), projection, bestEffort=best_effort,
                                            maxPixels=MAX_CLASS_PIXELS, tileScale=4)
            return ee.Dictionary(statistics.get(target_band, {})).keys().slice(0, MAX_DISCOVERED_CLASSES + 1).getInfo()

        method = "exact"
        try:
            values = histogram(False)
        except ee.EEException as exc:
            if "too many pixels" not in str(exc).lower():
                raise
            method = "sampled"
            values = histogram(True)
        if not 0 < len(values) <= MAX_DISCOVERED_CLASSES:
            raise WorkflowError("style_classes_required", f"唯一值样式支持 1 到 {MAX_DISCOVERED_CLASSES} 个编码。")
        return sorted(int(float(value)) for value in values), method

    values, method = _unique_values.read((store.path, current_project(), source.id, band, source.sampling_bounds), lambda: assets.gee_read(read))
    return [{"value": value, "label": str(value), "color": color}
            for value, color in zip(values, _class_colors(len(values)))], method


def discover_unique_values(store, source: Source, band: str | None = None, sampling_bounds=None) -> dict:
    """Samples discrete integer unique values for a single-band raster via frequencyHistogram."""
    if source.is_vector:
        raise WorkflowError("layer_not_raster", "矢量图层不支持栅格唯一值采样。")
    info = profile(store, source)
    target_band = band or (info["bands"][0] if info["bands"] else None)
    if not target_band:
        raise WorkflowError("style_bands_required", "找不到可采样的波段。")
    if info["classes"] and target_band == info["classBand"]:
        return {"band": target_band, "classes": info["classes"], "method": "metadata"}
    if sampling_bounds:
        source = replace(source, sampling_bounds=tuple(sampling_bounds))
    classes, method = _discover_classes(store, source, target_band)
    return {"band": target_band, "classes": classes, "method": method}


def apply(store, source, request: StyleRequest, *, info=None, initial=False):
    version = uuid4().hex
    if request.mode == "vector":
        if not source.is_vector:
            raise WorkflowError("layer_not_vector", "该图层不是矢量图层。")
        spec = request.vector_style or VectorStyleSpec()
        vs = {
            "color": spec.color if spec.color.startswith("#") else f"#{spec.color}",
            "width": spec.width,
            "strokeOpacity": spec.stroke_opacity,
            "lineType": spec.line_type,
            "fillColor": spec.fill_color if spec.fill_color.startswith("#") else f"#{spec.fill_color}",
            "fillOpacity": spec.fill_opacity,
            "pointSize": spec.point_size,
        }
        saved = {"mode": "vector", "legend_type": "vector", "values": [], "visualization": {}, "legend": {}, "unit": "", "vector_style": vs}
        fetcher = assets.gee_read(lambda: _tile_image(store, source, saved))
        _save(store, source.id, version, saved, initial=initial)
        _styled_maps.read((store.path, current_project(), source.id, version), lambda: fetcher)
        return {"tile_url": f"{source.tile_url}?display={version}", "display": saved}

    if request.mode == "original":
        info = info or profile(store, source)
        if info["classes"]:
            request = StyleRequest(mode="classes")
        else:
            _save(store, source.id, version, {"mode": "original"})
            return current(store, source.id, source.tile_url)

    info = info or profile(store, source)
    if request.sampling_bounds:
        source = replace(source, sampling_bounds=request.sampling_bounds)
    bands = list(request.bands)
    values = []
    unit = ""
    legend_type = "gradient"
    if request.mode in CLASS_MODES:
        legend_type = "categorical"
        method = "metadata"
        classes = info["classes"]
        class_band = info["classBand"]
        if not classes and info.get("discoverClasses"):
            class_band = info["bands"][0]
            classes, method = _discover_classes(store, source, class_band)
        if not classes:
            raise WorkflowError("style_classes_required", "该影像没有可核对的分类编码。")
        if request.mode == "brand":
            base_colors = [color for _, color in zip(classes, cycle(BRAND_CYCLE))]
        elif request.mode == "classes":
            base_colors = [category["color"] for category in classes]
        else:
            base_colors = _class_colors(len(classes))
        colors = []
        for category, fallback_color in zip(classes, base_colors):
            override = request.custom_colors.get(str(category["value"]))
            if override and re.fullmatch(r"#?[0-9a-fA-F]{6}", override.strip()):
                c = override.strip()
                colors.append(c if c.startswith("#") else f"#{c}")
            else:
                colors.append(fallback_color)
        values = [item["value"] for item in classes]
        visualization = {"bands": [class_band], "min": [0], "max": [max(1, len(values) - 1)],
                         "palette": colors if len(colors) > 1 else colors * 2}
        hidden_set = set(request.hidden_values or [])
        legend = {category["label"]: color for category, color in zip(classes, colors) if category["value"] not in hidden_set}
    else:
        if info["classes"]:
            raise WorkflowError("style_categories_required", "分类栅格请使用唯一值样式。")
        if request.mode in {"true_color", "false_color"}:
            bands = info["presets"].get(request.mode, [])
        elif len(bands) == 1 and bands[0] not in info["bands"] and len(info["bands"]) == 1:
            bands = [info["bands"][0]]
        if not bands or not set(bands) <= set(info["bands"]):
            raise WorkflowError("style_bands_required", "该影像没有这些显示波段。")
        percentiles = (2, 98) if request.stretch == "p2_98" else (5, 95)
        if request.minimum is None:
            base = source.artifact.visualization if source.artifact else None
            use_base = (
                base and not request.sampling_bounds and not source.artifact.classes
                and bands == base.get("bands", source.artifact.bands)
                and request.mode != "true_color"
                and request.stretch != "p2_98"
            )
            if use_base and base.get("min") is not None and base.get("max") is not None:
                lows, highs = (base[key] if isinstance(base[key], list) else [base[key]] for key in ("min", "max"))
            else:
                lows, highs = assets.gee_read(lambda: _ranges(store, source, bands, request.mode == "true_color", percentiles))
        else:
            lows, highs = [request.minimum] * len(bands), [request.maximum] * len(bands)
        visualization = {"bands": bands, "min": lows, "max": highs}
        legend = {}
        if colors := PALETTES.get(request.mode):
            ordered_colors = list(reversed(colors)) if request.reverse else list(colors)
            visualization["palette"] = ordered_colors
            legend = {f"{lows[0] + (highs[0] - lows[0]) * index / (len(ordered_colors) - 1):.6g}": color
                      for index, color in enumerate(ordered_colors)}
            unit = info["units"].get(bands[0], "")
            legend_type = "gradient"
        else:
            legend_type = "rgb"
    saved = {
        "mode": request.mode,
        "legend_type": legend_type,
        "values": values,
        "visualization": visualization,
        "legend": legend,
        "unit": unit,
        "reverse": request.reverse,
    }
    if request.sampling_bounds:
        saved["sampling_bounds"] = request.sampling_bounds
    if request.mode in CLASS_MODES:
        saved["class_discovery"] = method
        if method == "sampled" or (method == "exact" and request.sampling_bounds):
            visualization["max"] = [len(values)]
            visualization["palette"] = [*colors, "#9098a1"]
            legend["其他未识别值"] = "#9098a1"
    if request.stretch:
        saved["stretch"] = request.stretch
    if request.hidden_values:
        saved["hidden_values"] = request.hidden_values
    if request.custom_colors:
        saved["custom_colors"] = request.custom_colors
    if request.minimum is not None:
        saved["range"] = [request.minimum, request.maximum]
    # A successful map registration keeps invalid or unavailable styles from replacing a working display.
    fetcher = assets.gee_read(lambda: _tile_image(store, source, saved))
    _save(store, source.id, version, saved, initial=initial)
    _styled_maps.read((store.path, current_project(), source.id, version), lambda: fetcher)
    return {"tile_url": f"{source.tile_url}?display={version}", "display": saved}
