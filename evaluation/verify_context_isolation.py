"""Compare a fresh analysis with the same request after an unrelated turn."""

from argparse import ArgumentParser
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

import ee
import httpx
from fastapi.testclient import TestClient

from backend.app.agents.tool_dispatch import ENDPOINT
from backend.app.api.routes_workbench import workbench_store
from backend.app.main import create_app
from backend.app.models.workbench import WorkbenchRun
from backend.app.services.earth_engine import initialize_gee
from backend.app.services.workbench_store import WorkbenchStore
from evaluation.run_workbench import same_number


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    rng = Random(args.seed)
    west, south = round(10.1 + rng.random() * .6, 5), round(47.4 + rng.random() * .5, 5)
    bounds = [west, south, round(west + .036, 5), round(south + .025, 5)]
    prompt = f"只按这个 WGS84 矩形 {bounds} 计算 SRTM 的最高、最低和平均海拔。30 米，给一张表。"
    selected = "AuditOnlyMapSelection"
    old_history = "此前另一个独立项目用到西班牙北部的矩形 [-3.8,42.4,-3.6,42.5]。"
    inspected = 0
    saw_previous_conversation = False
    underlying_post = httpx.post

    def check_post(url, *call_args, **kwargs):
        nonlocal inspected, saw_previous_conversation
        if url == ENDPOINT:
            messages = kwargs["json"]["messages"]
            assert selected not in str(messages), "Unrequested map selection reached the model"
            assert old_history not in messages[0]["content"], "History was elevated into the system instruction"
            saw_previous_conversation |= any(message["content"] == old_history for message in messages[1:-1])
            inspected += 1
        return underlying_post(url, *call_args, **kwargs)

    initialize_gee()
    with TemporaryDirectory() as directory, patch.object(httpx, "post", check_post):
        store = WorkbenchStore(Path(directory) / "context-isolation.sqlite3")
        app = create_app(include_lab2_compat=False)
        app.dependency_overrides[workbench_store] = lambda: store
        client = TestClient(app)
        unrelated = WorkbenchRun(id="a" * 32, created_at="2025-01-01T00:00:00Z", status="complete",
                                 message="先记一句我此前做了什么项目。", reply=old_history)
        store.save(unrelated)
        dem = ee.Image("USGS/SRTMGL1_003")
        geometry = ee.Geometry.Rectangle(bounds, geodesic=False)
        reference = ee.Dictionary({stat: dem.reduceRegion(getattr(ee.Reducer, stat)(), geometry, 30,
                                  dem.projection(), maxPixels=25_000_000).get("elevation")
                                   for stat in ("min", "max", "mean")}).getInfo()
        for label, context in (("clean", {}), ("prior_turn", {"parent_run_id": unrelated.id, "district": selected,
                                                            "viewport": [-3.8, 42.4, -3.6, 42.5]})):
            response = client.post("/api/workbench/runs", json={"message": prompt, **context})
            response.raise_for_status()
            run = store.get(response.json()["id"])
            assert run.status == "complete" and len(run.tables) == 1, (label, run.error_code, run.reply)
            assert [item.bbox for item in run.analysis_plan.regions] == [tuple(bounds)]
            table = run.tables[0]
            [row] = table.rows
            for stat in ("min", "max", "mean"):
                same_number(row[table.headers.index(stat)], reference[stat])
            print("PASS", label, "same explicit scope and independent result", run.model_calls, flush=True)
        assert inspected >= 2 and saw_previous_conversation
        print("PASS", "map selection excluded, conversation observed only as history", inspected, flush=True)


if __name__ == "__main__":
    main()
