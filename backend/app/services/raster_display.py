"""Describe and restyle the saved raster behind a workbench map layer."""

from dataclasses import dataclass, replace
from typing import Literal

import ee
from pydantic import Field, model_validator

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import AnalysisInput, Band, RasterArtifact, ShowRasterStep
from backend.app.models.event_search import ComparisonStyle
from backend.app.models.workbench import RasterOutputRef, TaskLayer, WorkbenchRun
from backend.app.services import analysis_engine as engine, event_search, public_catalog


class RasterDisplayRequest(AnalysisInput):
    target: str | None = Field(default=None, pattern=r"^layer-[1-9]\d?$", description="Exact ID from map_layers")
    mode: Literal["inspect", "true_color", "bands", "brighten", "darken"]
    bands: list[Band] = Field(default_factory=list, max_length=3, description="For bands mode, one band or three bands in RGB order")

    @model_validator(mode="after")
    def validate_bands(self):
        if self.mode == "bands" and (len(self.bands) not in {1, 3} or len(set(self.bands)) != len(self.bands)):
            raise ValueError("Select one band or three distinct bands in RGB order")
        if self.mode != "bands" and self.bands:
            raise ValueError("Supply explicit bands only in bands mode")
        return self


@dataclass(frozen=True)
class LayerTarget:
    ref: RasterOutputRef
    layer: TaskLayer
    owner: WorkbenchRun
    artifact: RasterArtifact
    manual_display: dict | None = None

    @property
    def visualization(self) -> dict:
        return self.manual_display["visualization"] if self.manual_display else self.artifact.visualization or {}

    @property
    def displayed_bands(self) -> list[str]:
        return self.visualization.get("bands", self.artifact.bands)

    @property
    def scene(self) -> str | None:
        scene = self.layer.metadata.get("event_match", {}).get("scene")
        return scene if isinstance(scene, str) and scene.startswith(f"{self.artifact.dataset}/") else None

    def context(self, selected: RasterOutputRef | None) -> dict:
        return {"title": self.layer.title, "dataset": self.artifact.dataset, "scene": self.scene,
                "dates": [part.label for part in self.artifact.parts], "visible": self.layer.visible,
                "selected": self.ref == selected, "displayed_bands": self.displayed_bands,
                "available_bands": self.artifact.bands,
                "has_palette": bool(self.visualization.get("palette"))}


def layer_targets(store, parents: list[WorkbenchRun], selected: RasterOutputRef | None,
                  linked: list[RasterOutputRef]) -> dict[str, LayerTarget]:
    from backend.app.services.layer_styles import saved_display

    owners = {parent.id: parent for parent in parents}
    scoped = {ref.url for ref in [*linked, selected] if ref}
    parent_ids = set(owners)
    for ref in [*linked, selected]:
        if ref and ref.run_id not in owners and (owner := store.get(ref.run_id)):
            owners[owner.id] = owner
    targets = []
    superseded = {layer.replaces for owner in parents for layer in owner.layers if layer.replaces}
    for owner in owners.values():
        for layer in owner.layers:
            ref = RasterOutputRef.from_url(layer.url) if layer.kind == "raster" else None
            if not ref or ref.run_id != owner.id:
                continue
            if layer.url not in scoped and (owner.id not in parent_ids or layer.url in superseded):
                continue
            if (artifact := store.get_raster(ref.run_id, ref.artifact_id)) and artifact.visualization:
                targets.append(LayerTarget(ref, layer, owner, artifact, saved_display(store, ref.url)))
    targets.sort(key=lambda item: (item.ref != selected, item.ref.url not in scoped))
    return {f"layer-{index}": target for index, target in enumerate(targets[:10], start=1)}


def _stored_scene_style(target: LayerTarget) -> ComparisonStyle:
    style = target.layer.metadata.get("scene_style")
    if not style:
        style = next((item for step in target.owner.steps for item in step.parameters.get("comparison", [])
                      if item["dataset"] == target.artifact.dataset), None)
    if not style:
        raise WorkflowError("display_bands_required", "找不到原单景的掩膜记录。可以使用当前图层已经保存的波段。")
    return ComparisonStyle.model_validate(style)


