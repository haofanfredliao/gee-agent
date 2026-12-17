"""Local persistence for run summaries, outputs and progress snapshots."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from backend.app.core.config import _project_root
from backend.app.models.analysis_plan import RasterArtifact
from backend.app.models.workbench import PointsArtifact, RunOutput, RunSummary, WorkbenchRun


def summarize(payload: dict) -> RunSummary:
    summary = RunSummary.model_validate(payload)
    drawn = {item["url"].rsplit("/", 1)[-1] for item in payload.get("layers", []) if "/rasters/" in item["url"]}
    outputs = [RunOutput(ref=kind, title=item["title"], output_id=item["id"])
               for collection, kind in (("tables", "run_table"), ("rasters", "run_raster"))
               for item in payload.get(collection, []) if kind != "run_raster" or item["id"] not in drawn]
    for layer in payload.get("layers", []):
        if layer["kind"] == "points" and payload.get("sample_run_id"):
            outputs.append(RunOutput(ref="run_points", title=layer["title"], source_run_id=payload["sample_run_id"]))
        elif "/rasters/" in layer["url"]:
            outputs.append(RunOutput(ref="run_raster", title=layer["title"], output_id=layer["url"].rsplit("/", 1)[-1]))
        elif payload.get("product_id") and any(path in layer["url"] for path in ("/products/", "/evi/")):
            outputs.append(RunOutput(ref="legacy_evi", title=layer["title"], output_id=payload["product_id"]))
    summary.outputs = outputs
    return summary


class WorkbenchStore:
    def __init__(self, path: Path | None = None):
        self.path = path or _project_root() / "data" / "lab2.sqlite3"

    def connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.execute("""CREATE TABLE IF NOT EXISTS workbench_runs (
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS workbench_points (
            id TEXT PRIMARY KEY, payload TEXT NOT NULL
        )""")
        return conn

    def save(self, run: WorkbenchRun) -> None:
        with closing(self.connect()) as conn, conn:
            conn.execute("""INSERT INTO workbench_runs VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET payload = excluded.payload""",
                         (run.id, run.created_at, run.model_dump_json()))

    def get(self, run_id: str) -> WorkbenchRun | None:
        with closing(self.connect()) as conn:
            row = conn.execute("SELECT payload FROM workbench_runs WHERE id = ?", (run_id,)).fetchone()
        return WorkbenchRun.model_validate_json(row[0]) if row else None

    def recent(self) -> list[RunSummary]:
        with closing(self.connect()) as conn:
            rows = conn.execute("SELECT payload FROM workbench_runs ORDER BY created_at DESC LIMIT 20").fetchall()
        return [summarize(json.loads(row[0])) for row in rows]

    def latest_sample_run(self) -> WorkbenchRun | None:
        with closing(self.connect()) as conn:
            row = conn.execute("""SELECT run.payload FROM workbench_runs AS run
                JOIN workbench_points AS points ON points.id = run.id
                ORDER BY run.created_at DESC LIMIT 1""").fetchone()
        return WorkbenchRun.model_validate_json(row[0]) if row else None

    def save_points(self, artifact: PointsArtifact) -> None:
        with closing(self.connect()) as conn, conn:
            conn.execute("INSERT INTO workbench_points VALUES (?, ?)", (artifact.id, artifact.model_dump_json()))

    def get_points(self, artifact_id: str) -> PointsArtifact | None:
        with closing(self.connect()) as conn:
            row = conn.execute("SELECT payload FROM workbench_points WHERE id = ?", (artifact_id,)).fetchone()
        return PointsArtifact.model_validate_json(row[0]) if row else None

    def save_raster(self, run_id: str, artifact: RasterArtifact) -> None:
        with closing(self.connect()) as conn, conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS workbench_rasters (
                run_id TEXT NOT NULL, id TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (run_id, id)
            )""")
            conn.execute("INSERT INTO workbench_rasters VALUES (?, ?, ?)", (run_id, artifact.id, artifact.model_dump_json()))

    def get_raster(self, run_id: str, artifact_id: str) -> RasterArtifact | None:
        with closing(self.connect()) as conn:
            exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'workbench_rasters'").fetchone()
            if not exists:
                return None
            row = conn.execute("SELECT payload FROM workbench_rasters WHERE run_id = ? AND id = ?", (run_id, artifact_id)).fetchone()
        return RasterArtifact.model_validate_json(row[0]) if row else None
