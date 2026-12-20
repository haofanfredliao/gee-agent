"""Local evaluation pipeline adapted from data/cbgb/cbgb_eval_pipeline.ipynb.

Uses this project's `.env` configuration (`GEE_PROJECT_ID`, `GEMINI_API_KEY`,
`DS_API_KEY` / `DEEPSEEK_API_KEY`, `ATLASCLOUD_API_KEY`, optional `OPENAI_API_KEY`,
`ANTHROPIC_API_KEY`, `POE_API_KEY`) and local CSV `data/cbgb/eval_set_2025_05_08.csv`
without Google Colab or `functionsmith` dependencies.

Examples:
    # Check which API keys and GEE project are ready
    .venv/bin/python evaluation/cbgb_eval_pipeline.py --check-keys

    # Quick demo (first 5 Easy questions + error correction + token summary)
    .venv/bin/python evaluation/cbgb_eval_pipeline.py --demo

    # Custom subset and models (including AtlasCloud models)
    .venv/bin/python evaluation/cbgb_eval_pipeline.py \
        --models gemini-4-neon,deepseek-flash,openai/gpt-6.2-sol,openai/gpt-6.3-astra-oai \
        --difficulty Easy --limit 3 --no-error-correction
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import copy
from dataclasses import asdict, dataclass
from datetime import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

from dotenv import load_dotenv
import ee
import httpx
from jinja2 import Template
from openai import OpenAI
import pandas as pd
import tenacity
from tqdm.asyncio import tqdm

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

DEFAULT_CSV = PROJECT_ROOT / "data" / "cbgb" / "eval_set_2025_05_08.csv"
DEFAULT_OUTPUT_ROOT = PROJECT_ROOT / "data" / "cbgb" / "runs"

ATLASCLOUD_BASE_URL = "https://api.atlascloud.ai/v1"

# Default models for this project's configured APIs.
# Note: Google AI Studio (GEMINI_API_KEY) only serves Google models (Gemini/Gemma).
# Models with provider prefix like `openai/...` route through AtlasCloud (ATLASCLOUD_API_KEY).
DEFAULT_DEMO_MODELS = [
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "deepseek-flash",
    "openai/gpt-6.2-sol",
    "openai/gpt-6.3-astra-oai",
]
DEFAULT_FULL_MODELS = [
    "gemini-4-neon",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-4-helium",
    "deepseek-v4-pro",
    "deepseek-flash",
    "openai/gpt-6.2-sol",
    "openai/gpt-6.3-astra-oai",
]

ERROR_CORRECTION_SUFFIX = "error_correction"

SYSTEM_INSTRUCTIONS = """
You are an expert Earth Engine developer. Write Earth Engine Python code to answer the following question. No extra explanation is needed. ONLY return the Earth Engine python code in a ```python section.

Call getInfo() when you need to get the value of the final computation.
The answer must be printed to stdout.

In cases where the answer is a number, print ONLY the number corresponding to
the answer, no other explanatory text.

For example, don't do this:
`print('here is my answer: ' + x)`

Just do:
`print(x)`

Output:
If a single number is requested, be sure to produce an answer that is a single number.
In that case, do not produce a list of numbers that contains the requested specific answer.
For example,if a single number is requested, “[1.0, 5.0, 2222.0,..., 0.356]” is not a proper answer.

Execution environment:
- Run in a headless Python environment with `ee` only. Do NOT import `geemap`, `folium`, or `ipyleaflet`, and do NOT call JavaScript `Map` methods (ignore any "Center the map" or map display instructions and only compute and print the requested value).
- Use current Earth Engine Python APIs (e.g., `ee.Classifier.libsvm` instead of deprecated `ee.Classifier.svm`).
- For large `reduceRegion` / `reduceRegions` calls, set `maxPixels=1e13` and use a valid `tileScale` between 1 and 16 (e.g., `tileScale=4`) to avoid timeouts.
"""

ERROR_CORRECTION_TEMPLATE = Template(
    """Here is the question:
{{ question }}

You previously wrote this code which had an error:
```python
{{ bad_code }}
```

This was the error:
{{ error_msg }}

Please try again and rewrite the code."""
)

CODE_BLOCK_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.IGNORECASE | re.DOTALL)


@dataclass
class ChallengeInfo:
    """Holds one CBGB challenge and the results from a single agent run."""

    id: str
    title: str
    question: str
    difficulty: str
    expected_answer: float
    code_execution_time: float | None = None
    total_attempts: int | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    raw_code: str = ""
    clean_code: str = ""
    raw_code_results: str = ""
    exception: str = ""
    final_answer: Any = None


def _env_key(*names: str) -> str | None:
    for name in names:
        val = os.getenv(name)
        if val and val.strip():
            return val.strip()
    return None


def get_gee_project_id() -> str:
    project_id = _env_key("GEE_PROJECT_ID", "EE_PROJECT_ID")
    if not project_id:
        raise RuntimeError("Missing GEE_PROJECT_ID (or EE_PROJECT_ID) in .env or environment.")
    return project_id


def initialize_gee(project_id: str | None = None) -> str:
    project = project_id or get_gee_project_id()
    ee.Initialize(project=project)
    return project


def _extract_usage(usage_obj: Any) -> dict[str, int]:
    if usage_obj is None:
        return {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0}
    if isinstance(usage_obj, dict):
        prompt = int(usage_obj.get("prompt_tokens") or usage_obj.get("input_tokens") or 0)
        completion = int(usage_obj.get("completion_tokens") or usage_obj.get("output_tokens") or 0)
        total = int(usage_obj.get("total_tokens") or (prompt + completion))
        details = usage_obj.get("completion_tokens_details") or {}
        reasoning = int(
            (details.get("reasoning_tokens") if isinstance(details, dict) else 0)
            or usage_obj.get("thoughts_token_count")
            or 0
        )
        if reasoning == 0 and total > prompt + completion:
            reasoning = total - prompt - completion
        return {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "reasoning_tokens": reasoning,
            "total_tokens": total,
        }
    prompt = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage_obj, "completion_tokens", 0) or 0)
    total = int(getattr(usage_obj, "total_tokens", 0) or (prompt + completion))
    details = getattr(usage_obj, "completion_tokens_details", None)
    reasoning = int(
        (getattr(details, "reasoning_tokens", 0) if details is not None else 0)
        or getattr(usage_obj, "thoughts_token_count", 0)
        or 0
    )
    if reasoning == 0 and total > prompt + completion:
        reasoning = total - prompt - completion
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
    }


class LLMClient:
    """Unified chat interface routing models to this project's configured API keys."""

    def __init__(self, model_name: str, system_instruction: str = ""):
        self.model_name = model_name
        self.system_instruction = system_instruction
        self.provider, self.api_model, self.base_url, self.api_key = self._resolve(model_name)

    @staticmethod
    def _resolve(model_name: str) -> tuple[str, str, str | None, str]:
        lower = model_name.lower()
        if lower.startswith("atlas:") or "/" in model_name:
            key = _env_key("ATLASCLOUD_API_KEY")
            if not key:
                raise RuntimeError(f"Model {model_name} requires ATLASCLOUD_API_KEY in .env.")
            api_model = model_name.split(":", 1)[1] if lower.startswith("atlas:") else model_name
            return "atlascloud", api_model, ATLASCLOUD_BASE_URL, key

        if lower.startswith("poe:"):
            key = _env_key("POE_API_KEY")
            if not key:
                raise RuntimeError(f"Model {model_name} requires POE_API_KEY in .env.")
            return "poe", model_name.split(":", 1)[1], "https://api.poe.com/v1", key

        if "gemini" in lower or "gemma" in lower:
            key = _env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")
            if not key:
                raise RuntimeError(f"Model {model_name} requires GEMINI_API_KEY in .env.")
            return (
                "gemini",
                model_name,
                "https://generativelanguage.googleapis.com/v1beta/openai/",
                key,
            )

        if "deepseek" in lower:
            key = _env_key("DS_API_KEY", "DEEPSEEK_API_KEY")
            if not key:
                raise RuntimeError(f"Model {model_name} requires DS_API_KEY or DEEPSEEK_API_KEY in .env.")
            return "deepseek", model_name, "https://api.deepseek.com", key

        if "claude" in lower:
            anthropic_key = _env_key("ANTHROPIC_API_KEY")
            if anthropic_key:
                return "anthropic", model_name, "https://api.anthropic.com/v1/messages", anthropic_key
            poe_key = _env_key("POE_API_KEY")
            if poe_key:
                return "poe", model_name, "https://api.poe.com/v1", poe_key
            raise RuntimeError(
                f"Model {model_name} requires ANTHROPIC_API_KEY (or subscribed POE_API_KEY). "
                "Google AI Studio GEMINI_API_KEY does not serve Claude models."
            )

        openai_key = _env_key("OPENAI_API_KEY")
        if not openai_key:
            raise RuntimeError(f"Model {model_name} requires OPENAI_API_KEY in .env.")
        return "openai", model_name, None, openai_key

    def chat(self, prompt: str) -> tuple[str, dict[str, int]]:
        if self.provider == "anthropic":
            response = httpx.post(
                self.base_url,
                headers={
                    "x-api-key": self.api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self.api_model,
                    "max_tokens": 4096,
                    "system": self.system_instruction,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=120,
            )
            response.raise_for_status()
            data = response.json()
            blocks = [b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"]
            return "\n".join(blocks), _extract_usage(data.get("usage"))

        client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=180.0)
        messages = []
        if self.system_instruction.strip():
            messages.append({"role": "system", "content": self.system_instruction})
        messages.append({"role": "user", "content": prompt})
        kwargs: dict[str, Any] = {"model": self.api_model, "messages": messages}
        if self.provider == "atlascloud":
            kwargs["max_tokens"] = 65536
            kwargs["temperature"] = 1
        completion = client.chat.completions.create(**kwargs)
        content = completion.choices[0].message.content or ""
        return content, _extract_usage(getattr(completion, "usage", None))


def extract_python_code(text: str) -> str:
    """Extracts Python code blocks from an LLM response (replaces functionsmith.code_parser)."""
    matches = CODE_BLOCK_RE.findall(text or "")
    if matches:
        return "\n\n".join(block.strip() for block in matches if block.strip())
    return (text or "").strip()


def clean_up_ee_code(code: str) -> str:
    """Removes redundant ee imports/auth/init statements and prepends a single import ee."""
    regex_patterns_to_remove = [
        r"^(\s*).*import ee.*$",
        r"^(\s*).*ee\.Authenticate\(.*\).*$",
        r"^(\s*).*ee\.Initialize\(.*\).*$",
    ]
    for pattern in regex_patterns_to_remove:
        code = re.sub(pattern, r"\1pass", code, flags=re.MULTILINE)
    code = code.replace("import ee", "").replace("```Python", "").replace("```python", "").replace("```", "")
    return "import ee\n" + code.strip()