def _scene_with_bands(target: LayerTarget, raster: engine.Raster, bands: list[str], profile):
    style = _stored_scene_style(target)
    if not set(bands) <= profile.bands.keys():
        raise WorkflowError("display_bands_required", "所选波段无法在原单景的目录中核实。")
    image = ee.Image(target.scene)
    prepared = event_search._scaled(event_search._masked(image, style.masks), profile, bands)
    return replace(raster, bands=tuple(bands), parts=((raster.parts[0][0], prepared),),
                   projection=image.select(bands[0]).projection()), style


def execute(ctx, request: RasterDisplayRequest, targets: dict[str, LayerTarget]) -> str:
    target = targets.get(request.target) if request.target else next(
        (item for item in targets.values() if item.ref == ctx.run.selected_raster), None)
    if not request.target and not target and len(targets) == 1:
        target = next(iter(targets.values()))
    if not target:
        raise WorkflowError("map_layer_required", "请先在图层列表选中要查看或调整的影像，再继续。")
    display = target.visualization
    description = "、".join(target.displayed_bands)
    summary = (f"「{target.layer.title}」当前用 {description} 加调色板作单波段显示。"
               if len(target.displayed_bands) == 1 and display.get("palette")
               else f"「{target.layer.title}」当前显示波段为 {description}。")
    step, timer = ctx.start_step("读取图层实际显示参数" if request.mode == "inspect" else "在同一影像上调整显示")
    step.parameters.update(dataset=target.artifact.dataset, scene=target.scene, prior_bands=target.displayed_bands,
                           source_layer=target.ref.url, bounds=target.layer.bounds, visualization=display)
    try:
        if request.mode != "inspect":
            summary += _adjust(ctx, request, target, step)
    except Exception as exc:
        ctx.finish_step(step, timer, exc)
        raise
    ctx.finish_step(step, timer)
    return summary


def _adjust(ctx, request: RasterDisplayRequest, target: LayerTarget, step) -> str:
    engine._retry_transient(engine.initialize_gee)
    raster = engine._restore(target.artifact)
    bands = request.bands
    profile = None
    style = None
    if request.mode == "true_color":
        profile = public_catalog.collection_profile(raster.dataset)
        bands = profile.natural_color_bands()
    elif request.mode in {"brighten", "darken"}:
        bands = target.displayed_bands
    if bands and not set(bands) <= set(raster.bands):
        if not target.scene:
            raise WorkflowError("display_bands_required", f"该产物只保存了 {', '.join(raster.bands)}。请选择其中的波段。")
        raster, style = _scene_with_bands(target, raster, bands, profile or public_catalog.collection_profile(raster.dataset))
    if request.mode in {"brighten", "darken"}:
        visual = target.visualization
        if raster.classes or target.manual_display and target.manual_display.get("values") or not {"min", "max"} <= visual.keys():
            raise WorkflowError("display_bands_required", "该图层使用分类或固定样式。请选择连续影像来调整亮度。")
        lows, highs = (value if isinstance(value, (list, tuple)) else [value] for value in (visual["min"], visual["max"]))
        factor = .8 if request.mode == "brighten" else 1.25
        raster = replace(raster, visualization={**visual, "max": [low + (high - low) * factor for low, high in zip(lows, highs)]})
        bands = []
    render = ShowRasterStep(id="display", op="show_raster", raster="source", bands=bands)
    rendered, bounds, legend = engine._retry_transient(lambda: engine._map_raster(
        render, raster, raster.regions, ctx.store, common_stretch=request.mode == "true_color"))
    artifact = engine._record(render.id, rendered)
    ctx.store.save_raster(ctx.run.id, artifact)
    engine._retry_transient(lambda: engine.tile_fetcher(ctx.store, ctx.run.id, artifact.id))
    metadata = {**target.layer.metadata, **engine.map_metadata(rendered, bounds)}
    if style:
        metadata["scene_style"] = style.model_dump(mode="json")
    ref = RasterOutputRef(run_id=ctx.run.id, artifact_id=artifact.id)
    ctx.run.rasters.append(artifact.summary())
    ctx.run.layers.append(TaskLayer(kind="raster", title=target.layer.title, url=ref.url, replaces=target.ref.url,
                                    visible=target.layer.visible, bounds=bounds, legend=legend, metadata=metadata))
    step.parameters.update(bands=metadata["bands"], visualization=metadata["visualization"])
    style_name = "真彩色" if request.mode == "true_color" else "新的显示样式"
    return f"已在原影像上应用{style_name}，使用 {'、'.join(metadata['bands'])}。"
