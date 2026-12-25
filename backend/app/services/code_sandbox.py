"""Controlled Earth Engine Python sandbox with thin runtime contract, layer delivery, and recovery loop."""

from __future__ import annotations

import ast
import math
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import perf_counter
from typing import TYPE_CHECKING, Any, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.app.core.errors import WorkflowError
from backend.app.models.analysis_plan import RasterArtifact, RasterPartRecord
from backend.app.models.workbench import PrimaryResult, TaskLayer, WorkbenchRun
from backend.app.models.workspace_assets import AssetId, AssetRecord, GeometryInput
from backend.app.services.earth_engine import current_project, scoped_tile_headers
from backend.app.services.workbench_store import WorkbenchStore

if TYPE_CHECKING:
    from backend.app.agents.workbench import RunContext

DEFAULT_MODEL = "deepseek-flash"
DEFAULT_SYNTHESIS_MODEL = "deepseek-chat"
DEEPSEEK_ENDPOINT = "https://api.deepseek.com/chat/completions"
DEFAULT_TIMEOUT_SECONDS = 150
DEFAULT_BOUNDS_TIMEOUT_SECONDS = 12.0
MAX_RECOVERY_ATTEMPTS = 3
MAX_EMITTED_LAYERS = 6

CODE_BLOCK_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)
JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*\n(\{.*?\})\s*```", re.IGNORECASE | re.DOTALL)
GEE_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
MISSING_ASSET_RE = re.compile(
    r"asset\s+['\"]?[^'\"]+['\"]?\s+(?:not\s+found|does\s+not\s+exist)|"
    r"table\s+not\s+found|image\s+not\s+found|collection\s+not\s+found|"
    r"未能加载[^\n]*资产|未找到可用[^\n]*资产|找不到[^\n]*资产",
    re.IGNORECASE,
)
SIDECAR_SCHEMA_VERSION = 1
SandboxOutcome = Literal["completed", "needs_input", "no_data", "unsupported", "execution_error"]
FORBIDDEN_IMPORTS = {"geemap", "folium", "ipyleaflet", "subprocess", "shutil", "socket"}
DANGEROUS_CALLS = ("os.system", "os.popen", "eval(", "exec(", "__import__(")
ENV_WHITELIST = (
    "PATH",
    "HOME",
    "USER",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
)

SANDBOX_SYSTEM_PROMPT = """You are an expert Google Earth Engine Python developer.
Write self-contained Earth Engine Python code to solve the user's geospatial analysis request.
Return ONLY the Python code inside a single ```python ... ``` code block, with no extra prose.
Exception (early stop without code): if a required external/private GEE asset ID is missing and not present in `resolved_references`, or the request is genuinely outside Earth Engine's capabilities (e.g., POI/landmark name lookup), do NOT guess asset IDs or fabricate data — instead return ONLY a single ```json ... ``` block:
```json
{"outcome": "needs_input" | "unsupported", "message": "Concise explanation or question in the user's language"}
```

Runtime environment & interfaces:
- Headless Python with `ee` already initialized. Do NOT call `ee.Authenticate()` or `ee.Initialize()`.
- Do NOT import browser map packages (`geemap`, `folium`, `ipyleaflet`) or call JavaScript `Map.*` methods.
- `WORKSPACE_ASSETS` (list of lightweight asset cards) lists authorized workspace assets, tagged by `source`: `explicit_reference` (attached in this turn), `last_turn_output` (produced in the previous turn), or `last_turn_reference` (spatial input from the previous turn). Always prefer `explicit_reference`; only use `last_turn_*` when the user continues from or refers back to the previous turn.
- `load_asset(asset_id)` loads an authorized asset from `WORKSPACE_ASSETS` as a live Earth Engine object (`ee.Geometry`, `ee.FeatureCollection`, `ee.Image`, `ee.ImageCollection`) or table dict (`{"title", "headers", "rows"}`). Always use `load_asset(asset_id)` to access drawings, derived layers, tables, or referenced assets instead of guessing coordinates.
- `emit_table(title, headers, rows, sources=None)` attaches a structured summary table to the workbench run.
- `emit_layer(title, ee_obj, vis_params=None, region=None, focus=True, legend=None)` publishes an `ee.Image`, `ee.FeatureCollection`, `ee.Feature`, or `ee.Geometry` to the workbench map (pass the study-area `region` when available so the map focuses cleanly).
- `emit_answer(value, unit=None, label=None)` records the requested final scalar or text. For numerical requests call it with a finite number, separate unit and metric label. Keep diagnostic counts in stdout.
- `request_clarification(question, reason="needs_input")` gracefully stops execution early when a runtime check reveals missing input (`reason="needs_input"`), empty/no-coverage data (`reason="no_data"`), or an unsupported operation (`reason="unsupported"`).

Delivery goals:
- Compute the requested result using `.getInfo()` and print a clear, concise conclusion to stdout (with units and brief context where helpful).
- Use `emit_table(...)` when a structured breakdown or comparison improves clarity.
- For spatial analyses, call `emit_layer(...)` to deliver key visual evidence focused on the study area (e.g., study boundary, filtered features, or derived raster layer) so the user can inspect results directly on the map.
"""

SANDBOX_EVAL_SYSTEM_PROMPT = """You are an expert Google Earth Engine Python developer.
Write self-contained Earth Engine Python code to solve the user's geospatial analysis request.
Return ONLY the Python code inside a single ```python ... ``` code block, with no extra prose.

Runtime environment & interfaces:
- Headless Python with `ee` already initialized. Do NOT call `ee.Authenticate()` or `ee.Initialize()`.
- Do NOT import browser map packages (`geemap`, `folium`, `ipyleaflet`) or call JavaScript `Map.*` methods.
- `WORKSPACE_ASSETS` (list of lightweight asset cards) lists authorized workspace assets; call `load_asset(asset_id)` to load any of them as a live `ee` object or table dict.
- Optional helpers: `emit_table(...)`, `emit_layer(...)`, `emit_answer(...)`.

Delivery goal (evaluation mode):
- Always call `.getInfo()` on the final Earth Engine value and print the final answer to stdout.
- If a single numerical answer is requested, print ONLY that number (at the requested precision, or 3 decimal places by default) on the last line of stdout, with no extra labels or units.
"""

SYNTHESIS_SYSTEM_PROMPT = """You are a concise, grounded geospatial analysis collaborator.
Given a JSON `Execution Evidence` packet from a completed Earth Engine sandbox run, synthesize a clear final response for the user and 1-2 directly executable follow-up suggestions.

Strict factual boundary (NON-NEGOTIABLE):
- Every dataset ID/name, spatial extent, numerical result, method detail, map layer title, and warning you mention MUST come 100% from the provided `Execution Evidence`.
- Do NOT invent unexecuted parameters, resolutions, dates, caveats, or dataset limitations that are not present in the evidence.
- Respond in the user's language (default to Simplified Chinese if the user wrote in Chinese).

Response style:
- Lead with the direct conclusion and **bold** key numbers (with units where present in the evidence).
- Use clean, concise Markdown formatting (e.g., **bold** for key figures/layer names, short bullet points for data/method/layers, inline `code` for dataset IDs) to maximize readability.
- Follow with 1-2 concise bullets or sentences summarizing the data/method actually used (from evidence) and guiding the user to inspect the map layers loaded on the left (if `layers` is non-empty).
- Mention warnings only if `warnings` is non-empty.
- Keep it crisp and conversational — do not dump raw stdout formatting or ASCII divider lines.
- Provide 1-2 `suggested_next_steps`: short, concrete, directly executable Earth Engine follow-up prompts grounded in the current study area / workspace assets / public GEE datasets (never suggest POI/landmark lookups or unsupported tools).

Return ONLY a valid JSON object with exactly these keys:
{"reply": "...", "suggested_next_steps": ["...", "..."]}
"""


class CodeSandboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    objective: str = Field(min_length=2, max_length=400, description="Concise summary of the Earth Engine computation to run")
    expected_output: Literal["number", "table", "summary"] = Field(
        default="number",
        description="Primary output shape expected by the user",
    )
    use_assets: list[AssetId] = Field(
        default_factory=list,
        max_length=6,
        description="Optional attached workspace asset IDs whose metadata/GEE IDs should be provided to the script",
    )


@dataclass(frozen=True)
class SandboxModelConfig:
    model: str = DEFAULT_MODEL
    endpoint: str = DEEPSEEK_ENDPOINT
    api_key_envs: tuple[str, ...] = ("DEEPSEEK_API_KEY", "DS_API_KEY")
    max_tokens: int = 16384
    timeout: int = 120


@dataclass
class SandboxRunResult:
    stdout: str
    stderr: str
    returncode: int
    seconds: float
    timed_out: bool = False
    schema_version: int = SIDECAR_SCHEMA_VERSION
    outcome: SandboxOutcome = "completed"
    early_stop: dict[str, str] | None = None
    tables: list[dict[str, Any]] = field(default_factory=list)
    layers: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    import_ee_seconds: float = 0.0
    ee_init_seconds: float = 0.0
    bounds_seconds: float = 0.0
    answer: Any = None
    answer_unit: str | None = None
    answer_label: str | None = None


def sandbox_enabled() -> bool:
    flag = os.getenv("WORKBENCH_CODE_SANDBOX_ENABLED", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    if flag in {"0", "false", "no", "off"}:
        return False
    return os.getenv("WORKBENCH_AUTH_MODE", "").strip().lower() != "google"


def sandbox_mode() -> Literal["workbench", "eval"]:
    raw = os.getenv("WORKBENCH_SANDBOX_MODE", "").strip().lower()
    return "eval" if raw == "eval" else "workbench"


def resolve_model_for_attempt(attempt: int) -> SandboxModelConfig:
    """Selects model config for a given 1-based recovery attempt (supports tiered escalation)."""
    tiers_raw = os.getenv("WORKBENCH_SANDBOX_MODEL_TIERS", "").strip()
    if tiers_raw:
        tiers = [item.strip() for item in tiers_raw.split(",") if item.strip()]
        if tiers:
            index = min(max(attempt - 1, 0), len(tiers) - 1)
            return SandboxModelConfig(model=tiers[index])
    default_model = os.getenv("WORKBENCH_SANDBOX_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    return SandboxModelConfig(model=default_model)


def extract_python_code(text: str) -> str:
    matches = CODE_BLOCK_RE.findall(text or "")
    if matches:
        return "\n\n".join(block.strip() for block in matches if block.strip())
    return (text or "").strip()


def parse_early_stop_reply(raw_reply: str) -> dict[str, str] | None:
    """Detects a structured pre-code early-stop JSON block returned by the sandbox LLM."""
    text = (raw_reply or "").strip()
    if not text or "```python" in text.lower():
        return None
    candidate = None
    match = JSON_BLOCK_RE.search(text)
    if match:
        candidate = match.group(1).strip()
    elif text.startswith("{") and text.endswith("}"):
        candidate = text
    if not candidate:
        return None
    try:
        parsed = json.loads(candidate)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    outcome = str(parsed.get("outcome") or "").strip().lower()
    message = str(parsed.get("message") or "").strip()
    if outcome in {"needs_input", "unsupported", "no_data"} and message:
        return {"outcome": outcome, "message": message}
    return None