def execute_ee_code_subprocess(clean_code: str, project_id: str, timeout_seconds: int) -> tuple[str, str]:
    """Runs generated EE Python code in an isolated subprocess with hard timeout enforcement."""
    preamble = f"import ee\nee.Initialize(project={project_id!r})\n"
    script_body = preamble + clean_code + "\n"
    env = {**os.environ, "WORKBENCH_AUTH_MODE": "local"}

    with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tmp:
        tmp.write(script_body)
        script_path = tmp.name

    try:
        proc = subprocess.run(
            [sys.executable, script_path],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode != 0:
            err_msg = stderr or stdout or f"Process exited with code {proc.returncode}"
            return f"Exception: {err_msg}", err_msg
        return stdout, ""
    except subprocess.TimeoutExpired:
        msg = f"Exception: EE CODE TIMEOUT ({timeout_seconds}s)."
        return msg, msg
    finally:
        try:
            os.unlink(script_path)
        except OSError:
            pass


def extract_all_numbers(text: str, timeout_seconds: int) -> list[Any]:
    """Extracts and rounds all numerical values from stdout (same logic as original notebook)."""
    if not text.startswith("Exception"):
        matches = re.findall(r"-?\d*\.?\d+", text)
        return [round(float(m), 3) for m in matches if m not in {"", "-", ".", "-."}]
    if "TIMEOUT" in text:
        return [f"EE CODE TIMEOUT - {timeout_seconds} seconds."]
    return []


def check_answer_within_nsf(agent_answer_str: Any, expected_answer: float, nsf: int = 2) -> bool:
    """Checks whether any extracted answer matches expected_answer to `nsf` significant figures."""
    try:
        answers = agent_answer_str if isinstance(agent_answer_str, list) else ast.literal_eval(str(agent_answer_str))
        if not isinstance(answers, list) or not answers:
            return False
    except (ValueError, SyntaxError):
        return False

    def round_to_nsf(n: float) -> float:
        if n == 0:
            return 0
        return round(n, nsf - int(math.floor(math.log10(abs(n)))) - 1)

    return any(
        round_to_nsf(float(ans)) == round_to_nsf(float(expected_answer))
        for ans in answers
        if isinstance(ans, (int, float))
    )


def simplify_df(full_results_df: pd.DataFrame) -> pd.DataFrame:
    """Removes verbose code/stdout columns for a compact answer table."""
    drop_suffixes = [
        "question",
        "_raw_code",
        "_raw_code_results",
        "_clean_code",
        "_code_execution_time",
        "_total_attempts",
        "_prompt_tokens",
        "_completion_tokens",
        "_reasoning_tokens",
        "_total_tokens",
        "exception",
        "solution_script",
    ]
    cols_to_drop = [col for col in full_results_df.columns if any(col.endswith(s) for s in drop_suffixes)]
    simple = full_results_df.drop(columns=cols_to_drop)
    common_cols = ["id", "title", "difficulty", "expected_answer"]
    other_cols = sorted(col for col in simple.columns if col not in common_cols)
    return simple.reindex(columns=common_cols + other_cols)


def merge_df_dict(df_dict: dict[str, pd.DataFrame]) -> pd.DataFrame:
    common_cols = ["id", "title", "question", "difficulty", "expected_answer"]
    custom_cols = [
        "raw_code",
        "clean_code",
        "raw_code_results",
        "final_answer",
        "code_execution_time",
        "total_attempts",
        "prompt_tokens",
        "completion_tokens",
        "reasoning_tokens",
        "total_tokens",
        "exception",
    ]
    keys = list(df_dict.keys())
    result_df = df_dict[keys[0]].copy()
    result_df.rename(columns={col: f"{keys[0]}_{col}" for col in custom_cols}, inplace=True)
    for key in keys[1:]:
        temp_df = df_dict[key].copy()
        if "solution_script" in temp_df.columns:
            temp_df.drop(columns=["solution_script"], inplace=True)
        temp_df.rename(columns={col: f"{key}_{col}" for col in custom_cols}, inplace=True)
        result_df = pd.merge(result_df, temp_df, on=common_cols, how="outer")
    return result_df


def build_summary(simple_df: pd.DataFrame, nsf: int = 2) -> pd.DataFrame:
    agent_cols = [col for col in simple_df.columns if col.endswith("_final_answer")]
    results_df = simple_df.copy()
    for col in agent_cols:
        results_df[f"{col}_correct"] = simple_df.apply(
            lambda row: check_answer_within_nsf(row[col], row["expected_answer"], nsf=nsf),
            axis=1,
        )
    correct_cols = [f"{col}_correct" for col in agent_cols]
    summary = results_df.groupby("difficulty")[correct_cols].sum().astype(int)
    difficulty_counts = results_df["difficulty"].value_counts().rename("total_questions")
    final_summary = summary.join(difficulty_counts)
    final_summary.columns = final_summary.columns.str.replace("_final_answer_correct", "", regex=False)
    final_summary.columns = final_summary.columns.str.replace(ERROR_CORRECTION_SUFFIX, "ec", regex=False)
    return final_summary


def build_token_summary(full_results_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregates prompt, completion, reasoning, and total tokens per agent."""
    agents = sorted(
        col.removesuffix("_total_tokens")
        for col in full_results_df.columns
        if col.endswith("_total_tokens")
    )
    rows = []
    for agent in agents:
        prompt_sum = int(full_results_df[f"{agent}_prompt_tokens"].fillna(0).sum())
        completion_sum = int(full_results_df[f"{agent}_completion_tokens"].fillna(0).sum())
        reasoning_sum = int(full_results_df[f"{agent}_reasoning_tokens"].fillna(0).sum())
        total_sum = int(full_results_df[f"{agent}_total_tokens"].fillna(0).sum())
        attempts_sum = int(full_results_df[f"{agent}_total_attempts"].fillna(0).sum())
        n_questions = max(len(full_results_df), 1)
        rows.append(
            {
                "agent": agent,
                "questions": len(full_results_df),
                "total_attempts": attempts_sum,
                "prompt_tokens": prompt_sum,
                "completion_tokens": completion_sum,
                "reasoning_tokens": reasoning_sum,
                "total_tokens": total_sum,
                "avg_tokens_per_question": round(total_sum / n_questions, 1),
            }
        )
    return pd.DataFrame(rows)


class CodeGenAgent:
    """Generates and executes Earth Engine Python code to answer CBGB challenges."""

    def __init__(
        self,
        agent_name: str,
        model_name: str,
        project_id: str,
        output_dir: Path,
        system_instructions: str = SYSTEM_INSTRUCTIONS,
        max_retries: int = 3,
    ):
        self.agent_name = agent_name
        self.model_name = model_name
        self.project_id = project_id
        self.output_dir = output_dir
        self.system_instructions = system_instructions
        self.max_retries = max_retries

    async def answer_question(
        self,
        original_challenge: ChallengeInfo,
        timeout_seconds: int,
        use_cache: bool,
        llm_semaphore: asyncio.Semaphore,
        gee_semaphore: asyncio.Semaphore,
    ) -> ChallengeInfo:
        safe_agent = self.agent_name.replace("/", "_").replace(":", "_")
        cache_path = self.output_dir / safe_agent / f"{original_challenge.id}.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)

        if use_cache and cache_path.exists():
            return ChallengeInfo(**json.loads(cache_path.read_text(encoding="utf-8")))

        challenge = copy.deepcopy(original_challenge)
        if not str(challenge.question).strip():
            challenge.final_answer = ["MISSING QUESTION"]
            return challenge

        max_attempts = self.max_retries if self.agent_name.endswith(ERROR_CORRECTION_SUFFIX) else 1
        challenge.total_attempts = 0

        while challenge.total_attempts < max_attempts:
            challenge.total_attempts += 1
            try:
                async with llm_semaphore:
                    code_text, usage = await self.generate_code(challenge)
                challenge.prompt_tokens += usage["prompt_tokens"]
                challenge.completion_tokens += usage["completion_tokens"]
                challenge.reasoning_tokens += usage["reasoning_tokens"]
                challenge.total_tokens += usage["total_tokens"]
            except Exception as exc:
                challenge.raw_code_results = f"Exception: LLM call failed: {exc}"
                challenge.exception = str(exc)
                challenge.final_answer = []
                break

            challenge.raw_code = extract_python_code(code_text)
            challenge.clean_code = clean_up_ee_code(challenge.raw_code)

            if not challenge.clean_code.strip():
                challenge.raw_code_results = "Exception: Empty code returned by LLM."
                challenge.exception = challenge.raw_code_results
                challenge.final_answer = ["NO CODE TO RUN"]
                continue

            async with gee_semaphore:
                start = time.perf_counter()
                raw_results, err_text = await asyncio.to_thread(
                    execute_ee_code_subprocess,
                    challenge.clean_code,
                    self.project_id,
                    timeout_seconds,
                )
                challenge.code_execution_time = round(time.perf_counter() - start, 3)
            challenge.raw_code_results = raw_results
            challenge.exception = err_text
            challenge.final_answer = extract_all_numbers(raw_results, timeout_seconds)

            if not challenge.raw_code_results.startswith("Exception"):
                break

        cache_path.write_text(json.dumps(asdict(challenge), ensure_ascii=False, indent=2), encoding="utf-8")
        return challenge

    @tenacity.retry(stop=tenacity.stop_after_attempt(3), wait=tenacity.wait_fixed(1), reraise=True)
    async def generate_code(self, challenge: ChallengeInfo) -> tuple[str, dict[str, int]]:
        llm = LLMClient(self.model_name, self.system_instructions)
        prompt = challenge.question
        if challenge.raw_code_results.startswith("Exception") and challenge.raw_code:
            prompt = ERROR_CORRECTION_TEMPLATE.render(
                question=challenge.question,
                bad_code=challenge.raw_code,
                error_msg=challenge.raw_code_results,
            )
        return await asyncio.to_thread(llm.chat, prompt)


async def run_all_agents(
    agents: dict[str, CodeGenAgent],
    challenges: list[ChallengeInfo],
    timeout_seconds: int,
    use_cache: bool,
    concurrency: int,
    gee_concurrency: int = 6,
) -> pd.DataFrame:
    """Runs distinct API providers in parallel with per-provider LLM and shared GEE semaphores."""
    provider_groups: dict[str, list[tuple[str, CodeGenAgent]]] = {}
    for agent_name, agent in agents.items():
        provider = LLMClient._resolve(agent.model_name)[0]
        provider_groups.setdefault(provider, []).append((agent_name, agent))

    provider_sems = {provider: asyncio.Semaphore(concurrency) for provider in provider_groups}
    gee_sem = asyncio.Semaphore(gee_concurrency)
    results_by_agent: dict[str, pd.DataFrame] = {}

    async def _run_provider(provider: str, group: list[tuple[str, CodeGenAgent]], pos: int) -> None:
        llm_sem = provider_sems[provider]
        total_jobs = len(group) * len(challenges)
        pbar = tqdm(total=total_jobs, desc=f"[{provider}]", position=pos, leave=True)

        async def _run_one(agent_name: str, agent: CodeGenAgent, c: ChallengeInfo) -> tuple[str, ChallengeInfo]:
            res = await agent.answer_question(
                c,
                timeout_seconds=timeout_seconds,
                use_cache=use_cache,
                llm_semaphore=llm_sem,
                gee_semaphore=gee_sem,
            )
            pbar.update(1)
            return agent_name, res

        try:
            pairs = await asyncio.gather(
                *[_run_one(agent_name, agent, c) for agent_name, agent in group for c in challenges]
            )
        finally:
            pbar.close()

        grouped_res: dict[str, list[ChallengeInfo]] = {name: [] for name, _ in group}
        for agent_name, res in pairs:
            grouped_res[agent_name].append(res)
        for agent_name, items in grouped_res.items():
            results_by_agent[agent_name] = pd.DataFrame([asdict(item) for item in items])

    await asyncio.gather(
        *[_run_provider(provider, group, idx) for idx, (provider, group) in enumerate(provider_groups.items())]
    )
    ordered = {name: results_by_agent[name] for name in agents}
    return merge_df_dict(ordered)


def check_environment() -> int:
    print("=== Checking Project Environment for CBGB Evaluation ===")
    ok = True
    try:
        project_id = initialize_gee()
        ee.Number(1).getInfo()
        print(f"[OK]   Earth Engine initialized (project={project_id})")
    except Exception as exc:
        print(f"[FAIL] Earth Engine: {exc}")
        ok = False

    probes = [
        ("Google AI Studio (GEMINI_API_KEY)", "gemini-4-hydrogen"),
        ("Google AI Studio (GEMINI_API_KEY)", "gemini-4-neon"),
        ("DeepSeek (DS_API_KEY)", "deepseek-flash"),
        ("DeepSeek (DS_API_KEY)", "deepseek-v4-pro"),
        ("AtlasCloud (ATLASCLOUD_API_KEY)", "openai/gpt-6.2-sol"),
        ("AtlasCloud (ATLASCLOUD_API_KEY)", "openai/gpt-6.3-astra-oai"),
    ]

    for label, model in probes:
        try:
            reply, usage = LLMClient(model).chat("Reply with OK.")
            print(
                f"[OK]   {label} -> {model}: {reply.strip()[:30]!r} "
                f"(in={usage['prompt_tokens']}, out={usage['completion_tokens']}, total={usage['total_tokens']})"
            )
        except Exception as exc:
            print(f"[WARN] {label} -> {model}: {str(exc)[:140]}")

    return 0 if ok else 1


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local CBGB benchmark evaluation pipeline.")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV, help="Path to CBGB eval CSV.")
    parser.add_argument(
        "--models",
        type=str,
        default=None,
        help="Comma-separated model list (e.g. gemini-4-neon,deepseek-flash,openai/gpt-6.2-sol).",
    )
    parser.add_argument("--demo", action="store_true", help="Run first 5 Easy questions with 60s timeout.")
    parser.add_argument("--difficulty", type=str, choices=["Easy", "Intermediate", "Difficult"], default=None)
    parser.add_argument("--ids", type=str, default=None, help="Comma-separated challenge IDs to run.")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of challenges.")
    parser.add_argument(
        "--error-correction",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Also run *_error_correction agents (default: True).",
    )
    parser.add_argument("--max-retries", type=int, default=3, help="Max attempts for error_correction agents.")
    parser.add_argument("--timeout", type=int, default=None, help="Per-execution EE timeout in seconds.")
    parser.add_argument("--concurrency", type=int, default=3, help="Max concurrent LLM calls per provider.")
    parser.add_argument("--gee-concurrency", type=int, default=6, help="Max concurrent Earth Engine executions across all providers.")
    parser.add_argument("--use-cache", action="store_true", help="Reuse cached per-challenge JSON answers.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory to store JSON answers and CSV summaries.",
    )
    parser.add_argument("--check-keys", action="store_true", help="Check GEE and LLM API key connectivity and exit.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.check_keys:
        return check_environment()

    project_id = initialize_gee()
    print(f"Earth Engine initialized with project: {project_id}")

    df = pd.read_csv(args.csv)
    challenges = [
        ChallengeInfo(
            id=str(row["id"]),
            title=str(row["title"]),
            difficulty=str(row["difficulty"]),
            question=str(row["question"]),
            expected_answer=float(row["expected_answer"]),
        )
        for _, row in df.iterrows()
    ]

    if args.demo and not args.difficulty and not args.ids:
        challenges = [c for c in challenges if c.difficulty == "Easy"][: (args.limit or 5)]
    else:
        if args.difficulty:
            challenges = [c for c in challenges if c.difficulty == args.difficulty]
        if args.ids:
            wanted = {item.strip() for item in args.ids.split(",") if item.strip()}
            challenges = [c for c in challenges if c.id in wanted]
        if args.limit is not None:
            challenges = challenges[: args.limit]

    if not challenges:
        print("No challenges matched the given filters.")
        return 1

    models = (
        [m.strip() for m in args.models.split(",") if m.strip()]
        if args.models
        else (DEFAULT_DEMO_MODELS if args.demo else DEFAULT_FULL_MODELS)
    )
    timeout_seconds = args.timeout or (60 if args.demo else 600)
    output_dir = args.output_dir or (DEFAULT_OUTPUT_ROOT / f"run_{dt.now().strftime('%Y%m%d_%H%M%S')}")
    output_dir.mkdir(parents=True, exist_ok=True)

    agents: dict[str, CodeGenAgent] = {}
    for model_name in models:
        agents[model_name] = CodeGenAgent(
            agent_name=model_name,
            model_name=model_name,
            project_id=project_id,
            output_dir=output_dir,
            max_retries=args.max_retries,
        )
        if args.error_correction:
            ec_name = f"{model_name}_{ERROR_CORRECTION_SUFFIX}"
            agents[ec_name] = CodeGenAgent(
                agent_name=ec_name,
                model_name=model_name,
                project_id=project_id,
                output_dir=output_dir,
                max_retries=args.max_retries,
            )

    print(f"Loaded {len(challenges)} challenge(s); agents: {list(agents.keys())}")
    print(f"Output directory: {output_dir}")

    full_results_df = asyncio.run(
        run_all_agents(
            agents=agents,
            challenges=challenges,
            timeout_seconds=timeout_seconds,
            use_cache=args.use_cache,
            concurrency=args.concurrency,
            gee_concurrency=args.gee_concurrency,
        )
    )
    simple_df = simplify_df(full_results_df)
    summary_df = build_summary(simple_df, nsf=2)
    token_summary_df = build_token_summary(full_results_df)

    full_results_df.to_csv(output_dir / "full_results.csv", index=False)
    simple_df.to_csv(output_dir / "simple_results.csv", index=False)
    summary_df.to_csv(output_dir / "summary.csv")
    token_summary_df.to_csv(output_dir / "token_summary.csv", index=False)

    print("\n=== Simplified Results ===")
    print(simple_df.to_string(index=False))
    print("\n=== Summary of Correct Answers by Difficulty (nsf=2) ===")
    print(summary_df.to_string())
    print("\n=== Token Usage Summary ===")
    print(token_summary_df.to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
