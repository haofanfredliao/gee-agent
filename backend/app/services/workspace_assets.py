"""Asset library, read-only Earth Engine browsing, and map inspection."""

from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import re
from math import isfinite

import ee
from google.auth.exceptions import RefreshError

from backend.app.core.errors import WorkflowError
from backend.app.core.config import _project_root
from backend.app.models.workbench import AnalysisSource
from backend.app.models.workspace_assets import AssetEdit, AssetRecord, DrawingFeature, GeometryInput, NewAsset
from backend.app.services.earth_engine import current_project, initialize_gee, scope_key
from backend.app.services.read_cache import ReadCache

CATALOG = {
    "USGS/SRTMGL1_003": ("SRTM 数字高程", "raster", "USGS_SRTMGL1_003"),
    "MODIS/061/MOD13Q1": ("MODIS 植被指数 NDVI / EVI", "collection", "MODIS_061_MOD13Q1"),
    "COPERNICUS/S2_SR_HARMONIZED": ("Sentinel-2 地表反射率", "collection", "COPERNICUS_S2_SR_HARMONIZED"),
    "LANDSAT/LC08/C02/T1_L2": ("Landsat 8 地表反射率", "collection", "LANDSAT_LC08_C02_T1_L2"),
    "LANDSAT/LC09/C02/T1_L2": ("Landsat 9 地表反射率", "collection", "LANDSAT_LC09_C02_T1_L2"),
    "ESA/WorldCover/v200": ("ESA WorldCover 2021 全球地表覆盖", "collection", "ESA_WorldCover_v200"),
    "MODIS/061/MOD11A2": ("MODIS Terra 地表温度（8 天）", "collection", "MODIS_061_MOD11A2"),
    "MODIS/061/MOD11A1": ("MODIS Terra 地表温度（日尺度）", "collection", "MODIS_061_MOD11A1"),
}
CATALOG_SUMMARIES = {
    "USGS/SRTMGL1_003": "30 m 数字高程，用于 DEM、地形与坡度分析。",
    "MODIS/061/MOD13Q1": "250 m、16 天合成的 NDVI 和 EVI 植被指数。",
    "COPERNICUS/S2_SR_HARMONIZED": "Sentinel-2 MSI 地表反射率时间序列。",
    "LANDSAT/LC08/C02/T1_L2": "Landsat 8 地表反射率和地表温度产品。",
    "LANDSAT/LC09/C02/T1_L2": "Landsat 9 地表反射率和地表温度产品。",
    "ESA/WorldCover/v200": "10 m 全球土地覆盖分类，基准年为 2021。",
    "MODIS/061/MOD11A2": "1 km、8 天平均地表温度，提供白天和夜间波段（LST）。",
    "MODIS/061/MOD11A1": "1 km 日尺度的白天、夜间地表温度（LST）。",
}
TYPES = {"IMAGE": "raster", "IMAGE_COLLECTION": "collection", "TABLE": "vector", "FEATURE_COLLECTION": "vector"}
_project_pages = ReadCache(ttl=60, max_entries=128)
_previews = ReadCache(ttl=120, max_entries=64)
_asset_maps = ReadCache(ttl=1200, max_entries=32)


def gee_read(operation):
    try:
        initialize_gee()
        return operation()
    except RefreshError as exc:
        raise WorkflowError("gee_auth_required", "Earth Engine 登录已失效，请重新授权。", 401) from exc
    except ee.EEException as exc:
        upstream = getattr(exc.__cause__ or exc.__context__, "resp", None)
        status = getattr(upstream, "status", None)
        if status == 401:
            raise WorkflowError("gee_auth_required", "Earth Engine 授权已失效，请重新连接。", 401) from exc
        if status in {403, 404}:
            raise WorkflowError("gee_asset_unavailable", "无法读取该 GEE 资产。请核对 ID 和访问权限。", status) from exc
        if status == 429:
            raise WorkflowError("gee_quota", "Earth Engine 请求达到限制，请稍后重试。", 429) from exc
        if "memory limit" in str(exc).lower():
            raise WorkflowError("gee_memory_limit", "Earth Engine 计算超出内存限制，请先缩小范围或筛选后再试。", 502) from exc
        raw_msg = " ".join(str(exc).splitlines()).strip()
        if raw_msg:
            concise = raw_msg if len(raw_msg) <= 180 else raw_msg[:177] + "..."
            raise WorkflowError("gee_read_failed", f"Earth Engine 处理失败：{concise}", 502) from exc
        raise WorkflowError("gee_read_failed", "Earth Engine 未能读取该数据，请检查连接或资产。", 502) from exc