def extract_gee_asset_ids(code: str) -> list[str]:
    """Extracts GEE asset ID string literals referenced by ee.Image/ImageCollection/FeatureCollection/getAsset."""
    if not code.strip():
        return []
    found: list[str] = []
    seen: set[str] = set()
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    ee_ctors = {"Image", "ImageCollection", "FeatureCollection", "getAsset"}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        attr_name = func.attr if isinstance(func, ast.Attribute) else None
        if attr_name not in ee_ctors or not node.args:
            continue
        first_arg = node.args[0]
        if isinstance(first_arg, ast.Constant) and isinstance(first_arg.value, str):
            val = first_arg.value.strip()
            if GEE_ASSET_ID_RE.fullmatch(val) and not val.startswith(("http:", "https:", "gs:")) and val not in seen:
                seen.add(val)
                found.append(val)
    return found


def _is_missing_asset_error(issue: str) -> bool:
    return bool(MISSING_ASSET_RE.search(issue or ""))


def build_sandbox_context(
    original_query: str,
    asset_cards: list[dict[str, Any]] | None = None,
    parents: list[WorkbenchRun] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Builds the sandbox user prompt preserving `original_query` verbatim + structured `resolved_references`.

    Never injects raw multi-turn chat history into the sandbox.
    """
    recent_gee_assets: list[str] = []
    seen_gee: set[str] = set()
    for card in asset_cards or []:
        gid = card.get("gee_id")
        if isinstance(gid, str) and gid and gid not in seen_gee:
            seen_gee.add(gid)
            recent_gee_assets.append(gid)
    for parent in list(parents or [])[:3]:
        for gid in getattr(parent, "recent_gee_assets", None) or []:
            if isinstance(gid, str) and gid and gid not in seen_gee:
                seen_gee.add(gid)
                recent_gee_assets.append(gid)

    resolved_references: dict[str, Any] = {}
    if asset_cards:
        resolved_references["workspace_assets"] = asset_cards
    if recent_gee_assets:
        resolved_references["recent_gee_assets"] = recent_gee_assets

    if not resolved_references:
        return original_query, resolved_references

    prompt = (
        f"{original_query}\n\n"
        "Resolved session references (`resolved_references`; workspace assets are also in `WORKSPACE_ASSETS` "
        "and loadable via `load_asset(asset_id)`):\n"
        + json.dumps(resolved_references, ensure_ascii=False)
    )
    return prompt, resolved_references


def clean_ee_code(code: str) -> str:
    patterns = (
        r"^(\s*).*ee\.Authenticate\(.*\).*$",
        r"^(\s*).*ee\.Initialize\(.*\).*$",
    )
    cleaned = code
    for pattern in patterns:
        cleaned = re.sub(pattern, r"\1pass", cleaned, flags=re.MULTILINE)
    return cleaned.strip()


def static_verify_code(code: str) -> list[str]:
    """Minimal baseline checks: syntax, forbidden GUI/system imports, dangerous calls, and JS Map calls."""
    issues: list[str] = []
    if not code.strip():
        return ["Empty Python code returned."]

    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"Python SyntaxError at line {exc.lineno}: {exc.msg}"]

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_IMPORTS:
                    issues.append(f"Forbidden import '{alias.name}': run in headless Python with `ee` only.")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in FORBIDDEN_IMPORTS:
                issues.append(f"Forbidden import from '{node.module}': run in headless Python with `ee` only.")

    for call in DANGEROUS_CALLS:
        if call in code:
            issues.append(f"Disallowed call '{call.rstrip('(')}' in sandboxed Earth Engine script.")

    if re.search(r"\bMap\.(?:addLayer|centerObject|setCenter)\s*\(", code):
        issues.append("JavaScript `Map.*` calls are unavailable in headless Python; use `emit_layer(...)` instead.")

    return issues


def runtime_verify_output(
    result: SandboxRunResult,
    *,
    expected_output: str,
    attempt: int,
    max_attempts: int,
    mode: Literal["workbench", "eval"] = "workbench",
) -> list[str]:
    """Post-execution verification catching runtime exceptions and empty/null outputs."""
    if result.timed_out:
        return [f"Execution timed out after {int(result.seconds)}s. Narrow spatial/temporal filters or reduce unnecessary client-side calls."]
    if result.returncode != 0:
        err = (result.stderr or result.stdout or f"Process exited with code {result.returncode}").strip()
        return [f"Execution error:\n{err[-1800:]}"]

    stdout = result.stdout.strip()
    has_structured = result.answer is not None or bool(result.tables) or bool(result.layers)
    if not stdout and not has_structured:
        return ["Script succeeded with exit code 0 but produced no output. Call `.getInfo()` and `print(...)` the final result."]

    last_line = stdout.splitlines()[-1].strip() if stdout else ""
    if not has_structured and last_line.lower() in {"none", "null", "nan", "[]", "{}"}:
        return [f"Script output was `{last_line}` (empty/null). Check filters, band names, geometry bounds, or property keys."]

    if mode == "eval" and attempt < max_attempts and expected_output == "number" and last_line in {"0", "0.0", "0.00", "0.000"}:
        return [
            "Script returned `0` (potential silent masking/empty-class error). Verify that masks, band scaling, class labels, and geometry are non-empty, and only return 0 if genuinely verified."
        ]

    return []


def _primary_result(result: SandboxRunResult, expected_output: str) -> PrimaryResult | None:
    value = result.answer
    if value is not None:
        if type(value) not in (str, int, float) or isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, str) and not value.strip():
            return None
        return PrimaryResult(value=value, unit=result.answer_unit, label=result.answer_label, source="emit_answer")
    # Legacy scripts may print a single scalar. Never take the last number from a log.
    text = result.stdout.strip()
    if expected_output == "number" and re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", text):
        number = float(text)
        if math.isfinite(number):
            return PrimaryResult(value=number, source="stdout")
    return None


def _error_summary(issue: str, limit: int = 400) -> str:
    """Extracts the most diagnostic tail of a runtime traceback (skipping _runner/runpy header frames)."""
    text = (issue or "").strip()
    if len(text) <= limit:
        return text
    marker = 'File "'
    user_idx = text.rfind("user_script.py")
    if user_idx != -1:
        line_start = text.rfind(marker, 0, user_idx)
        candidate = text[line_start if line_start != -1 else user_idx :]
        if len(candidate) <= limit:
            return candidate
        return "…" + candidate[-(limit - 1) :]
    return "…" + text[-(limit - 1) :]


def _log_sandbox_event(severity: str, **fields: Any) -> None:
    payload = {"severity": severity, "event": "code_sandbox", **fields}
    print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)


def _call_code_llm(
    messages: list[dict[str, str]],
    usage_observer=None,
    *,
    model_config: SandboxModelConfig | None = None,
    meta: dict[str, Any] | None = None,
) -> tuple[str, int | None]:
    cfg = model_config or resolve_model_for_attempt(1)
    key = next((os.getenv(env_name) for env_name in cfg.api_key_envs if os.getenv(env_name)), None)
    if not key:
        envs = " 或 ".join(cfg.api_key_envs)
        raise WorkflowError("deepseek_key_missing", f"请配置 {envs}。", 503)
    try:
        response = httpx.post(
            cfg.endpoint,
            headers={"Authorization": f"Bearer {key}"},
            timeout=cfg.timeout,
            json={"model": cfg.model, "messages": messages, "max_tokens": cfg.max_tokens},
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise WorkflowError("deepseek_http", f"DeepSeek 返回 HTTP {exc.response.status_code}。", 502) from exc
    except httpx.RequestError as exc:
        raise WorkflowError("deepseek_unreachable", "无法连接 DeepSeek，请稍后重试。", 503) from exc

    data = response.json()
    usage = data.get("usage") or {}
    if usage_observer:
        usage_observer(usage)
    choice = data["choices"][0]
    if meta is not None:
        meta["finish_reason"] = choice.get("finish_reason")
        details = usage.get("completion_tokens_details") or {}
        if "reasoning_tokens" in details:
            meta["reasoning_tokens"] = details["reasoning_tokens"]
        if "completion_tokens" in usage:
            meta["completion_tokens"] = usage["completion_tokens"]
    content = choice["message"].get("content") or ""
    return content, usage.get("total_tokens")


def _build_sandbox_env(bearer_token: str | None) -> dict[str, str]:
    """Constructs a minimal environment whitelist for the sandbox subprocess."""
    env: dict[str, str] = {}
    for key in ENV_WHITELIST:
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    if not bearer_token and "GOOGLE_APPLICATION_CREDENTIALS" in os.environ:
        env["GOOGLE_APPLICATION_CREDENTIALS"] = os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
    env["WORKBENCH_AUTH_MODE"] = "local"
    env["PYTHONWARNINGS"] = "ignore::DeprecationWarning"
    env["PYTHONIOENCODING"] = "utf-8"
    if bearer_token:
        env["GEE_SANDBOX_TOKEN"] = bearer_token
    return env


def _geometry_to_geojson(geometry: GeometryInput) -> dict[str, Any]:
    if geometry.type == "point" and geometry.coordinates is not None:
        return {"type": "Point", "coordinates": list(geometry.coordinates)}
    if geometry.type == "rectangle" and geometry.bounds is not None:
        w, s, e, n = geometry.bounds
        return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
    vertices = [list(pt) for pt in (geometry.vertices or [])]
    if geometry.type == "line":
        return {"type": "LineString", "coordinates": vertices}
    ring = vertices if vertices and vertices[-1] == vertices[0] else [*vertices, vertices[0]]
    return {"type": "Polygon", "coordinates": [ring]}


def _geometry_bounds(geometry: GeometryInput) -> list[float] | None:
    if geometry.type == "point" and geometry.coordinates is not None:
        lon, lat = geometry.coordinates
        return [round(lon, 6), round(lat, 6), round(lon, 6), round(lat, 6)]
    if geometry.type == "rectangle" and geometry.bounds is not None:
        return [round(float(v), 6) for v in geometry.bounds]
    if geometry.vertices:
        xs = [pt[0] for pt in geometry.vertices]
        ys = [pt[1] for pt in geometry.vertices]
        return [round(min(xs), 6), round(min(ys), 6), round(max(xs), 6), round(max(ys), 6)]
    return None


def _asset_to_card_and_payload(
    store: WorkbenchStore,
    item: AssetRecord,
    *,
    source: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    card: dict[str, Any] = {
        "asset_id": item.id,
        "title": item.title,
        "kind": item.kind,
        "origin": item.origin,
        "source": source,
    }
    if item.gee_id:
        card["gee_id"] = item.gee_id
    for meta_key, card_key in (("bands", "bands"), ("fields", "fields"), ("columns", "columns"),
                               ("bounds", "bounds"), ("scale", "scale"), ("crs", "crs"),
                               ("point_count", "point_count"), ("row_count", "row_count")):
        if item.metadata.get(meta_key) is not None:
            card[card_key] = item.metadata[meta_key]

    payload: dict[str, Any] | None = None
    if item.ref == "gee" and item.gee_id:
        payload = {"type": "gee", "kind": item.kind, "gee_id": item.gee_id}
        card["return_type"] = {"raster": "ee.Image", "collection": "ee.ImageCollection"}.get(item.kind, "ee.FeatureCollection")
    elif item.drawing:
        feats = item.drawing.features
        card["drawing_scope"] = item.drawing.scope
        card["feature_count"] = len(feats)
        card["feature_names"] = [f.name for f in feats]
        boxes = [b for f in feats if (b := _geometry_bounds(f.geometry)) is not None]
        if boxes:
            card["bounds"] = [min(b[0] for b in boxes), min(b[1] for b in boxes),
                              max(b[2] for b in boxes), max(b[3] for b in boxes)]
        if item.drawing.scope == "feature" and len(feats) == 1:
            payload = {"type": "geometry", "geojson": _geometry_to_geojson(feats[0].geometry), "name": feats[0].name}
            card["return_type"] = "ee.Geometry"
        else:
            payload = {
                "type": "feature_collection",
                "features": [
                    {"id": f.id, "name": f.name, "geometry": _geometry_to_geojson(f.geometry)}
                    for f in feats
                ],
            }
            card["return_type"] = "ee.FeatureCollection"
    elif item.geometry:
        bbox = _geometry_bounds(item.geometry)
        if bbox:
            card["bounds"] = bbox
        payload = {"type": "geometry", "geojson": _geometry_to_geojson(item.geometry), "name": item.title}
        card["return_type"] = "ee.Geometry"
    elif item.ref == "run_raster" and item.run_id and item.output_id:
        raster = store.get_raster(item.run_id, item.output_id)
        if raster and raster.parts:
            if raster.asset_type == "FeatureCollection" and raster.vector_collection:
                card["kind"] = "vector"
                card["return_type"] = "ee.FeatureCollection"
                payload = {
                    "type": "run_raster",
                    "asset_type": "FeatureCollection",
                    "vector_collection": raster.vector_collection,
                    "image": raster.parts[0].image,
                    "bands": [],
                    "title": raster.title,
                }
            else:
                card.setdefault("bands", raster.bands)
                card["return_type"] = "ee.Image"
                payload = {"type": "run_raster", "asset_type": "Image", "image": raster.parts[0].image, "bands": raster.bands, "title": raster.title}
    elif item.ref == "run_points" and item.run_id:
        points = store.get_points(item.run_id)
        if points:
            card["return_type"] = "ee.FeatureCollection"
            payload = {"type": "geojson_fc", "geojson": points.data}
    elif item.ref == "run_table" and item.run_id and item.output_id:
        source_run = store.get(item.run_id)
        table = next((t for t in source_run.tables if t.id == item.output_id), None) if source_run else None
        if table:
            card.setdefault("columns", table.headers)
            card.setdefault("row_count", len(table.rows))
            card["return_type"] = "dict"
            payload = {"type": "table", "title": table.title, "headers": table.headers, "rows": table.rows}
    return card, payload


def build_sandbox_assets(
    store: WorkbenchStore,
    references: list[AssetRecord],
    parents: list[WorkbenchRun] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Builds lightweight Asset Cards (for prompt) and read-only payload inputs (for load_asset).

    `parents` is ordered newest-first (`parents[0]` is the immediately preceding turn).
    """
    cards: list[dict[str, Any]] = []
    inputs: dict[str, dict[str, Any]] = {}
    explicit_ids = {item.id for item in references}

    for item in references:
        card, payload = _asset_to_card_and_payload(store, item, source="explicit_reference")
        if payload is not None:
            inputs[item.id] = payload
            cards.append(card)

    # Walk parents newest-first (`parents[0]` is the immediate previous turn) to find recent outputs & spatial refs
    ordered_parents = list(parents or [])
    last_with_outputs = next(
        (p for p in ordered_parents if p.layers or p.rasters or p.tables),
        None,
    )
    if last_with_outputs is not None:
        seen_rasters = {(item.run_id, item.output_id) for item in references if item.ref == "run_raster"}
        raster_ids: list[tuple[str, str, tuple[float, float, float, float] | None]] = []
        for layer in last_with_outputs.layers:
            if "/rasters/" in layer.url:
                art_id = layer.url.rsplit("/", 1)[-1]
                raster_ids.append((art_id, layer.title, layer.bounds))
        for r_sum in last_with_outputs.rasters:
            if all(existing != r_sum.id for existing, _, _ in raster_ids):
                raster_ids.append((r_sum.id, r_sum.title, None))

        for art_id, title, bounds in raster_ids:
            if (last_with_outputs.id, art_id) in seen_rasters:
                continue
            raster = store.get_raster(last_with_outputs.id, art_id)
            if not raster or not raster.parts:
                continue
            handle = f"prev_{art_id}"
            if handle in inputs:
                continue
            if raster.asset_type == "FeatureCollection" and raster.vector_collection:
                inputs[handle] = {
                    "type": "run_raster",
                    "asset_type": "FeatureCollection",
                    "vector_collection": raster.vector_collection,
                    "image": raster.parts[0].image,
                    "bands": [],
                    "title": raster.title,
                }
                card = {
                    "asset_id": handle,
                    "title": title,
                    "kind": "vector",
                    "origin": "agent",
                    "source": "last_turn_output",
                    "return_type": "ee.FeatureCollection",
                }
            else:
                inputs[handle] = {"type": "run_raster", "asset_type": "Image", "image": raster.parts[0].image, "bands": raster.bands, "title": raster.title}
                card = {
                    "asset_id": handle,
                    "title": title,
                    "kind": "raster",
                    "origin": "agent",
                    "source": "last_turn_output",
                    "return_type": "ee.Image",
                    "bands": raster.bands,
                }
            if bounds is not None:
                card["bounds"] = list(bounds)
            cards.append(card)

        seen_tables = {(item.run_id, item.output_id) for item in references if item.ref == "run_table"}
        for table in last_with_outputs.tables:
            if (last_with_outputs.id, table.id) in seen_tables:
                continue
            handle = f"prev_{table.id}"
            if handle in inputs:
                continue
            inputs[handle] = {"type": "table", "title": table.title, "headers": table.headers, "rows": table.rows}
            cards.append({
                "asset_id": handle,
                "title": table.title,
                "kind": "table",
                "origin": "agent",
                "source": "last_turn_output",
                "return_type": "dict",
                "columns": table.headers,
                "row_count": len(table.rows),
            })

    # Inherit spatial assets explicitly attached in the most recent parent that had references (distinctly tagged)
    last_with_refs = next((p for p in ordered_parents if p.asset_ids), None)
    if last_with_refs is not None:
        from backend.app.services import workspace_assets as _wa
        for prev_asset_id in last_with_refs.asset_ids:
            if prev_asset_id in explicit_ids or prev_asset_id in inputs:
                continue
            try:
                prev_asset = _wa.asset_get(store, prev_asset_id)
            except WorkflowError:
                continue
            if prev_asset.kind not in {"region", "vector", "points", "raster", "collection"}:
                continue
            card, payload = _asset_to_card_and_payload(store, prev_asset, source="last_turn_reference")
            if payload is not None:
                inputs[prev_asset.id] = payload
                cards.append(card)

    return cards, inputs


def _build_runner_source(
    *,
    user_script_path: Path,
    out_json_path: Path,
    inputs_json_path: Path,
    project_id: str,
    use_bearer_token: bool,
    assets_json: str,
    bounds_timeout: float = DEFAULT_BOUNDS_TIMEOUT_SECONDS,
) -> str:
    init_block = (
        "from google.oauth2.credentials import Credentials\n"
        "_token = os.environ.pop('GEE_SANDBOX_TOKEN', None)\n"
        f"ee.Initialize(credentials=Credentials(_token), project={project_id!r})\n"
        "del _token\n"
        if use_bearer_token
        else f"ee.Initialize(project={project_id!r})\n"
    )
    return f"""import atexit
import json
from math import isfinite
import os
import re
import runpy
import threading
from time import perf_counter

_t0 = perf_counter()
import ee
_import_ee_s = round(perf_counter() - _t0, 3)

_t1 = perf_counter()
{init_block}
_ee_init_s = round(perf_counter() - _t1, 3)
_SANDBOX_OUT = {str(out_json_path)!r}
_SANDBOX_IN = {str(inputs_json_path)!r}
_SANDBOX_DATA = {{
    "schema_version": {SIDECAR_SCHEMA_VERSION},
    "outcome": "completed",
    "early_stop": None,
    "tables": [],
    "layers": [],
    "warnings": [],
    "import_ee_seconds": _import_ee_s,
    "ee_init_seconds": _ee_init_s,
    "bounds_seconds": 0.0,
    "answer": None,
}}
_MAX_LAYERS = {MAX_EMITTED_LAYERS}
_BOUNDS_TIMEOUT = {bounds_timeout!r}
_BOUNDS_CACHE = {{}}
_LAST_VALID_BOUNDS = None
WORKSPACE_ASSETS = json.loads({assets_json!r})
with open(_SANDBOX_IN, "r", encoding="utf-8") as _in_f:
    _SANDBOX_INPUTS = json.load(_in_f)

def _flush_sidecar():
    try:
        with open(_SANDBOX_OUT, "w", encoding="utf-8") as _f:
            json.dump(_SANDBOX_DATA, _f, ensure_ascii=False, default=str)
    except Exception:
        pass

atexit.register(_flush_sidecar)

def load_asset(asset_id):
    key = str(asset_id)
    if key not in _SANDBOX_INPUTS:
        available = sorted(_SANDBOX_INPUTS.keys())
        raise KeyError(f"Asset {{key!r}} is not authorized or not attached to this run. Available asset_ids: {{available}}")
    spec = _SANDBOX_INPUTS[key]
    kind = spec.get("type")
    if kind == "gee":
        gee_id = spec["gee_id"]
        asset_kind = spec.get("kind")
        if asset_kind == "raster":
            return ee.Image(gee_id)
        if asset_kind == "collection":
            return ee.ImageCollection(gee_id)
        return ee.FeatureCollection(gee_id)
    if kind == "geometry":
        return ee.Geometry(spec["geojson"])
    if kind == "feature_collection":
        feats = [
            ee.Feature(ee.Geometry(item["geometry"]), {{"id": item["id"], "name": item["name"]}})
            for item in spec.get("features", [])
        ]
        return ee.FeatureCollection(feats)
    if kind == "geojson_fc":
        return ee.FeatureCollection(spec["geojson"])
    if kind == "run_raster":
        if spec.get("asset_type") == "FeatureCollection" and spec.get("vector_collection"):
            return ee.FeatureCollection(ee.deserializer.decode(spec["vector_collection"]))
        return ee.Image(ee.deserializer.decode(spec["image"]))
    if kind == "table":
        return {{"title": spec.get("title"), "headers": list(spec.get("headers") or []), "rows": list(spec.get("rows") or [])}}
    raise ValueError(f"Unsupported asset payload type: {{kind!r}}")

def emit_table(title, headers, rows, sources=None):
    _SANDBOX_DATA["tables"].append({{
        "title": str(title),
        "headers": [str(h) for h in headers],
        "rows": rows,
        "sources": list(sources or ["Google Earth Engine (Python Sandbox)"]),
    }})

def emit_answer(value, unit=None, label=None):
    _SANDBOX_DATA["answer"] = value
    _SANDBOX_DATA["answer_unit"] = str(unit) if unit is not None else None
    _SANDBOX_DATA["answer_label"] = str(label) if label is not None else None

def request_clarification(question, reason="needs_input"):
    outcome = str(reason or "needs_input").strip().lower()
    if outcome not in ("needs_input", "no_data", "unsupported"):
        outcome = "needs_input"
    _SANDBOX_DATA["outcome"] = outcome
    _SANDBOX_DATA["early_stop"] = {{"outcome": outcome, "message": str(question).strip(), "reason": outcome}}
    raise SystemExit(0)

def _safe_bounds(target, timeout_sec=_BOUNDS_TIMEOUT):
    global _LAST_VALID_BOUNDS
    if target is None:
        return None
    cache_key = id(target)
    if cache_key in _BOUNDS_CACHE:
        return _BOUNDS_CACHE[cache_key]
    started = perf_counter()
    box = {{"bounds": None, "error": None}}

    def _compute():
        try:
            if isinstance(target, ee.FeatureCollection):
                geom = target.geometry(1000)
            elif isinstance(target, ee.Feature):
                geom = target.geometry(1000)
            elif isinstance(target, ee.Geometry):
                geom = target
            elif isinstance(target, ee.Image):
                geom = target.geometry()
            else:
                return
            ring = geom.bounds(1000, "EPSG:4326").coordinates().getInfo()[0]
            points = [(float(p[0]), float(p[1])) for p in ring]
            if not points or any(not isfinite(v) for p in points for v in p):
                return
            xs, ys = zip(*points)
            bbox = [min(xs), min(ys), max(xs), max(ys)]
            if (bbox[2] - bbox[0]) >= 359.5 and (bbox[3] - bbox[1]) >= 179.0:
                return
            box["bounds"] = bbox
        except Exception as exc:
            box["error"] = f"{{type(exc).__name__}}: {{exc}}"

    worker = threading.Thread(target=_compute, daemon=True)
    worker.start()
    worker.join(timeout=timeout_sec)
    _SANDBOX_DATA["bounds_seconds"] = round(_SANDBOX_DATA["bounds_seconds"] + perf_counter() - started, 3)
    if worker.is_alive():
        _SANDBOX_DATA["warnings"].append(f"emit_layer bounds timed out after {{timeout_sec}}s; skipped auto-focus.")
        _BOUNDS_CACHE[cache_key] = None
        return None
    if box["error"]:
        _SANDBOX_DATA["warnings"].append(f"emit_layer bounds skipped: {{box['error']}}")
    _BOUNDS_CACHE[cache_key] = box["bounds"]
    if box["bounds"] is not None:
        _LAST_VALID_BOUNDS = box["bounds"]
    return box["bounds"]

def _safe_band_names(image, timeout_sec=5.0):
    box = {{"bands": None}}
    def _worker():
        try:
            names = image.bandNames().getInfo()
            if isinstance(names, list):
                box["bands"] = [str(b) for b in names if str(b).strip()]
        except Exception:
            pass
    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout_sec)
    return box["bands"] or []

def _is_color_value(val):
    if not isinstance(val, str):
        return False
    s = val.strip()
    if not s:
        return False
    if re.fullmatch(r"#?(?:[0-9a-fA-F]{{3}}|[0-9a-fA-F]{{4}}|[0-9a-fA-F]{{6}}|[0-9a-fA-F]{{8}})", s):
        return True
    if re.fullmatch(r"(?:rgba?|hsla?)\\([^)]+\\)", s, re.IGNORECASE):
        return True
    return s.lower() in {{
        "red", "green", "blue", "yellow", "orange", "purple", "cyan", "magenta",
        "white", "black", "gray", "grey", "brown", "pink", "teal", "navy",
        "lime", "olive", "maroon", "aqua", "silver", "gold", "coral", "crimson",
        "indigo", "violet", "turquoise", "tan", "beige", "khaki", "salmon",
    }}

def _normalize_color(val):
    s = str(val).strip()
    if re.fullmatch(r"(?:[0-9a-fA-F]{{3}}|[0-9a-fA-F]{{4}}|[0-9a-fA-F]{{6}}|[0-9a-fA-F]{{8}})", s):
        return "#" + s
    return s

def _clean_legend(raw_legend):
    if not isinstance(raw_legend, dict):
        return {{}}
    source = raw_legend
    for nested_key in ("items", "entries", "classes", "legend"):
        if isinstance(raw_legend.get(nested_key), dict):
            source = raw_legend[nested_key]
            break
    cleaned = {{}}
    for k, v in source.items():
        key_str = str(k).strip()
        if not key_str or key_str.lower() in ("title", "unit", "label", "name", "type", "items", "entries"):
            continue
        if _is_color_value(v):
            cleaned[key_str] = _normalize_color(v)
    return cleaned

def _extract_class_metadata(vis):
    values = vis.get("class_values") or vis.get("values")
    names = vis.get("class_names") or vis.get("names")
    palette = vis.get("class_palette") or vis.get("palette")
    if isinstance(values, list) and values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        meta = []
        for idx, val in enumerate(values):
            int_val = int(val)
            label = str(names[idx]).strip() if isinstance(names, list) and idx < len(names) and str(names[idx]).strip() else str(int_val)
            color = _normalize_color(palette[idx]) if isinstance(palette, list) and idx < len(palette) and _is_color_value(palette[idx]) else ""
            meta.append({{"value": int_val, "label": label, "color": color}})
        return meta
    return []

def _classify_geom_names(names):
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
    if len(canonical) == 1:
        return next(iter(canonical))
    return "mixed"

def _safe_vector_geom_type(fc, timeout_sec=4.0):
    box = {{"geom_type": None, "has_geometry": None}}
    def _worker():
        try:
            spatial = fc.filter(ee.Filter.notNull([".geo"]))
            hist = spatial.limit(50).map(lambda f: ee.Feature(None, {{"_gt": f.geometry().type()}})).aggregate_histogram("_gt").getInfo()
            if isinstance(hist, dict):
                if not hist:
                    box["has_geometry"] = False
                else:
                    box["has_geometry"] = True
                    box["geom_type"] = _classify_geom_names(hist.keys())
        except Exception:
            pass
    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    t.join(timeout_sec)
    if t.is_alive() or box["has_geometry"] is None:
        _SANDBOX_DATA["warnings"].append("Could not verify vector geometry in time; publishing with mixed styling.")
        return "mixed", None
    return (box["geom_type"] or "mixed"), box["has_geometry"]

def _parse_hex_rgba(raw_hex, default_hex="#169cad", default_opacity=0.16):
    s = str(raw_hex or "").strip().lstrip("#")
    if len(s) == 8 and re.fullmatch(r"[0-9a-fA-F]{{8}}", s):
        return "#" + s[:6], round(int(s[6:], 16) / 255.0, 2)
    if len(s) == 6 and re.fullmatch(r"[0-9a-fA-F]{{6}}", s):
        return "#" + s, default_opacity
    return default_hex, default_opacity

def emit_layer(title, ee_obj, vis_params=None, region=None, focus=True, legend=None):
    try:
        if len(_SANDBOX_DATA["layers"]) >= _MAX_LAYERS:
            _SANDBOX_DATA["warnings"].append(f"emit_layer({{title!r}}) skipped: exceeded max {{_MAX_LAYERS}} layers.")
            return
        vis = dict(vis_params) if isinstance(vis_params, dict) else {{}}
        vector_collection = None
        vector_style = None
        vector_geom_type = None
        class_metadata = []
        if isinstance(ee_obj, ee.Image):
            image = ee_obj
            class_metadata = _extract_class_metadata(vis)
            visualization = {{k: v for k, v in vis.items() if k not in ("class_values", "class_names", "class_palette")}}
            raw_bands = visualization.get("bands")
            if isinstance(raw_bands, str) and raw_bands.strip():
                bands = [raw_bands.strip()]
                visualization["bands"] = bands
            elif isinstance(raw_bands, list) and raw_bands:
                bands = [str(b) for b in raw_bands if str(b).strip()]
            else:
                bands = _safe_band_names(ee_obj)
            asset_type = "Image"
            layer_kind = "raster_multiband" if len(bands) >= 3 else "raster_singleband"
        elif isinstance(ee_obj, (ee.FeatureCollection, ee.Feature, ee.Geometry)):
            if isinstance(ee_obj, ee.Geometry):
                fc = ee.FeatureCollection([ee.Feature(ee_obj)])
            elif isinstance(ee_obj, ee.Feature):
                fc = ee.FeatureCollection([ee_obj])
            else:
                fc = ee_obj
            vector_geom_type, has_geometry = _safe_vector_geom_type(fc)
            if has_geometry is False:
                _SANDBOX_DATA["warnings"].append(
                    f"emit_layer({{title!r}}) skipped: FeatureCollection has no geometries (use emit_table for attribute-only data)."
                )
                return
            style_keys = ("color", "fillColor", "width", "pointSize", "lineType", "styleProperty")
            style_args = {{k: vis[k] for k in style_keys if k in vis}}
            style_args.setdefault("color", "169cad")
            style_args.setdefault("fillColor", "169cad28")
            style_args.setdefault("width", 2)
            image = fc.style(**style_args)
            try:
                vector_collection = ee.serializer.encode(fc)
            except Exception:
                vector_collection = None
            stroke_hex, _ = _parse_hex_rgba(style_args.get("color"), "#169cad", 1.0)
            fill_hex, fill_opacity = _parse_hex_rgba(style_args.get("fillColor"), stroke_hex, 0.16)
            vector_style = {{
                "color": stroke_hex,
                "width": float(style_args.get("width", 2)),
                "fillColor": fill_hex,
                "fillOpacity": fill_opacity,
                "pointSize": float(style_args.get("pointSize", 4)),
            }}
            visualization = {{}}
            bands = []
            asset_type = "FeatureCollection"
            layer_kind = "vector"
        else:
            raise TypeError(f"Unsupported ee_obj type {{type(ee_obj).__name__}}; expected Image, FeatureCollection, Feature, or Geometry.")

        encoded_image = ee.serializer.encode(image)
        encoded_proj = ee.serializer.encode(ee.Projection("EPSG:4326"))
        if region is not None:
            bounds = _safe_bounds(region)
        elif not focus:
            bounds = _LAST_VALID_BOUNDS
        elif isinstance(ee_obj, ee.FeatureCollection) and _LAST_VALID_BOUNDS is not None:
            bounds = _LAST_VALID_BOUNDS
        else:
            bounds = _safe_bounds(ee_obj)
        clean_legend = _clean_legend(legend)
        if not clean_legend and class_metadata:
            clean_legend = {{item["label"]: item["color"] for item in class_metadata if item.get("color")}}
        _SANDBOX_DATA["layers"].append({{
            "title": str(title),
            "image": encoded_image,
            "projection": encoded_proj,
            "visualization": visualization,
            "bands": bands,
            "bounds": bounds,
            "focus": bool(focus) and bounds is not None,
            "legend": clean_legend,
            "asset_type": asset_type,
            "layer_kind": layer_kind,
            "vector_collection": vector_collection,
            "vector_style": vector_style,
            "vector_geom_type": vector_geom_type,
            "class_metadata": class_metadata,
        }})
    except Exception as exc:
        _SANDBOX_DATA["warnings"].append(f"emit_layer({{title!r}}) skipped: {{type(exc).__name__}}: {{exc}}")

_SANDBOX_GLOBALS = {{
    "ee": ee,
    "WORKSPACE_ASSETS": WORKSPACE_ASSETS,
    "load_asset": load_asset,
    "emit_table": emit_table,
    "emit_layer": emit_layer,
    "emit_answer": emit_answer,
    "request_clarification": request_clarification,
}}
runpy.run_path({str(user_script_path)!r}, init_globals=_SANDBOX_GLOBALS, run_name="__main__")
"""


def run_ee_subprocess(
    clean_code: str,
    *,
    project_id: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    asset_context: list[dict[str, Any]] | None = None,
    asset_inputs: dict[str, dict[str, Any]] | None = None,
) -> SandboxRunResult:
    """Executes Earth Engine Python code in an isolated subprocess with env whitelist and hard timeout."""
    auth_headers = scoped_tile_headers()
    bearer_token = None
    if auth_headers and auth_headers.get("Authorization", "").startswith("Bearer "):
        bearer_token = auth_headers["Authorization"].removeprefix("Bearer ").strip()

    with tempfile.TemporaryDirectory(prefix="gee_sandbox_") as tmpdir:
        tmp_path = Path(tmpdir)
        out_json = tmp_path / "sandbox_output.json"
        inputs_json = tmp_path / "sandbox_inputs.json"
        user_script = tmp_path / "user_script.py"
        runner_script = tmp_path / "_runner.py"
        assets_json = json.dumps(asset_context or [], ensure_ascii=False)

        inputs_json.write_text(json.dumps(asset_inputs or {}, ensure_ascii=False), encoding="utf-8")
        user_script.write_text(clean_code + "\n", encoding="utf-8")
        runner_script.write_text(
            _build_runner_source(
                user_script_path=user_script,
                out_json_path=out_json,
                inputs_json_path=inputs_json,
                project_id=project_id,
                use_bearer_token=bool(bearer_token),
                assets_json=assets_json,
            ),
            encoding="utf-8",
        )

        env = _build_sandbox_env(bearer_token)
        started = perf_counter()
        try:
            proc = subprocess.run(
                [sys.executable, str(runner_script)],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                env=env,
            )
            elapsed = round(perf_counter() - started, 3)
            payload = json.loads(out_json.read_text(encoding="utf-8")) if out_json.exists() else {}
            early_stop = payload.get("early_stop") if isinstance(payload.get("early_stop"), dict) else None
            raw_outcome = payload.get("outcome")
            if early_stop and early_stop.get("outcome") in {"needs_input", "no_data", "unsupported"}:
                outcome: SandboxOutcome = early_stop["outcome"]
            elif proc.returncode != 0:
                outcome = "execution_error"
            elif raw_outcome in {"completed", "needs_input", "no_data", "unsupported", "execution_error"}:
                outcome = raw_outcome
            else:
                outcome = "completed"
            return SandboxRunResult(
                stdout=(proc.stdout or "").strip(),
                stderr=(proc.stderr or "").strip(),
                returncode=proc.returncode,
                seconds=elapsed,
                timed_out=False,
                schema_version=int(payload.get("schema_version") or SIDECAR_SCHEMA_VERSION),
                outcome=outcome,
                early_stop=early_stop,
                tables=payload.get("tables") or [],
                layers=payload.get("layers") or [],
                warnings=payload.get("warnings") or [],
                import_ee_seconds=float(payload.get("import_ee_seconds") or 0.0),
                ee_init_seconds=float(payload.get("ee_init_seconds") or 0.0),
                bounds_seconds=float(payload.get("bounds_seconds") or 0.0),
                answer=payload.get("answer"),
                answer_unit=payload.get("answer_unit"),
                answer_label=payload.get("answer_label"),
            )
        except subprocess.TimeoutExpired:
            return SandboxRunResult(
                stdout="",
                stderr=f"Timeout after {timeout_seconds}s",
                returncode=-1,
                seconds=round(perf_counter() - started, 3),
                timed_out=True,
                outcome="execution_error",
            )


_CSS_NAMED_COLORS = {
    "red", "green", "blue", "yellow", "orange", "purple", "cyan", "magenta",
    "white", "black", "gray", "grey", "brown", "pink", "teal", "navy",
    "lime", "olive", "maroon", "aqua", "silver", "gold", "coral", "crimson",
    "indigo", "violet", "turquoise", "tan", "beige", "khaki", "salmon",
}
_HEX_COLOR_RE = re.compile(r"^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_FUNC_COLOR_RE = re.compile(r"^(?:rgba?|hsla?)\([^)]+\)$", re.IGNORECASE)
_LEGEND_META_KEYS = {"title", "unit", "label", "name", "type", "items", "entries"}


def sanitize_legend(raw_legend: Any) -> dict[str, str]:
    """Filters out malformed or metadata-only legend keys (e.g. literal `title`) and normalizes colors."""
    if not isinstance(raw_legend, dict):
        return {}
    source: dict[str, Any] = raw_legend
    for nested_key in ("items", "entries", "classes", "legend"):
        if isinstance(raw_legend.get(nested_key), dict):
            source = raw_legend[nested_key]
            break
    cleaned: dict[str, str] = {}
    for k, v in source.items():
        key = str(k).strip()
        if not key or key.lower() in _LEGEND_META_KEYS or not isinstance(v, str):
            continue
        val = v.strip()
        if not val:
            continue
        if _HEX_COLOR_RE.fullmatch(val):
            cleaned[key] = val if val.startswith("#") else f"#{val}"
        elif _FUNC_COLOR_RE.fullmatch(val) or val.lower() in _CSS_NAMED_COLORS:
            cleaned[key] = val
    return cleaned


def _derive_legend(explicit_legend: dict[str, str], visualization: dict[str, Any], bands: list[str]) -> dict[str, str]:
    clean = sanitize_legend(explicit_legend)
    if clean:
        return clean
    palette = visualization.get("palette")
    if isinstance(palette, list) and len(palette) >= 2 and len(bands) <= 1:
        raw_min, raw_max = visualization.get("min"), visualization.get("max")
        low = raw_min[0] if isinstance(raw_min, list) and raw_min else raw_min
        high = raw_max[0] if isinstance(raw_max, list) and raw_max else raw_max
        if isinstance(low, (int, float)) and isinstance(high, (int, float)):
            result: dict[str, str] = {}
            for i, color in enumerate(palette):
                c = str(color).strip()
                if _HEX_COLOR_RE.fullmatch(c) and not c.startswith("#"):
                    c = f"#{c}"
                result[f"{low + (high - low) * i / (len(palette) - 1):.6g}"] = c
            return result
    return {}


def _publish_sandbox_layers(ctx: RunContext, layers: list[dict[str, Any]]) -> list[str]:
    """Saves serialized sandbox layers into WorkbenchStore and attaches TaskLayers to the run."""
    warnings: list[str] = []
    for index, raw in enumerate(layers[:MAX_EMITTED_LAYERS], start=1):
        try:
            image_dict = raw.get("image")
            proj_dict = raw.get("projection")
            if not isinstance(image_dict, dict) or not isinstance(proj_dict, dict):
                warnings.append(f"Layer #{index} skipped: missing serialized image or projection.")
                continue
            artifact_id = f"sandbox_layer_{index}"
            title = str(raw.get("title") or f"沙箱图层 {index}")
            asset_type = "FeatureCollection" if raw.get("asset_type") == "FeatureCollection" else "Image"
            raw_bands = raw.get("bands")
            if asset_type == "FeatureCollection":
                bands: list[str] = []
                layer_kind: Literal["raster_singleband", "raster_multiband", "vector"] = "vector"
            else:
                bands = [str(b) for b in raw_bands if str(b).strip()] if isinstance(raw_bands, list) else []
                raw_lk = raw.get("layer_kind")
                if raw_lk in {"raster_singleband", "raster_multiband", "vector"}:
                    layer_kind = raw_lk
                else:
                    layer_kind = "raster_multiband" if len(bands) >= 3 else "raster_singleband"
            vis = dict(raw.get("visualization")) if isinstance(raw.get("visualization"), dict) else {}
            vector_collection = raw.get("vector_collection") if isinstance(raw.get("vector_collection"), dict) else None
            vector_style = raw.get("vector_style") if isinstance(raw.get("vector_style"), dict) else None
            raw_vgt = raw.get("vector_geom_type")
            vector_geom_type = raw_vgt if raw_vgt in {"point", "line", "polygon", "mixed"} else ("mixed" if asset_type == "FeatureCollection" else None)
            class_metadata = [item for item in (raw.get("class_metadata") or []) if isinstance(item, dict) and "value" in item]
            classes = [int(item["value"]) for item in class_metadata if isinstance(item.get("value"), (int, float))]
            raw_bounds = raw.get("bounds")
            bounds: tuple[float, float, float, float] | None = None
            if isinstance(raw_bounds, list) and len(raw_bounds) == 4:
                bounds = tuple(float(v) for v in raw_bounds)  # type: ignore[assignment]
            focus = bool(raw.get("focus")) and bounds is not None
            explicit_legend = sanitize_legend(raw.get("legend"))
            legend = _derive_legend(explicit_legend, vis, bands) if asset_type == "Image" else explicit_legend

            artifact = RasterArtifact(
                id=artifact_id,
                title=title,
                dataset="Google Earth Engine (Python Sandbox)",
                bands=bands,
                regions=[],
                parts=[RasterPartRecord(label="sandbox", image=image_dict)],
                projection=proj_dict,
                visualization=vis,
                classes=classes,
                class_metadata=class_metadata,
                asset_type=asset_type,
                vector_geom_type=vector_geom_type,
                vector_collection=vector_collection,
                vector_style=vector_style,
                bounds=bounds,
            )
            ctx.store.save_raster(ctx.run.id, artifact)
            route = f"/api/workbench/runs/{ctx.run.id}/rasters/{artifact_id}"
            metadata: dict[str, Any] = {
                "dataset": artifact.dataset,
                "bands": bands,
                "periods": ["sandbox"],
                "visualization": vis,
                "layer_kind": layer_kind,
                "asset_type": asset_type,
            }
            if classes:
                metadata["categorical"] = True
            if vector_style:
                metadata["vector_style"] = vector_style
            if vector_geom_type:
                metadata["vector_geom_type"] = vector_geom_type
            if bounds is not None:
                metadata["bounds"] = bounds
            ctx.run.layers.append(
                TaskLayer(
                    kind="raster",
                    layer_kind=layer_kind,
                    asset_type=asset_type,
                    title=title,
                    url=route,
                    legend=legend,
                    bounds=bounds,
                    focus=focus,
                    metadata=metadata,
                )
            )
        except Exception as exc:
            warnings.append(f"Layer #{index} publish skipped: {type(exc).__name__}: {exc}")
    return warnings


def _build_execution_evidence(
    *,
    user_query: str,
    objective: str,
    asset_context: list[dict[str, Any]] | None,
    result: SandboxRunResult,
    published_layers: list[TaskLayer],
    warnings: list[str],
) -> dict[str, Any]:
    used_assets = [
        {
            "asset_id": item.get("asset_id"),
            "title": item.get("title"),
            "kind": item.get("kind"),
            "source": item.get("source"),
            **({"gee_id": item["gee_id"]} if item.get("gee_id") else {}),
            **({"bounds": item["bounds"]} if item.get("bounds") else {}),
        }
        for item in (asset_context or [])
    ]
    tables_preview = [
        {
            "title": tbl.get("title"),
            "headers": tbl.get("headers"),
            "row_count": len(tbl.get("rows") or []),
            "preview": (tbl.get("rows") or [])[:5],
            "sources": tbl.get("sources") or [],
        }
        for tbl in result.tables
    ]
    layers_summary = [
        {
            "title": layer.title,
            "visible": layer.visible,
            "focused": layer.focus,
            **({"bounds": list(layer.bounds)} if layer.bounds else {}),
        }
        for layer in published_layers
    ]
    return {
        "user_query": user_query,
        "objective": objective,
        "used_assets": used_assets,
        "outputs": {
            "stdout": result.stdout[:2000],
            "answer": result.answer,
            "answer_unit": result.answer_unit,
            "answer_label": result.answer_label,
            "tables": tables_preview,
            "layers": layers_summary,
        },
        "warnings": warnings,
    }


def _call_synthesis_llm(evidence: dict[str, Any], usage_observer=None) -> tuple[dict[str, Any], int | None]:
    key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("DS_API_KEY")
    if not key:
        raise WorkflowError("deepseek_key_missing", "请配置 DEEPSEEK_API_KEY 或 DS_API_KEY。", 503)
    model = os.getenv("WORKBENCH_SYNTHESIS_MODEL", DEFAULT_SYNTHESIS_MODEL).strip() or DEFAULT_SYNTHESIS_MODEL
    response = httpx.post(
        DEEPSEEK_ENDPOINT,
        headers={"Authorization": f"Bearer {key}"},
        timeout=30,
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": SYNTHESIS_SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(evidence, ensure_ascii=False, default=str)},
            ],
            "max_tokens": 2048,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        },
    )
    response.raise_for_status()
    data = response.json()
    usage = data.get("usage") or {}
    if usage_observer:
        usage_observer(usage)
    raw = (data["choices"][0]["message"].get("content") or "").strip()
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Synthesizer did not return a JSON object")
    return parsed, usage.get("total_tokens")


