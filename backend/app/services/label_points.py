"""Normalize saved and imported label point sets for classification."""

from collections import defaultdict
from random import Random

import ee

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import ImportPointsStep
from backend.app.models.workbench import PointsArtifact

MAX_IMPORTED_POINTS = 5000


def import_labels(run_id: str, args: ImportPointsStep, geometry=None) -> PointsArtifact:
    collection = ee.FeatureCollection(args.asset_id)
    if geometry is not None:
        collection = collection.filterBounds(geometry)
    fields = [args.label_field]
    if args.split_field:
        fields.append(args.split_field)
    rows = collection.select(fields).limit(MAX_IMPORTED_POINTS + 1).getInfo()["features"]
    return normalize_labels(run_id, args, rows)


def normalize_labels(run_id: str, args: ImportPointsStep, rows: list[dict]) -> PointsArtifact:
    if not rows:
        raise WorkflowError("no_label_points", "指定资产或区域中没有标签点。")
    if len(rows) > MAX_IMPORTED_POINTS:
        raise WorkflowError("points_too_large", "请缩小导入区域。交互式点集最多可导入 5,000 点。")
    groups = defaultdict(list)
    used = set()
    for row in rows:
        geometry = row.get("geometry")
        if not geometry or geometry["type"] != "Point":
            raise WorkflowError("point_geometry_required", "标签资产必须由点要素组成。")
        props = row["properties"]
        label = props.get(args.label_field)
        if not isinstance(label, (int, float)) or isinstance(label, bool) or int(label) != label:
            raise WorkflowError("invalid_label_field", f"{args.label_field} 必须为每个点提供整数地类标签。")
        xy = tuple(geometry["coordinates"])
        if xy in used:
            raise WorkflowError("duplicate_label_points", "标签资产包含重复坐标，请清理重复点后导入。")
        used.add(xy)
        split = props.get(args.split_field) if args.split_field else None
        if args.split_field and split not in {"training", "validation"}:
            raise WorkflowError("invalid_split_field", f"{args.split_field} 必须为每个点提供 training 或 validation。")
        groups[int(label)].append({"type": "Feature", "geometry": geometry, "properties": {"code": int(label), "split": split}})
    rng = Random(args.seed)
    features = []
    for label in sorted(groups):
        points = sorted(groups[label], key=lambda point: point["geometry"]["coordinates"])
        if not args.split_field:
            rng.shuffle(points)
            count = min(len(points) - 1, max(1, round(len(points) * args.train_fraction))) if len(points) > 1 else 1
            for index, point in enumerate(points):
                point["properties"]["split"] = "training" if index < count else "validation"
        features.extend(points)
    return PointsArtifact(id=run_id, data={"type": "FeatureCollection", "features": features},
                          label_source=args.asset_id, label_year=args.label_year, label_field=args.label_field)
