"""One validated tool selection from DeepSeek. Domain execution stays in Python."""

import json
import os
from typing import Callable

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.app.core.errors import WorkflowError

MODEL = "deepseek-flash"
ENDPOINT = "https://api.deepseek.com/chat/completions"


class Clarification(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=350)


def _compact_schema(schema: dict) -> dict:
    result = {}
    for key, value in schema.items():
        if key in {"title", "discriminator"} or (key == "default" and value is None):
            continue
        if key in {"properties", "$defs"}:
            value = {name: _compact_schema(child) for name, child in value.items()}
        elif isinstance(value, dict):
            value = _compact_schema(value)
        elif isinstance(value, list):
            value = [_compact_schema(item) if isinstance(item, dict) else item for item in value]
        result[key] = value
    return result


def tool_definitions(actions: dict[str, tuple[type[BaseModel], str]], *, compact: bool = False) -> list[dict]:
    schemas = {name: model.model_json_schema() for name, (model, _) in actions.items()}
    return [
        {"type": "function", "function": {"name": name, "description": description,
                                         "parameters": _compact_schema(schemas[name]) if compact else schemas[name]}}
        for name, (_, description) in actions.items()
    ]


def choose_tool(actions, tools, system: str, message: str, context: dict, *,
                history: list[dict[str, str]] | None = None, max_tokens: int = 450,
                usage_observer: Callable[[dict], None] | None = None,
                title_observer: Callable[[str], None] | None = None,
                combine_calls: Callable[[dict[str, BaseModel]], tuple[str, BaseModel]] | None = None
                ) -> tuple[str, BaseModel, int | None]:
    key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("DS_API_KEY")
    if not key:
        raise WorkflowError("deepseek_key_missing", "请配置 DEEPSEEK_API_KEY 或 DS_API_KEY。", 503)
    if title_observer:
        title_schema = {"type": "string", "description": (
            "Short title for the conversation's main goal, in the user's language. "
            "Use a few words, keep the essential subject, and omit greetings, markup and unverified outcomes."
        )}
        named_tools = []
        for tool in tools:
            function = tool["function"]
            parameters = function["parameters"]
            properties = {**parameters["properties"], "conversation_title": title_schema}
            named_tools.append({**tool, "function": {**function, "parameters": {**parameters, "properties": properties}}})
        tools = named_tools
        system += "\nInclude a concise conversation_title in the selected tool arguments. Use the user's overall topic."

    def parse_args(model, arguments):
        if not title_observer:
            return model.model_validate_json(arguments)
        fields = json.loads(arguments)
        if isinstance(fields, dict):
            title = fields.pop("conversation_title", None)
            if isinstance(title, str):
                title_observer(title)
        return model.model_validate(fields)

    try:
        response = httpx.post(
            ENDPOINT, headers={"Authorization": f"Bearer {key}"}, timeout=30,
            json={"model": MODEL, "thinking": {"type": "disabled"}, "max_tokens": max_tokens,
                  "messages": [{"role": "system", "content": system + "\nContext: " + json.dumps(context, ensure_ascii=False)},
                               *(history or []),
                               {"role": "user", "content": message}],
                  "tools": tools, "tool_choice": "required"},
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise WorkflowError("deepseek_http", f"DeepSeek 返回 HTTP {exc.response.status_code}。", 502) from exc
    except httpx.RequestError as exc:
        raise WorkflowError("deepseek_unreachable", "无法连接 DeepSeek，请稍后重试。", 503) from exc

    name = None
    try:
        data = response.json()
        usage = data.get("usage") or {}
        if usage_observer:
            usage_observer(usage)
        calls = data["choices"][0]["message"]["tool_calls"]
        function = calls[0]["function"]
        name = function["name"]
        model = actions[name][0]
        if len(calls) == 1:
            return name, parse_args(model, function["arguments"]), usage.get("total_tokens")
        merge = getattr(model, "merge_read_only_calls", None)
        names = [call["function"]["name"] for call in calls]
        if callable(merge) and all(key == name for key in names):
            requests = [parse_args(model, call["function"]["arguments"]) for call in calls]
            return name, merge(requests), usage.get("total_tokens")
        if combine_calls and len(calls) == 2 and len(set(names)) == 2:
            requests = {}
            for name, call in zip(names, calls):
                requests[name] = parse_args(actions[name][0], call["function"]["arguments"])
            action, request = combine_calls(requests)
            return action, request, usage.get("total_tokens")
        raise ValueError("Expected one executable plan")
    except json.JSONDecodeError as exc:
        error = WorkflowError("json_invalid", "工具参数 JSON 格式不完整（缺少括号或逗号），请返回一个完整合法的 JSON 对象。", 502)
        error.total_tokens = usage.get("total_tokens")
        raise error from exc
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False)
        if any(item.get("type") == "json_invalid" for item in errors):
            error = WorkflowError("json_invalid", "工具参数 JSON 格式不完整（缺少括号或逗号），请返回一个完整合法的 JSON 对象。", 502)
            error.total_tokens = usage.get("total_tokens")
            raise error from exc
        if name in {"execute_analysis_plan", "show_map", "research_and_show_map", "find_event_and_show", "answer_from_sources", "prepare_event_search", "repair_regions"}:
            issues = [f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in errors[:4]]
            error = WorkflowError("plan_invalid", "；".join(issues), 502)
            error.total_tokens = usage.get("total_tokens")
            raise error from exc
        raise WorkflowError("deepseek_invalid_tool", "DeepSeek 没有返回有效的任务参数，请重新描述需求。", 502) from exc
    except (KeyError, IndexError, ValueError, TypeError) as exc:
        raise WorkflowError("deepseek_invalid_tool", "DeepSeek 没有返回有效的任务参数，请重新描述需求。", 502) from exc
