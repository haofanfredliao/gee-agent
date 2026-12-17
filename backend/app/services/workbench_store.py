"""Local persistence for run summaries, outputs and progress snapshots."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from backend.app.core.config import _project_root
from backend.app.models.analysis_plan import RasterArtifact
from backend.app.models.workbench import ConversationPage, ConversationSummary, PointsArtifact, RunOutput, RunSummary, WorkbenchRun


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
        conn.execute("CREATE TABLE IF NOT EXISTS workbench_deleted_conversations (id TEXT PRIMARY KEY)")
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
            rows = conn.execute("""
                WITH RECURSIVE hidden(id) AS (
                    SELECT id FROM workbench_deleted_conversations
                    UNION
                    SELECT run.id FROM workbench_runs AS run
                    JOIN hidden ON json_extract(run.payload, '$.parent_run_id') = hidden.id
                )
                SELECT payload FROM workbench_runs WHERE id NOT IN (SELECT id FROM hidden)
                ORDER BY created_at DESC LIMIT 20
            """).fetchall()
        return [summarize(json.loads(row[0])) for row in rows]

    def conversations(self, before: str | None, limit: int) -> ConversationPage:
        with closing(self.connect()) as conn:
            rows = conn.execute("""
                WITH RECURSIVE links AS (
                    SELECT id, created_at, json_extract(payload, '$.parent_run_id') AS parent
                    FROM workbench_runs
                ), threads(root, id, created_at) AS (
                    SELECT id, id, created_at FROM links
                    WHERE parent IS NULL OR parent NOT IN (SELECT id FROM links)
                    UNION ALL
                    SELECT threads.root, links.id, links.created_at
                    FROM threads JOIN links ON links.parent = threads.id
                ), ranked AS (
                    SELECT *, row_number() OVER (PARTITION BY root ORDER BY created_at DESC, id DESC) AS position
                    FROM threads
                )
                SELECT ranked.root, latest.payload, json_extract(first.payload, '$.message')
                FROM ranked
                JOIN workbench_runs AS latest ON latest.id = ranked.id
                JOIN workbench_runs AS first ON first.id = ranked.root
                WHERE position = 1 AND
                    ranked.root NOT IN (SELECT id FROM workbench_deleted_conversations) AND
                    (? IS NULL OR (ranked.created_at, ranked.id) <
                    (SELECT created_at, id FROM workbench_runs WHERE id = ?))
                ORDER BY ranked.created_at DESC, ranked.id DESC LIMIT ?
            """, (before, before, limit + 1)).fetchall()
        items = [ConversationSummary(id=root, latest=summarize(json.loads(payload)), first_message=message)
                 for root, payload, message in rows[:limit]]
        return ConversationPage(items=items, before=items[-1].latest.id if len(rows) > limit else None)

    def delete_conversation(self, root: str) -> bool:
        with closing(self.connect()) as conn, conn:
            result = conn.execute("""
                INSERT INTO workbench_deleted_conversations (id)
                SELECT id FROM workbench_runs WHERE id = ? AND NOT EXISTS (
                    SELECT 1 FROM workbench_runs AS parent
                    WHERE parent.id = json_extract(workbench_runs.payload, '$.parent_run_id')
                ) ON CONFLICT DO UPDATE SET id = excluded.id
            """, (root,))
            return result.rowcount == 1

    def conversation_deleted(self, run_id: str) -> bool:
        with closing(self.connect()) as conn:
            return conn.execute("""
                WITH RECURSIVE chain(id) AS (
                    SELECT ?
                    UNION
                    SELECT json_extract(run.payload, '$.parent_run_id')
                    FROM workbench_runs AS run JOIN chain ON chain.id = run.id
                )
                SELECT 1 FROM workbench_deleted_conversations JOIN chain USING (id) LIMIT 1
            """, (run_id,)).fetchone() is not None

    def ancestors(self, run: WorkbenchRun, limit: int) -> list[WorkbenchRun]:
        parents = []
        seen = {run.id}
        with closing(self.connect()) as conn:
            parent_id = run.parent_run_id
            while parent_id and parent_id not in seen and len(parents) < limit:
                row = conn.execute("SELECT payload FROM workbench_runs WHERE id = ?", (parent_id,)).fetchone()
                if row is None:
                    break
                parent = WorkbenchRun.model_validate_json(row[0])
                parents.append(parent)
                seen.add(parent_id)
                parent_id = parent.parent_run_id
        return parents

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
