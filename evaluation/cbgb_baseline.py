"""Run the unchanged workbench against original CBGB questions."""

import argparse
import csv
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data/cbgb/eval_set_2025_05_08.csv"
DATASET_SHA256 = "d1a16a7b76b9e9d61c90ca9b3cb86e9a6833369d28a1e1ed9d3b68adcc65cbf0"
NUMBER = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?(?!\w|\.\d)")
FINAL_ANSWER = re.compile(r"^\s*(?:\*\*)?(?:final answer|answer|最终答案|答案)\s*[:：](?:\*\*)?\s*(.+)$", re.I | re.M)


def write_json(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def round_sig(value):
    return round(value, 1 - math.floor(math.log10(abs(value)))) if value else 0


def answer_from_run(run):
    """Choose one explicit scalar without comparing any candidate to the answer key."""
    if run.get("status") != "complete":
        return None, "incomplete"
    primary = run.get("primary_result")
    if primary:
        value = primary["value"]
        if isinstance(value, str) and NUMBER.fullmatch(value.strip()):
            value = float(value.replace(",", ""))
        if type(value) in (int, float) and math.isfinite(value):
            return value, primary["source"]
        return None, "non_numeric_primary"
    if "primary_result" in run and run.get("action") == "run_gee_python":
        return None, "missing_primary"
    reply = run.get("reply", "")
    labeled = FINAL_ANSWER.findall(reply)
    if len(labeled) == 1:
        numbers = NUMBER.findall(labeled[0])
        if len(numbers) == 1:
            value = float(numbers[0].replace(",", ""))
            if math.isfinite(value):
                return value, "explicit_reply"
    reply_numbers = NUMBER.findall(reply)
    if len(reply_numbers) == 1:
        value = float(reply_numbers[0].replace(",", ""))
        if math.isfinite(value):
            return value, "reply"
    values = [cell for table in run.get("tables", []) for row in table["rows"] for cell in row
              if isinstance(cell, (float, int)) and not isinstance(cell, bool) and math.isfinite(cell)]
    if len(values) == 1:
        return values[0], "table"
    return None, "ambiguous_output" if values or reply_numbers else "no_numeric_output"


def reply_contains_primary(run):
    value, source = answer_from_run(run)
    if source not in ("emit_answer", "stdout"):
        return None
    return any(float(token.replace(",", "")) == value for token in NUMBER.findall(run.get("reply", "")))


def worker():
    from pydantic import ValidationError
    from backend.app.agents.workbench import execute_run, new_run
    from backend.app.models.workbench import WorkbenchRequest
    from backend.app.services.workbench_store import WorkbenchStore

    request_data = json.load(sys.stdin)
    directory = Path(request_data["directory"])
    try:
        request = WorkbenchRequest(message=request_data["question"], asset_ids=[])
    except ValidationError as exc:
        write_json(directory / "run.json", {"status": "submission_rejected", "error_code": "request_validation",
                   "validation": exc.errors(include_input=False, include_url=False)})
        return
    store = WorkbenchStore(directory / "workspace.sqlite3")
    run = new_run(request, store)
    execute_run(run, store)
    write_json(directory / "run.json", run.model_dump(mode="json"))


def run_case(case, index, output, timeout):
    directory = output / f"{index:02d}"
    directory.mkdir()
    # The source includes a benchmark ID header. Remove only that metadata.
    question = re.sub(r"^ID:[^\n]*\n", "", case["question"]).strip()
    query = {"question": question, "directory": str(directory)}
    start = time.perf_counter()
    process = subprocess.Popen([sys.executable, "-m", "evaluation.cbgb_baseline", "--worker"],
                               cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True,
                               env={**os.environ, "WORKBENCH_AUTH_MODE": "local"})
    status = None
    try:
        stdout, stderr = process.communicate(json.dumps(query), timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
        status = "timeout"
    (directory / "worker.log").write_text(stdout + "\n" + stderr, encoding="utf-8")
    raw = directory / "run.json"
    run = json.loads(raw.read_text()) if raw.exists() else {"status": status or "worker_error"}
    if status:
        run["status"] = status
    observed, extraction = answer_from_run(run)
    expected = float(case["expected_answer"])
    correct = observed is not None and round_sig(observed) == round_sig(expected)
    result = {
        "index": index, "id": case["id"], "title": case["title"], "difficulty": case["difficulty"],
        "question_length": len(question), "status": run["status"], "error_code": run.get("error_code"),
        "reply_contains_primary": reply_contains_primary(run),
        "action": run.get("action"), "extraction": extraction, "observed": observed, "expected": expected,
        "numeric_match_2sf": correct, "has_table_evidence": bool(run.get("tables")),
        "absolute_error": abs(observed - expected) if observed is not None else None,
        "model_calls": run.get("model_calls"), "model_usage": run.get("model_usage"),
        "model_seconds": run.get("model_seconds"), "execution_seconds": run.get("execution_seconds"),
        "wall_seconds": round(time.perf_counter() - start, 3),
        "steps": [{"title": step["title"], "status": step["status"], "error": step.get("error")}
                  for step in run.get("steps", [])],
        "trace": str(raw.relative_to(output)) if raw.exists() else None,
    }
    write_json(directory / "score.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rescore", action="store_true", help="Rescore saved runs without additional model calls")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if args.worker:
        worker()
        return
    if args.output is None:
        parser.error("--output is required")
    output = args.output.resolve()
    if args.rescore:
        rows = json.loads((output / "results.json").read_text())
        for row in rows:
            if row["trace"]:
                run = json.loads((output / row["trace"]).read_text())
                value, extraction = answer_from_run(run)
                row["reply_contains_primary"] = reply_contains_primary(run)
                row.update(observed=value, extraction=extraction,
                           absolute_error=abs(value-row["expected"]) if value is not None else None,
                           numeric_match_2sf=value is not None and round_sig(value) == round_sig(row["expected"]))
        rescored = output / "rescore-v2.json"
        with rescored.open("x", encoding="utf-8") as target:
            json.dump(rows, target, ensure_ascii=False, indent=2)
        print(f"Rescored {len(rows)} stored runs: {sum(row['numeric_match_2sf'] for row in rows)} numeric matches", flush=True)
        return
    output.mkdir(parents=True, exist_ok=False)
    if sha256(DATASET.read_bytes()).hexdigest() != DATASET_SHA256:
        raise ValueError("CBGB dataset hash differs from the frozen original")
    with DATASET.open() as source:
        cases = list(csv.DictReader(source))
    if len(cases) != 45:
        raise ValueError("Expected the original 45 tasks")
    files = sorted(path for path in (ROOT / "backend/app").rglob("*.py") if path.is_file())
    manifest = {str(path.relative_to(ROOT)): sha256(path.read_bytes()).hexdigest() for path in files}
    write_json(output / "manifest.json", {
        "started_at": datetime.now(timezone.utc).isoformat(), "dataset_sha256": DATASET_SHA256,
        "dataset_source": "https://storage.googleapis.com/cbgb-1/eval_set_2025_05_08.csv",
        "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "source_files_sha256": manifest, "workers": args.workers, "timeout_seconds": args.timeout,
        "evaluator_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "protocol": "One autonomous original question via WorkbenchRequest and execute_run; leading benchmark ID removed. "
                    "No attached data or prior conversation. Existing retries count within the same attempt. "
                    "Prefer the recorded primary scalar, with legacy reply/table fallback at two significant figures. "
                    "Ambiguous outputs fail; evidence availability recorded separately.",
    })
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = [executor.submit(run_case, case, index, output, args.timeout)
                   for index, case in enumerate(cases, 1)]
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            print(f"{len(results)}/45 #{result['index']} {result['status']} "
                  f"{result['error_code'] or result['extraction']} match={result['numeric_match_2sf']} "
                  f"{result['wall_seconds']}s", flush=True)
            write_json(output / "results.json", sorted(results, key=lambda row: row["index"]))
    difficulties = defaultdict(lambda: {"total": 0, "matches": 0})
    for result in results:
        group = difficulties[result["difficulty"]]
        group["total"] += 1
        group["matches"] += result["numeric_match_2sf"]
    summary = {"total": len(results), "numeric_matches": sum(row["numeric_match_2sf"] for row in results),
               "numeric_matches_with_table": sum(row["numeric_match_2sf"] and row["has_table_evidence"] for row in results),
               "status_counts": dict(Counter(row["status"] for row in results)),
               "extraction_counts": dict(Counter(row["extraction"] for row in results)),
               "difficulty": dict(difficulties)}
    write_json(output / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
