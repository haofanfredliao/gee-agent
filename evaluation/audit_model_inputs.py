"""Run an existing verifier and check the JSON sent to the model before each call."""

import argparse
from collections import Counter
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

import httpx

from backend.app.agents import orchestrator, tool_dispatch, workbench
from backend.app.services import chroma_store
from backend.app.tools.explanation import kb_lookup


ARCHIVE = Path(__file__).with_name("regression_archive.json")
COURSE_MARKERS = ("Hong Kong", "Tuen Mun", "Lab 2", "Lab 3", "MOD14A1", "FireMask", "MaxFRP")
REFERENCE_KEYS = {"expected", "expected_answer", "reference", "reference_values", "retrieved_cases", "few_shot"}


class InputAudit:
    def __init__(self):
        archived = json.loads(ARCHIVE.read_text())["cases"]
        self.queries = {item["query"] for item in archived if len(item.get("query") or "") >= 35}
        self.expected = {item["expected"] for item in archived if len(item["expected"]) >= 24}
        self.counts = Counter()
        self.violations = []
        self.post = httpx.post

    def reject_legacy_lookup(self, *_args, **_kwargs):
        self.violations.append("legacy RAG lookup")
        raise AssertionError("A modern verifier called the legacy RAG lookup")

    def inspect_post(self, url, *args, **kwargs):
        if url == tool_dispatch.ENDPOINT:
            self.inspect(kwargs["json"])
        return self.post(url, *args, **kwargs)

    def inspect(self, payload):
        messages = payload["messages"]
        instruction, marker, raw_context = messages[0]["content"].partition("\nContext: ")
        context = json.loads(raw_context) if marker else {}
        names = {item["function"]["name"] for item in payload["tools"]}
        tool_text = json.dumps(payload["tools"], ensure_ascii=False)
        if instruction.startswith((workbench.SYSTEM, workbench.DISPLAY_SYSTEM)):
            scope = "workbench_planner"
            if workbench.REGISTERED_SYSTEM in instruction:
                scope = "connected_course_product"
                if not context.get("active_evi"):
                    self.violations.append("course metadata without active product")
            elif any(item.casefold() in (instruction + tool_text).casefold() for item in COURSE_MARKERS):
                self.violations.append("case-specific marker in general planner")
        elif instruction == workbench.REGISTERED_SYSTEM or "Hong Kong Lab 2 workbench" in instruction:
            scope = "explicit_course_route"
        elif "prepare_event_search" in names:
            scope = "public_event_metadata"
        elif "answer_from_sources" in names:
            scope = "official_reference"
        elif "repair_regions" in names:
            scope = "region_repair"
            if any(item.casefold() in (instruction + tool_text).casefold() for item in COURSE_MARKERS):
                self.violations.append("case-specific marker in scope repair")
        else:
            scope = "other_model_call"
        self.counts[scope] += 1
        if REFERENCE_KEYS & set(context):
            self.violations.append("evaluation-only context key")
        system_payload = messages[0]["content"] + tool_text
        if any(text in system_payload for text in self.queries | self.expected):
            self.violations.append("archived query or answer in model system input")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", help="An evaluation module, such as evaluation.run_workbench")
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    audit = InputAudit()
    sys.argv = [args.module, *args.arguments]
    try:
        with (patch.object(httpx, "post", audit.inspect_post),
              patch.object(orchestrator, "knowledge_base_lookup", audit.reject_legacy_lookup),
              patch.object(kb_lookup, "knowledge_base_lookup", audit.reject_legacy_lookup),
              patch.object(chroma_store, "similarity_search", audit.reject_legacy_lookup)):
            runpy.run_module(args.module, run_name="__main__")
    finally:
        print("INPUT_AUDIT", json.dumps({"module": args.module, "model_calls": dict(audit.counts),
                                        "violations": audit.violations}), flush=True)
        if audit.violations:
            raise SystemExit(3)


if __name__ == "__main__":
    main()
