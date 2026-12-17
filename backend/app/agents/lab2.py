"""One DeepSeek tool selection followed by a validated Lab 2 workflow."""

from pydantic import BaseModel, Field

from backend.app.agents.tool_dispatch import MODEL, Clarification, choose_tool, tool_definitions
from backend.app.models.lab2 import AnnualEviSpec, Lab2AgentRequest, Lab2AgentResult
from backend.app.services.lab2 import Lab2Store, WorkflowError, create_annual_evi, get_product, preview_scenes, summarize_district

class SummaryArgs(AnnualEviSpec):
    district: str | None = Field(default=None, max_length=80)
    create_base: bool = False


ACTIONS = {
    "preview_scenes": (AnnualEviSpec, "Count candidate scenes and report scene cloud metadata without producing EVI."),
    "create_annual_evi": (AnnualEviSpec, "Create a Hong Kong annual EVI layer from candidate Sentinel-2 scenes."),
    "summarize_district": (SummaryArgs, "Group mean annual EVI by 2021 land use in a specific district. "
                           "Set create_base only when a new annual EVI is explicitly requested in the same instruction."),
    "clarify": (Clarification, "Ask a short question when the request is ambiguous, incompatible, or missing an input."),
}
TOOLS = tool_definitions(ACTIONS)
SYSTEM = """Dispatch one tool for the Hong Kong Lab 2 workbench. Reply in the user's language if asking a question.
Supported methods: Sentinel-2 harmonized SR, QA60 masking for the 2021 course recipe (SCL for other years),
per-scene EVI, annual median, and grouped
mean EVI over the 2021 course land-use raster. Fixed methods cannot be changed. Use clarify if the
user asks for another method, partial year, source, or another unsupported operation. Do not guess numbers.
The separate context has an optional map selection and active product. An explicit district in the request
takes precedence over the map selection. For references like 'this district' or '刚才选的区', use the
selection from context and omit the district argument. For written district names, provide the usual
English Hong Kong district name without the word District, or its traditional Chinese name.
For summaries, reuse the active product unless the user explicitly requests a new annual EVI. If the
user requests a specific year or cloud threshold, pass it explicitly so the service can check for conflicts.
"""


def select_action(request: Lab2AgentRequest) -> tuple[str, BaseModel, int | None]:
    context = {"active_product": bool(request.product_id), "map_district": request.district}
    return choose_tool(ACTIONS, TOOLS, SYSTEM, request.message, context)


def execute_agent(request: Lab2AgentRequest, store: Lab2Store) -> Lab2AgentResult:
    action, args, tokens = select_action(request)
    common = {"model": MODEL, "total_tokens": tokens}
    if isinstance(args, Clarification):
        return Lab2AgentResult(action="clarify", message=args.question, **common)
    if isinstance(args, SummaryArgs):
        district = (args.district or request.district or "").strip()
        if not district:
            raise WorkflowError("district_required", "Select a district on the map or name one in the request.")
        if args.create_base:
            product = create_annual_evi(AnnualEviSpec(year=args.year, max_scene_cloud=args.max_scene_cloud), store)
        elif request.product_id:
            product = get_product(store, request.product_id)
            if any(getattr(args, key) != getattr(product.spec, key)
                   for key in args.model_fields_set & {"year", "max_scene_cloud"}):
                raise WorkflowError("product_parameters_conflict", "The active EVI product uses different parameters. Create the requested product first.")
        else:
            raise WorkflowError("product_required", "Create an annual EVI product before summarizing a district.")
        result = summarize_district(product, district, store)
        return Lab2AgentResult(action="summarize_district", product=product, result=result,
                               message=f"{result.district}: {len(result.rows)} land-use classes.", **common)
    if action == "preview_scenes":
        scenes = preview_scenes(args)
        return Lab2AgentResult(action=action, scenes=scenes, message=f"{scenes.count} candidate scenes.", **common)
    product = create_annual_evi(args, store)
    return Lab2AgentResult(action="create_annual_evi", scenes=product.scenes, product=product,
                           message=f"Created the {product.spec.year} EVI recipe from {product.scenes.count} scenes.", **common)