def synthesize_workbench_reply(
    ctx: RunContext,
    *,
    objective: str,
    asset_context: list[dict[str, Any]] | None,
    result: SandboxRunResult,
    published_layers: list[TaskLayer],
    warnings: list[str],
    fallback_reply: str,
) -> tuple[str, list[str]]:
    """Synthesizes a grounded collaborator reply and 1-2 executable follow-up chips (non-fatal fallback)."""
    evidence = _build_execution_evidence(
        user_query=ctx.run.message,
        objective=objective,
        asset_context=asset_context,
        result=result,
        published_layers=published_layers,
        warnings=warnings,
    )
    model = os.getenv("WORKBENCH_SYNTHESIS_MODEL", DEFAULT_SYNTHESIS_MODEL).strip() or DEFAULT_SYNTHESIS_MODEL
    step, timer = ctx.start_step("整理分析结论与地图引导")
    step.parameters["model"] = model
    started = perf_counter()
    ctx.run.model_calls += 1
    try:
        parsed, tokens = _call_synthesis_llm(evidence, ctx.record_model_usage)
        if tokens is not None:
            ctx.run.total_tokens = (ctx.run.total_tokens or 0) + tokens
        reply = str(parsed.get("reply") or "").strip()
        raw_steps = parsed.get("suggested_next_steps")
        next_steps = [
            str(item).strip()
            for item in (raw_steps if isinstance(raw_steps, list) else [])
            if str(item).strip()
        ][:2]
        if not reply:
            raise ValueError("Synthesizer returned empty reply")
        ctx.finish_step(step, timer)
        return reply, next_steps
    except Exception as exc:
        _log_sandbox_event(
            "WARNING",
            run_id=ctx.run.id,
            stage="synthesis_fallback",
            model=model,
            error=f"{type(exc).__name__}: {exc}",
        )
        ctx.finish_step(step, timer, WorkflowError("synthesis_fallback", f"回复合成降级：{type(exc).__name__}"))
        return fallback_reply, []
    finally:
        ctx.run.model_seconds = round((ctx.run.model_seconds or 0) + perf_counter() - started, 3)