def _workspace_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS workspace_assets (
        id TEXT PRIMARY KEY, payload TEXT NOT NULL
    )""")


def asset_get(store, asset_id: str) -> AssetRecord:
    with closing(store.connect()) as db, db:
        _workspace_table(db)
        row = db.execute("SELECT payload FROM workspace_assets WHERE id = ?", (asset_id,)).fetchone()
    if not row:
        raise WorkflowError("asset_not_found", "找不到工作台资产。", 404)
    return AssetRecord.model_validate_json(row[0])


def asset_list(store) -> list[AssetRecord]:
    with closing(store.connect()) as db, db:
        _workspace_table(db)
        rows = db.execute("""SELECT payload FROM workspace_assets WHERE json_extract(payload, '$.saved') = 1
            ORDER BY json_extract(payload, '$.created_at') DESC""").fetchall()
    return [AssetRecord.model_validate_json(row[0]) for row in rows]


def _put(db, asset: AssetRecord) -> None:
    db.execute("INSERT INTO workspace_assets VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
               (asset.id, asset.model_dump_json()))


def asset_edit(store, asset_id: str, edit: AssetEdit) -> AssetRecord:
    with closing(store.connect()) as db, db:
        _workspace_table(db)
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT payload FROM workspace_assets WHERE id = ?", (asset_id,)).fetchone()
        if not row:
            raise WorkflowError("asset_not_found", "找不到工作台资产。", 404)
        asset = AssetRecord.model_validate_json(row[0]).model_copy(update=edit.model_dump(exclude_none=True))
        _put(db, asset)
    return asset


def _catalog_row(dataset, title, kind, description="", keywords=""):
    return {"gee_id": dataset, "title": title, "kind": kind, "description": description, "keywords": keywords,
            "url": f"https://developers.google.com/earth-engine/datasets/catalog/{dataset.replace('/', '_')}"}


@lru_cache(maxsize=1)
def _catalog_index():
    items = {key: _catalog_row(key, title, kind, CATALOG_SUMMARIES.get(key, ""))
             for key, (title, kind, _) in CATALOG.items()}
    path = _project_root() / "gee_rag_data" / "gee_datasets_catalog.txt"
    if path.is_file():
        for card in path.read_text(encoding="utf-8").split("\n===\n"):
            fields = dict(re.findall(r"^(Asset ID|Name|Type|Keywords|Status): (.+)$", card, re.M))
            key = fields.get("Asset ID")
            kind = {"ee.Image": "raster", "ee.ImageCollection": "collection", "ee.FeatureCollection": "vector"}.get(fields.get("Type"))
            title = fields.get("Name", "")
            if key and kind and fields.get("Status") == "ready" and "[deprecated]" not in title.casefold():
                items.setdefault(key, _catalog_row(key, title, kind, keywords=fields.get("Keywords", "")))
    return items


def catalog(query="") -> list[dict]:
    items = _catalog_index()
    query = query.strip()
    if not query:
        return list(items.values())
    exact = next((item for dataset, item in items.items() if dataset.casefold() == query.casefold()), None)
    if exact:
        return [exact]
    words = re.findall(r"[\w]+", query.casefold().replace("_", " "))
    ranked = []
    for item in items.values():
        name = f'{item["gee_id"]} {item["title"]}'.casefold()
        details = f'{name} {item["description"]} {item["keywords"]}'.casefold()
        if words and all(word in details for word in words):
            ranked.append((sum(word in name for word in words), item))
    if ranked:
        return [item for _, item in sorted(ranked, key=lambda row: -row[0])]
    if re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)+", query):
        from backend.app.services.public_catalog import dataset_document
        try:
            doc = dataset_document(query)
        except WorkflowError as exc:
            if exc.code == "catalog_not_found":
                return []
            raise
        kind = {"image_collection": "collection", "image": "raster"}.get(doc["gee:type"], "vector")
        return [_catalog_row(query, doc["title"], kind, " ".join(doc.get("description", "").split())[:200])]
    return []


def project_assets(parent: str | None, token: str | None, refresh: bool = False) -> dict:
    project = current_project()
    if not project:
        raise WorkflowError("gee_project_missing", "请配置工作台的 Earth Engine 项目。", 503)
    root = f"projects/{project}/assets"
    folder = parent or root
    if folder != root and not folder.startswith(root + "/"):
        raise WorkflowError("outside_project", "请从当前项目的资产目录中选择。")
    request = {"parent": folder, "pageSize": 100}
    if token:
        request["pageToken"] = token
    result = _project_pages.read((scope_key(), folder, token), lambda: gee_read(lambda: ee.data.listAssets(request)),
                                 refresh=refresh)
    return {"parent": folder, "root": root, "next": result.get("nextPageToken"),
            "items": [{"gee_id": item.get("id") or item["name"], "title": item.get("id", item["name"]).split("/")[-1],
                       "kind": TYPES.get(item["type"], "folder"), "remote_type": item["type"]}
                      for item in result.get("assets", []) if item.get("type") in {*TYPES, "FOLDER"}]}


def task_table(store, run_id, table_id):
    run = store.get(run_id) if run_id else None
    table = next((item for item in run.tables if item.id == table_id), None) if run else None
    if not table:
        raise WorkflowError("table_not_found", "找不到这个统计表。", 404)
    return table


def asset_add(store, args: NewAsset) -> AssetRecord:
    fields = args.model_dump(exclude={"title", "save", "drawing"} if args.drawing is None else {"title", "save"})
    if args.geometry:
        fields["geometry"] = args.geometry.model_dump(exclude={"vertices", "geodesic"} if args.geometry.type in {"point", "rectangle"} else set())
    key = sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:24]
    try:
        previous = asset_get(store, key)
    except WorkflowError as exc:
        if exc.code != "asset_not_found":
            raise
    else:
        if scope_key() and previous.gee_id:
            gee_read(lambda: ee.data.getAsset(previous.gee_id))
        return asset_edit(store, key, AssetEdit(title=args.title, saved=True if args.save else None))
    title, origin, metadata = args.title, "agent", {}
    if args.ref == "gee" and args.gee_id:
        remote = gee_read(lambda: ee.data.getAsset(args.gee_id))
        kind = TYPES.get(remote.get("type"))
        if not kind:
            raise WorkflowError("asset_type_unsupported", "该类型可在 GEE 中管理。工作台目前可引用影像、影像集和矢量表。")
        public = CATALOG.get(args.gee_id)
        canonical = remote.get("id") or args.gee_id
        project = current_project()
        origin = "catalog" if public or remote.get("name", "").startswith("projects/earthengine-public/") else (
            "project" if project and canonical.startswith(f"projects/{project}/assets/") else "shared")
        title = title or (public[0] if public else args.gee_id.split("/")[-1])
        metadata = {field: remote[field] for field in ("startTime", "endTime", "updateTime") if field in remote}
        if public:
            metadata["catalog_url"] = f"https://developers.google.com/earth-engine/datasets/catalog/{public[2]}"
    elif args.ref == "geometry" and args.geometry:
        kind, origin = {"point": "points", "line": "vector", "polygon": "region", "rectangle": "region"}[args.geometry.type], "drawn"
        title = title or {"point": "地图点位", "line": "多段线", "polygon": "多边形", "rectangle": "矩形研究区"}[args.geometry.type]
    elif args.drawing:
        counts = {shape: sum(item.geometry.type == shape for item in args.drawing.features)
                  for shape in ("point", "line", "polygon", "rectangle")}
        kind = ("points" if counts["point"] == len(args.drawing.features) else
                "region" if counts["polygon"] + counts["rectangle"] == len(args.drawing.features) else "vector")
        title, origin = title or "地图草图", "drawn"
        metadata = {"shape_counts": counts}
    elif args.ref in {"run_table", "chart"}:
        table = task_table(store, args.run_id, args.output_id)
        kind = "chart" if args.ref == "chart" else "table"
        if kind == "chart":
            spec = args.chart
            if not spec or any(col and col not in table.headers for col in (spec.x, spec.y, spec.group)):
                raise WorkflowError("invalid_chart", "请选择统计表中存在的列。")
        title = title or table.title + (" · 图表" if kind == "chart" else "")
        metadata = {"columns": table.headers, "row_count": len(table.rows), "sources": table.sources}
    elif args.ref == "run_raster" and args.run_id and args.output_id:
        raster = store.get_raster(args.run_id, args.output_id)
        if not raster:
            raise WorkflowError("raster_not_found", "找不到这个输出影像。", 404)
        if raster.asset_type == "FeatureCollection":
            kind, title = "vector", title or raster.title
            metadata = {
                "asset_type": "FeatureCollection",
                "layer_kind": "vector",
                "dataset": raster.dataset,
            }
            if raster.vector_geom_type:
                metadata["vector_geom_type"] = raster.vector_geom_type
            if raster.vector_style:
                metadata["vector_style"] = raster.vector_style
        else:
            kind, title = "raster", title or raster.title
            metadata = {
                "bands": raster.bands,
                "periods": [part.label for part in raster.parts],
                "dataset": raster.dataset,
                "asset_type": "Image",
                "layer_kind": "raster_multiband" if len(raster.bands) >= 3 else "raster_singleband",
            }
    elif args.ref == "run_points" and args.run_id:
        points = store.get_points(args.run_id)
        if not points:
            raise WorkflowError("points_not_found", "找不到这个点集。", 404)
        kind, title = "points", title or "标签样本点"
        metadata = {"point_count": len(points.data.get("features", [])), "label_source": points.label_source}
    elif args.ref == "legacy_evi" and args.output_id:
        from backend.app.services.lab2 import Lab2Store, get_product
        product = get_product(Lab2Store(store.path), args.output_id)
        kind, title = "raster", title or f"{product.spec.year} 年度 EVI"
        metadata = {"bands": ["EVI"], "periods": [str(product.spec.year)], "recipe": product.recipe}
    else:
        raise WorkflowError("invalid_asset", "缺少资产引用所需的信息。")
    asset = AssetRecord(id=key, title=title, kind=kind, origin=origin, saved=args.save,
                        created_at=datetime.now(timezone.utc).isoformat(), metadata=metadata, **fields)
    with closing(store.connect()) as db, db:
        _workspace_table(db)
        db.execute("INSERT OR IGNORE INTO workspace_assets VALUES (?, ?)", (asset.id, asset.model_dump_json()))
        saved = AssetRecord.model_validate_json(db.execute("SELECT payload FROM workspace_assets WHERE id = ?", (key,)).fetchone()[0])
        if (args.save and not saved.saved) or (args.title and args.title != saved.title):
            saved = saved.model_copy(update={"saved": saved.saved or args.save, "title": args.title or saved.title})
            _put(db, saved)
    return saved


def _shape(geometry: GeometryInput):
    if geometry.type == "point":
        return ee.Geometry.Point(list(geometry.coordinates))
    if geometry.type == "rectangle":
        return ee.Geometry.Rectangle(list(geometry.bounds), geodesic=False)
    vertices = list(map(list, geometry.vertices))
    geodesic = geometry.geodesic is not False
    if geometry.type == "line":
        return ee.Geometry.LineString(vertices, "EPSG:4326", geodesic)
    return ee.Geometry.Polygon([vertices], "EPSG:4326", geodesic)


def drawing_features(asset: AssetRecord, *shapes: str) -> list[DrawingFeature]:
    if not asset.drawing:
        return []
    return [feature for feature in asset.drawing.features if not shapes or feature.geometry.type in shapes]


def analysis_source(asset: AssetRecord, feature: DrawingFeature | None = None) -> AnalysisSource:
    return AnalysisSource(asset_id=asset.id, title=feature.name if feature else asset.title,
                          feature_id=feature.id if feature else None, dataset=asset.gee_id or asset.metadata.get("dataset"),
                          revision=asset.drawing.revision if asset.drawing else None)


def _geojson(geometry: GeometryInput) -> dict:
    if geometry.type == "point":
        return {"type": "Point", "coordinates": geometry.coordinates}
    if geometry.type == "rectangle":
        w, s, e, n = geometry.bounds
        return {"type": "Polygon", "coordinates": [[(w, s), (e, s), (e, n), (w, n), (w, s)]]}
    vertices = geometry.vertices
    if geometry.type == "line":
        return {"type": "LineString", "coordinates": vertices}
    ring = vertices if vertices[-1] == vertices[0] else [*vertices, vertices[0]]
    return {"type": "Polygon", "coordinates": [ring]}


def asset_geometry(asset: AssetRecord, feature_id: str | None = None):
    if asset.drawing:
        areas = ([item for item in drawing_features(asset) if item.id == feature_id] if feature_id
                 else drawing_features(asset, "polygon", "rectangle"))
        if len(areas) == 1:
            return _shape(areas[0].geometry)
        raise WorkflowError("region_required", "请从绘图图层中指定单个面状研究区。")
    if asset.geometry and asset.geometry.type != "line":
        return _shape(asset.geometry)
    if asset.ref == "gee" and asset.kind == "vector":
        return ee.FeatureCollection(asset.gee_id).geometry(1)
    raise WorkflowError("asset_region_required", "请选择已保存的矩形或矢量资产作分析范围。")


def asset_images(store, asset: AssetRecord):
    if asset.ref == "gee" and asset.kind == "raster":
        return [("原始影像", ee.Image(asset.gee_id))]
    if asset.ref == "gee" and asset.kind == "collection":
        collection = ee.ImageCollection(asset.gee_id)
        return [("首景预览", ee.Image(collection.sort("system:time_start").first()))]
    if asset.ref == "run_raster":
        raster = store.get_raster(asset.run_id, asset.output_id)
        return [(part.label, ee.Image(ee.deserializer.decode(part.image))) for part in raster.parts]
    if asset.ref == "legacy_evi":
        from backend.app.services.annual_evi import _annual_image
        from backend.app.services.lab2 import Lab2Store, get_product
        product = get_product(Lab2Store(store.path), asset.output_id)
        return [(str(product.spec.year), _annual_image(product))]
    raise WorkflowError("asset_raster_required", "请选择一个影像资产。")


def _bounds(geometry):
    ring = geometry.bounds(1, "EPSG:4326").coordinates().getInfo()[0]
    points = [(float(point[0]), float(point[1])) for point in ring]
    if any(not isfinite(value) for point in points for value in point):
        return None
    xs, ys = zip(*points)
    return [min(xs), min(ys), max(xs), max(ys)]


def _image_metadata(image):
    band = image.select([0])
    projection = band.projection()
    return ee.Dictionary({"bands": image.bandNames(), "scale": projection.nominalScale(), "crs": projection.crs(),
                          "time": image.get("system:time_start")}).getInfo()


def describe_asset(store, asset_id: str, map_only: bool = False) -> dict:
    asset = asset_get(store, asset_id)
    details = asset.model_dump(mode="json")
    if map_only and asset.kind in {"raster", "collection", "vector"}:
        details.update({key: asset.metadata[key] for key in ("bounds", "bands", "periods") if key in asset.metadata})
        details["layer_url"] = f"/api/workbench/assets/{asset.id}/layer"
        return details
    if asset.drawing or asset.geometry and asset.geometry.type in {"line", "polygon"}:
        items = ([(item.id, item.name, item.geometry) for item in asset.drawing.features] if asset.drawing
                 else [(asset.id, asset.title, asset.geometry)])
        features = [{"type": "Feature", "id": key, "properties": {"name": name}, "geometry": _geojson(shape)}
                    for key, name, shape in items]
        coordinates = [point for item in features for point in
                       ([item["geometry"]["coordinates"]] if item["geometry"]["type"] == "Point" else
                        item["geometry"]["coordinates"][0] if item["geometry"]["type"] == "Polygon" else
                        item["geometry"]["coordinates"])]
        xs, ys = zip(*coordinates)
        details.update(geojson={"type": "FeatureCollection", "features": features},
                       bounds=[min(xs), min(ys), max(xs), max(ys)], feature_count=len(features))
    elif asset.kind in {"table", "chart"}:
        details["table"] = task_table(store, asset.run_id, asset.output_id).model_dump()
    elif asset.geometry:
        details["bounds"] = asset.geometry.bounds
    elif asset.ref == "run_points":
        details["geojson"] = store.get_points(asset.run_id).data
    elif asset.kind in {"raster", "collection"}:
        def read():
            parts = asset_images(store, asset)
            image = parts[0][1]
            if asset.ref == "legacy_evi":
                from backend.app.services.annual_evi import DISTRICT_ASSET
                extent = ee.FeatureCollection(DISTRICT_ASSET).geometry(1)
            else:
                extent = image.geometry()
            return {**_image_metadata(image), "bounds": _bounds(extent),
                    "preview_period": parts[0][0], "periods": [period for period, _ in parts]}
        details.update(_previews.read((store.path, current_project(), asset_id), lambda: gee_read(read)))
        details["layer_url"] = f"/api/workbench/assets/{asset.id}/layer"
    elif asset.kind == "vector":
        def read_vector():
            if asset.ref == "run_raster" and asset.run_id and asset.output_id:
                raster = store.get_raster(asset.run_id, asset.output_id)
                if not raster or not raster.vector_collection:
                    return {"bounds": None, "fields": [], "feature_count": 0}
                collection = ee.FeatureCollection(ee.deserializer.decode(raster.vector_collection))
            else:
                collection = ee.FeatureCollection(asset.gee_id)
            first = collection.limit(1).getInfo()["features"]
            if not first:
                return {"bounds": None, "fields": [], "feature_count": 0, "vector_geom_type": "mixed"}
            feature_count = collection.size().getInfo()
            geom_type = "mixed"
            try:
                hist = collection.limit(50).map(lambda f: ee.Feature(None, {"_gt": f.geometry().type()})).aggregate_histogram("_gt").getInfo()
                if isinstance(hist, dict) and hist:
                    canonical = set()
                    for g in hist.keys():
                        if g in ("Point", "MultiPoint"):
                            canonical.add("point")
                        elif g in ("LineString", "MultiLineString", "LinearRing"):
                            canonical.add("line")
                        elif g in ("Polygon", "MultiPolygon"):
                            canonical.add("polygon")
                        elif g == "GeometryCollection":
                            canonical.add("mixed")
                    geom_type = next(iter(canonical)) if len(canonical) == 1 else "mixed"
            except Exception:
                first_gt = (first[0].get("geometry") or {}).get("type", "")
                if first_gt in ("Point", "MultiPoint"):
                    geom_type = "point"
                elif first_gt in ("LineString", "MultiLineString"):
                    geom_type = "line"
                elif first_gt in ("Polygon", "MultiPolygon"):
                    geom_type = "polygon"
            bounds = None
            if isinstance(feature_count, int) and feature_count <= 20_000:
                try:
                    bounds = _bounds(collection.geometry(1))
                except ee.EEException:
                    bounds = None
            return {"bounds": bounds, "fields": list(first[0]["properties"]),
                    "feature_count": feature_count, "vector_geom_type": geom_type}
        details.update(_previews.read((store.path, current_project(), asset_id), lambda: gee_read(read_vector)))
        details["layer_url"] = f"/api/workbench/assets/{asset.id}/layer"
    preview_metadata = {key: details[key] for key in ("bands", "fields", "scale", "crs", "periods", "bounds", "vector_geom_type") if key in details}
    if preview_metadata and any(asset.metadata.get(key) != value for key, value in preview_metadata.items()):
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM workspace_assets WHERE id = ?", (asset_id,)).fetchone()
            current = AssetRecord.model_validate_json(row[0])
            current.metadata.update(preview_metadata)
            _put(db, current)
            details["metadata"] = current.metadata
    return details


def _tile_fetcher(store, asset_id: str):
    asset = asset_get(store, asset_id)
    def read():
        if asset.kind == "vector":
            if asset.ref == "run_raster" and asset.run_id and asset.output_id:
                raster = store.get_raster(asset.run_id, asset.output_id)
                if raster and raster.vector_collection:
                    fc = ee.FeatureCollection(ee.deserializer.decode(raster.vector_collection))
                    vs = raster.vector_style or {}
                    color = str(vs.get("color", "#169cad")).lstrip("#")
                    fill_hex = str(vs.get("fillColor", "#169cad")).lstrip("#")
                    fill_op = float(vs.get("fillOpacity", 0.16))
                    alpha = f"{max(0, min(255, round(fill_op * 255))):02x}"
                    image = fc.style(
                        color=color,
                        fillColor=f"{fill_hex}{alpha}" if fill_op > 0 else "00000000",
                        width=float(vs.get("width", 2)),
                        pointSize=float(vs.get("pointSize", 4)),
                    )
                    return image.getMapId()["tile_fetcher"]
                if raster and raster.parts:
                    return ee.Image(ee.deserializer.decode(raster.parts[0].image)).getMapId()["tile_fetcher"]
            image = ee.FeatureCollection(asset.gee_id).style(color="169cad", fillColor="169cad28", width=2)
            return image.getMapId()["tile_fetcher"]
        image = asset_images(store, asset)[0][1]
        if asset.ref == "run_raster":
            raster = store.get_raster(asset.run_id, asset.output_id)
            if raster.visualization:
                return image.getMapId(raster.visualization)["tile_fetcher"]
        if asset.ref == "legacy_evi":
            return image.getMapId({"min": 0, "max": .75, "palette": ["faf0c4", "3aaf83", "00392e"]})["tile_fetcher"]
        band = image.select([0]).rename("preview")
        sample = band.reduceRegion(ee.Reducer.percentile([5, 95]), band.geometry(), scale=1000,
                                   bestEffort=True, maxPixels=1_000_000).getInfo()
        low, high = sample.get("preview_p5"), sample.get("preview_p95")
        if low is None or high is None:
            low, high = 0, 1
        return band.getMapId({"min": low, "max": high if high > low else low + 1,
                              "palette": ["171a20", "f5f7fa"]})["tile_fetcher"]
    return gee_read(read)


def tiles(store, asset_id: str):
    return _asset_maps.read((store.path, current_project(), asset_id), lambda: _tile_fetcher(store, asset_id))


def inspect_asset(store, asset_id: str, lon: float, lat: float) -> dict:
    asset = asset_get(store, asset_id)
    def read():
        point = ee.Geometry.Point([lon, lat])
        if asset.drawing:
            features = [ee.Feature(_shape(item.geometry), {"name": item.name, "type": item.geometry.type})
                        for item in asset.drawing.features]
            hits = ee.FeatureCollection(features).filterBounds(point).getInfo()["features"]
            return {"values": {f"要素 {i}": item["properties"] for i, item in enumerate(hits, start=1)}, "scale": None}
        if asset.kind == "vector":
            if asset.ref == "run_raster" and asset.run_id and asset.output_id:
                raster = store.get_raster(asset.run_id, asset.output_id)
                if not raster or not raster.vector_collection:
                    return {"values": {}, "scale": None}
                fc = ee.FeatureCollection(ee.deserializer.decode(raster.vector_collection))
            else:
                fc = ee.FeatureCollection(asset.gee_id)
            hits = fc.filterBounds(point).limit(1).getInfo()["features"]
            return {"values": hits[0]["properties"] if hits else {}, "scale": None}
        image = asset_images(store, asset)[0][1]
        grid = image.select([0]).projection()
        scale = grid.nominalScale()
        values = image.reduceRegion(ee.Reducer.first(), point, scale, grid, maxPixels=4096)
        return ee.Dictionary({"values": values, "scale": scale}).getInfo()
    if asset.drawing or asset.kind in {"raster", "collection"} or asset.ref == "gee" and asset.kind == "vector":
        result = gee_read(read)
    elif asset.ref == "run_points":
        data = store.get_points(asset.run_id)
        points = [p for p in data.data.get("features", [])
                  if abs(lon - p["geometry"]["coordinates"][0]) < 1e-8 and abs(lat - p["geometry"]["coordinates"][1]) < 1e-8]
        result = {"values": points[0]["properties"] if points else {}, "scale": None}
    else:
        result = {"values": {}, "scale": None}
    return {**result, "lon": lon, "lat": lat, "asset_id": asset_id, "title": asset.title}
