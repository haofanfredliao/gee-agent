"""Per-workspace map presentation for saved raster sources."""

from contextlib import closing
from dataclasses import dataclass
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
from backend.app.models.workspace_assets import AssetRecord
from backend.app.services import analysis_engine as engine, public_catalog, raster_display, workspace_assets as assets
from backend.app.services.earth_engine import current_project
from backend.app.services.read_cache import ReadCache

PALETTES = {
    "gray": ["#171a20", "#f5f7fa"],
    "terrain": ["#223c63", "#338562", "#a4bd73", "#d2ad79", "#f6f3ee"],
    "sequential": ["#332288", "#4477aa", "#55b9ad", "#d6db75", "#f6e8a5"],
    "heat": ["#181041", "#781e74", "#d44354", "#fa9a45", "#ffffb5"],
}
CONTRAST = ["#0072b2", "#e69f00", "#009e73", "#cc79a7", "#d55e00", "#56b4e9",
            "#a0a0a0", "#6b3894", "#eecc40", "#69272c", "#95ca68", "#272727"]
_profiles = ReadCache(ttl=120, max_entries=128)
_styled_maps = ReadCache(ttl=1200, max_entries=32)
StyleMode = Literal["original", "gray", "terrain", "sequential", "heat", "classes", "contrast",
                    "true_color", "false_color", "rgb"]