def _finalize_early_stop(
    ctx: RunContext,
    *,
    outcome: str,
    message: str,
    objective: str,
    asset_context: list[dict[str, Any]] | None,
    active_mode: Literal["workbench", "eval"],
    warnings: list[str] | None = None,
) -> str:
    """Host decision layer mapping sandbox early-stop semantic outcomes to outer run states."""
    if outcome == "needs_input":
        ctx.run.status = "needs_input"
        ctx.run.suggested_next_steps = []
        return message
    if active_mode == "eval":
        return message
    synthetic_result = SandboxRunResult(
        stdout=message,
        stderr="",
        returncode=0,
        seconds=0.0,
        outcome=outcome,  # type: ignore[arg-type]
        early_stop={"outcome": outcome, "message": message},
    )
    reply, next_steps = synthesize_workbench_reply(
        ctx,
        objective=objective,
        asset_context=asset_context,
        result=synthetic_result,
        published_layers=ctx.run.layers,
        warnings=warnings or [],
        fallback_reply=message,
    )
    ctx.run.suggested_next_steps = next_steps
    return reply


def execute_code_sandbox(
    ctx: RunContext,
    request: CodeSandboxRequest,
    asset_context: list[dict[str, Any]] | None = None,
    *,
    asset_inputs: dict[str, dict[str, Any]] | None = None,
    parents: list[WorkbenchRun] | None = None,
    mode: Literal["workbench", "eval"] | None = None,
    model_resolver: Callable[[int], SandboxModelConfig] | None = None,
) -> str:
    """Runs the Execution -> Verification -> Recovery loop and stores structured results on WorkbenchRun."""
    if not sandbox_enabled():
        raise WorkflowError("sandbox_disabled", "当前环境未启用 Python 代码沙箱执行器。", 403)

    project_id = current_project()
    if not project_id:
        raise WorkflowError("gee_project_missing", "请先配置 Earth Engine Cloud Project (GEE_PROJECT_ID)。", 503)

    active_mode = mode or sandbox_mode()
    resolver = model_resolver or resolve_model_for_attempt
    timeout_seconds = int(os.getenv("WORKBENCH_SANDBOX_TIMEOUT", str(DEFAULT_TIMEOUT_SECONDS)))
    system_prompt = SANDBOX_EVAL_SYSTEM_PROMPT if active_mode == "eval" else SANDBOX_SYSTEM_PROMPT

    user_prompt, _ = build_sandbox_context(ctx.run.message, asset_context, parents)

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    last_issues: list[str] = []
    consecutive_missing_asset = 0

    for attempt in range(1, MAX_RECOVERY_ATTEMPTS + 1):
        model_cfg = resolver(attempt)
        llm_meta: dict[str, Any] = {}
        gen_title = "生成 Earth Engine 分析代码" if attempt == 1 else f"修正分析代码（第 {attempt} 轮）"
        started = perf_counter()
        ctx.run.model_calls += 1
        try:
            gen_step, gen_timer = ctx.start_step(gen_title)
            gen_step.parameters["model"] = model_cfg.model
            try:
                raw_reply, tokens = _call_code_llm(messages, ctx.record_model_usage, model_config=model_cfg, meta=llm_meta)
                if tokens is not None:
                    ctx.run.total_tokens = (ctx.run.total_tokens or 0) + tokens
                if llm_meta.get("finish_reason"):
                    gen_step.parameters["finish_reason"] = llm_meta["finish_reason"]
            except Exception as exc:
                ctx.finish_step(gen_step, gen_timer, exc)
                raise
            ctx.finish_step(gen_step, gen_timer)
        finally:
            ctx.run.model_seconds = round((ctx.run.model_seconds or 0) + perf_counter() - started, 3)

        # Channel A: pre-code structured early-stop (needs_input / unsupported / no_data)
        pre_stop = parse_early_stop_reply(raw_reply) if active_mode != "eval" else None
        if pre_stop is not None:
            _log_sandbox_event(
                "INFO",
                run_id=ctx.run.id,
                attempt=attempt,
                stage="early_stop",
                outcome=pre_stop["outcome"],
                model=model_cfg.model,
                message=pre_stop["message"][:500],
            )
            return _finalize_early_stop(
                ctx,
                outcome=pre_stop["outcome"],
                message=pre_stop["message"],
                objective=request.objective,
                asset_context=asset_context,
                active_mode=active_mode,
            )

        raw_code = extract_python_code(raw_reply)
        clean_code = clean_ee_code(raw_code)

        if not clean_code and llm_meta.get("finish_reason") == "length":
            static_issues = [
                f"Model exhausted max_tokens={model_cfg.max_tokens} during thinking before outputting Python code; keep reasoning concise and output the ```python``` block directly."
            ]
        else:
            static_issues = static_verify_code(clean_code)
        if static_issues:
            last_issues = static_issues
            _log_sandbox_event(
                "WARNING",
                run_id=ctx.run.id,
                attempt=attempt,
                stage="static_failed",
                model=model_cfg.model,
                finish_reason=llm_meta.get("finish_reason"),
                issues=static_issues,
                code=clean_code[:4000],
            )
            step, timer = ctx.start_step(f"静态预检未通过（第 {attempt} 轮）")
            step.parameters["issues"] = static_issues
            ctx.finish_step(step, timer, WorkflowError("sandbox_static_check", "；".join(static_issues)))
            if attempt < MAX_RECOVERY_ATTEMPTS:
                if clean_code:
                    messages.append({"role": "assistant", "content": f"```python\n{clean_code}\n```"})
                messages.append({
                    "role": "user",
                    "content": "The code failed static verification:\n- "
                    + "\n- ".join(static_issues)
                    + "\nFix these issues and return only the corrected ```python``` code block.",
                })
                continue
            raise WorkflowError("sandbox_failed", "代码未通过静态预检：" + "；".join(static_issues))

        exec_step, exec_timer = ctx.start_step(f"在沙箱中执行 Earth Engine 代码（第 {attempt} 轮）")
        result = run_ee_subprocess(
            clean_code,
            project_id=project_id,
            timeout_seconds=timeout_seconds,
            asset_context=asset_context,
            asset_inputs=asset_inputs,
        )
        exec_step.parameters.update(
            attempt=attempt,
            model=model_cfg.model,
            returncode=result.returncode,
            execution_seconds=result.seconds,
            import_ee_seconds=result.import_ee_seconds,
            ee_init_seconds=result.ee_init_seconds,
            bounds_seconds=result.bounds_seconds,
            stdout_preview=result.stdout[:500],
            layer_count=len(result.layers),
            outcome=result.outcome,
        )
        if result.warnings:
            exec_step.parameters["warnings"] = result.warnings

        # Channel B: runtime graceful early-stop via request_clarification(question, reason=...)
        if result.early_stop is not None and result.outcome in {"needs_input", "no_data", "unsupported"}:
            stop_msg = str(result.early_stop.get("message") or "").strip() or "需要更多信息才能继续分析。"
            _log_sandbox_event(
                "INFO",
                run_id=ctx.run.id,
                attempt=attempt,
                stage="early_stop",
                outcome=result.outcome,
                model=model_cfg.model,
                seconds=result.seconds,
                message=stop_msg[:500],
                code=clean_code[:4000],
            )
            ctx.finish_step(exec_step, exec_timer)
            return _finalize_early_stop(
                ctx,
                outcome=result.outcome,
                message=stop_msg,
                objective=request.objective,
                asset_context=asset_context,
                active_mode=active_mode,
                warnings=result.warnings,
            )

        runtime_issues = runtime_verify_output(
            result,
            expected_output=request.expected_output,
            attempt=attempt,
            max_attempts=MAX_RECOVERY_ATTEMPTS,
            mode=active_mode,
        )
        if runtime_issues:
            last_issues = runtime_issues
            summary = _error_summary(runtime_issues[0], limit=400)
            exec_step.parameters["issues"] = runtime_issues
            _log_sandbox_event(
                "WARNING",
                run_id=ctx.run.id,
                attempt=attempt,
                stage="runtime_failed",
                outcome="execution_error",
                model=model_cfg.model,
                returncode=result.returncode,
                seconds=result.seconds,
                import_ee_seconds=result.import_ee_seconds,
                ee_init_seconds=result.ee_init_seconds,
                error_tail=runtime_issues[0][-1200:],
                warnings=result.warnings,
                code=clean_code[:4000],
            )
            ctx.finish_step(exec_step, exec_timer, WorkflowError("sandbox_runtime_error", summary))

            # Consecutive missing-asset circuit breaker (avoid burning attempt 3 guessing IDs)
            if _is_missing_asset_error(runtime_issues[0]):
                consecutive_missing_asset += 1
            else:
                consecutive_missing_asset = 0

            if active_mode != "eval" and consecutive_missing_asset >= 2:
                ctx.run.status = "needs_input"
                ctx.run.suggested_next_steps = []
                return "连续两轮未能找到所需的 Earth Engine 资产路径。请提供准确的完整 GEE Asset ID，或先在左侧资产栏添加并引用该资产后再继续。"

            if attempt < MAX_RECOVERY_ATTEMPTS:
                messages.append({"role": "assistant", "content": f"```python\n{clean_code}\n```"})
                messages.append({
                    "role": "user",
                    "content": "Execution failed or failed post-execution verification:\n"
                    + "\n".join(runtime_issues)
                    + "\nDiagnose the root cause and return only the corrected ```python``` code block.",
                })
                continue
            raise WorkflowError("sandbox_failed", f"沙箱代码经过 {MAX_RECOVERY_ATTEMPTS} 轮尝试仍未通过校验：{summary}")

        publish_warnings = _publish_sandbox_layers(ctx, result.layers)
        all_warnings = [*result.warnings, *publish_warnings]
        if all_warnings:
            exec_step.parameters["warnings"] = all_warnings

        # Record GEE asset lineage used in this successful turn (for subsequent turns' resolved_references)
        used_gee_ids = extract_gee_asset_ids(clean_code)
        if used_gee_ids:
            ctx.run.recent_gee_assets = used_gee_ids

        _log_sandbox_event(
            "INFO",
            run_id=ctx.run.id,
            attempt=attempt,
            stage="completed",
            outcome="completed",
            model=model_cfg.model,
            seconds=result.seconds,
            import_ee_seconds=result.import_ee_seconds,
            ee_init_seconds=result.ee_init_seconds,
            bounds_seconds=result.bounds_seconds,
            table_count=len(result.tables),
            layer_count=len(result.layers),
            recent_gee_assets=used_gee_ids,
            warnings=all_warnings,
            code=clean_code[:4000],
        )
        ctx.finish_step(exec_step, exec_timer)

        for tbl in result.tables:
            ctx.table(
                tbl.get("title") or "沙箱分析结果",
                tbl.get("headers") or ["结果"],
                tbl.get("rows") or [],
                tbl.get("sources") or ["Google Earth Engine (Python Sandbox)"],
            )

        primary = _primary_result(result, request.expected_output)
        ctx.run.primary_result = primary
        if active_mode == "eval":
            if not result.tables and primary is not None:
                ctx.table("沙箱计算结果", ["目标", "结果"], [[request.objective, primary.value]],
                          ["Google Earth Engine (Python Sandbox)"])
            return f"Answer: {primary.value}" if primary is not None else result.stdout

        if primary is not None:
            fallback_reply = f"{primary.label + '：' if primary.label else ''}{primary.value}"
            if primary.unit:
                fallback_reply += f" {primary.unit}"
        elif result.stdout:
            fallback_reply = result.stdout
        elif result.answer is not None:
            fallback_reply = str(result.answer)
        elif result.layers:
            titles = "、".join(layer.get("title") or "图层" for layer in result.layers)
            fallback_reply = f"已完成分析并在地图上加载：{titles}。"
        else:
            fallback_reply = "已完成分析。"

        synthesized_reply, next_steps = synthesize_workbench_reply(
            ctx,
            objective=request.objective,
            asset_context=asset_context,
            result=result,
            published_layers=ctx.run.layers,
            warnings=all_warnings,
            fallback_reply=fallback_reply,
        )
        ctx.run.suggested_next_steps = next_steps
        return synthesized_reply

    raise WorkflowError("sandbox_failed", "沙箱分析未完成：" + "；".join(last_issues))