class StyleRequest(AnalysisInput):
    mode: StyleMode
    bands: list[Band] = Field(default_factory=list, max_length=3)
    minimum: float | None = Field(default=None, allow_inf_nan=False)
    maximum: float | None = Field(default=None, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_style(self):
        if (self.minimum is None) != (self.maximum is None) or (
                self.minimum is not None and self.minimum >= self.maximum):
            raise ValueError("显示范围需要两个数值，且最小值须小于最大值。")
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

    @property
    def dataset(self) -> str | None:
        return self.artifact.dataset if self.artifact else self.asset.gee_id

    @property
    def tile_url(self):
        return self.id + "/tiles/{z}/{x}/{y}.png"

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
        raise WorkflowError("layer_not_found", "未找到对应的影像图层。", 404)
    asset = assets.asset_get(store, source_id.split("/")[-1])
    if asset.kind not in {"raster", "collection"}:
        raise WorkflowError("layer_not_raster", "此图层不是影像。")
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
    if source.artifact:
        original = source.artifact.bands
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


def _classes(source, rows, bands):
    if source.artifact and source.artifact.classes:
        colors = (source.artifact.visualization or {}).get("palette") or CONTRAST
        return bands[0], [{"value": index, "label": str(code), "color": color}
                          for (index, code), color in zip(enumerate(source.artifact.classes), cycle(colors))]
    for name in bands:
        for row in rows:
            if row.get("name") != name:
                continue
            values = [entry for entry in row.get("gee:classes", []) if type(entry.get("value")) is int]
            if values:
                items = []
                for index, entry in enumerate(sorted(values, key=lambda item: item["value"])):
                    color = str(entry.get("color", "")).lstrip("#")
                    label = str(entry.get("description", "")).strip()
                    items.append({"value": entry["value"], "label": f'{entry["value"]} · {label}' if label else str(entry["value"]),
                                  "color": f"#{color}" if re.fullmatch(r"[a-fA-F0-9]{6}", color) else CONTRAST[index % len(CONTRAST)]})
                return name, items
    return None, []


def profile(store, source):
    return _profiles.read((store.path, current_project(), source.id), lambda: _profile(store, source))


def _profile(store, source):
    doc = _catalog_data(source)
    rows = doc.get("summaries", {}).get("eo:bands", [])
    bands = _bands(store, source, rows)
    class_band, categories = _classes(source, rows, bands)
    units = {band["name"]: band["gee:units"] for band in rows if band.get("gee:units") and band["name"] in bands
             and (float(band.get("gee:scale", 1)) == 1 and float(band.get("gee:offset", 0)) == 0 or
                  source.target and source.target.scene)}
    terrain = [band for band in bands if re.search(r"elevation|^dem$", band, re.I)]
    return {"bands": bands, "presets": _rgb(rows, bands), "classBand": class_band, "classes": categories,
            "units": units, "terrain": terrain}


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
    if asset.origin != "catalog" or asset.ref != "gee" or len(asset.metadata.get("bands", [])) != 1:
        return
    source_id = asset_url(asset.id)
    if _read(store, source_id)[1]:
        return
    source = Source(source_id, asset=asset)
    info = profile(store, source)
    if info["classes"]:
        try:
            apply(store, source, StyleRequest(mode="classes"), info=info, initial=True)
        except WorkflowError:
            pass


def _tile_image(store, source, saved):
    bands = saved["visualization"]["bands"]
    image = source.image(store, bands).select(bands)
    if values := saved.get("values"):
        image = image.remap(values, list(range(len(values)))).rename(bands)
    return image.getMapId({**saved["visualization"], "format": "png"})["tile_fetcher"]


def tile_fetcher(store, source_id, version):
    def load():
        _, saved = _read(store, source_id, version)
        if not saved or saved["mode"] == "original":
            raise WorkflowError("style_not_found", "找不到该图层的显示版本。请刷新图层。", 404)
        return assets.gee_read(lambda: _tile_image(store, source_for(store, source_id), saved))

    return _styled_maps.read((store.path, current_project(), source_id, version), load)


def _ranges(store, source, bands, common_stretch):
    image = source.image(store, bands).select(bands)
    roi = engine._union(source.artifact.regions, store) if source.artifact and source.artifact.regions else image.geometry()
    projection = image.select([0]).projection()
    ranges = image.reduceRegion(ee.Reducer.percentile([5, 95]), roi, projection.nominalScale(), projection,
                                bestEffort=True, maxPixels=150_000, tileScale=4).getInfo()
    lows, highs = [], []
    for band in bands:
        low, high = ranges.get(f"{band}_p5"), ranges.get(f"{band}_p95")
        if low is None or high is None:
            raise WorkflowError("no_valid_pixels", "无法从此影像估计显示范围。可以手填最小值和最大值。")
        lows.append(low)
        highs.append(high if high > low else low + 1)
    return ([min(lows)] * len(bands), [max(highs)] * len(bands)) if common_stretch else (lows, highs)


def apply(store, source, request: StyleRequest, *, info=None, initial=False):
    version = uuid4().hex
    if request.mode == "original":
        _save(store, source.id, version, {"mode": "original"})
        return current(store, source.id, source.tile_url)

    info = info or profile(store, source)
    bands = request.bands
    values = []
    unit = ""
    if request.mode in {"classes", "contrast"}:
        classes = info["classes"]
        if not classes:
            raise WorkflowError("style_classes_required", "该影像没有可核对的分类编码。")
        colors = [category["color"] for category in classes] if request.mode == "classes" else [
            color for _, color in zip(classes, cycle(CONTRAST))]
        values = [item["value"] for item in classes]
        visualization = {"bands": [info["classBand"]], "min": [0], "max": [max(1, len(values) - 1)],
                         "palette": colors if len(colors) > 1 else colors * 2}
        legend = {category["label"]: color for category, color in zip(classes, colors)}
    else:
        if request.mode in {"true_color", "false_color"}:
            bands = info["presets"].get(request.mode, [])
        if not bands or not set(bands) <= set(info["bands"]):
            raise WorkflowError("style_bands_required", "该影像没有这些显示波段。")
        if request.minimum is None:
            base = source.artifact.visualization if source.artifact else None
            if base and not source.artifact.classes and bands == base.get("bands", source.artifact.bands) and request.mode != "true_color":
                lows, highs = (base[key] if isinstance(base[key], list) else [base[key]] for key in ("min", "max"))
            else:
                lows, highs = assets.gee_read(lambda: _ranges(store, source, bands, request.mode == "true_color"))
        else:
            lows, highs = [request.minimum] * len(bands), [request.maximum] * len(bands)
        visualization = {"bands": bands, "min": lows, "max": highs}
        legend = {}
        if colors := PALETTES.get(request.mode):
            visualization["palette"] = colors
            legend = {f"{lows[0] + (highs[0] - lows[0]) * index / (len(colors) - 1):.6g}": color
                      for index, color in enumerate(colors)}
            unit = info["units"].get(bands[0], "")
    saved = {"mode": request.mode, "values": values, "visualization": visualization, "legend": legend, "unit": unit}
    if request.minimum is not None:
        saved["range"] = [request.minimum, request.maximum]
    # A successful map registration keeps invalid or unavailable styles from replacing a working display.
    fetcher = assets.gee_read(lambda: _tile_image(store, source, saved))
    _save(store, source.id, version, saved, initial=initial)
    _styled_maps.read((store.path, current_project(), source.id, version), lambda: fetcher)
    return {"tile_url": f"{source.tile_url}?display={version}", "display": saved}
