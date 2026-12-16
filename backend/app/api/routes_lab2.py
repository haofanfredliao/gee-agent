"""Stable workbench entry points shared by the map and the Agent."""

import csv
import io
import logging

from ee import EEException
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.routing import APIRoute
from google.auth.exceptions import GoogleAuthError, RefreshError
from requests.exceptions import RequestException

from backend.app.agents import lab2 as agent
from backend.app.models.lab2 import AnnualEviProduct, AnnualEviSpec, DistrictRequest, DistrictResult, Lab2AgentRequest, Lab2AgentResult, SceneStats
from backend.app.services import lab2 as flow

log = logging.getLogger(__name__)


class Lab2Route(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def run(request: Request):
            try:
                return await handle(request)
            except flow.WorkflowError as exc:
                raise HTTPException(exc.status, detail={"code": exc.code, "message": str(exc)}) from exc
            except (EEException, GoogleAuthError, RequestException) as exc:
                description = str(exc).lower()
                log.warning("Lab 2 Earth Engine request failed (%s): %s", type(exc).__name__, exc)
                if isinstance(exc, RefreshError) or "authorize access" in description or "invalid_grant" in description:
                    status, code = 503, "gee_auth_required"
                    message = "Earth Engine sign-in is required. See the local Lab 2 verification memo."
                elif "permission" in description or "not found" in description:
                    status, code = 403, "gee_asset_access"
                    message = "The configured Earth Engine identity cannot access a required course asset or project."
                elif "too many requests" in description or "quota" in description:
                    status, code = 429, "gee_quota"
                    message = "The Earth Engine project hit a quota. Wait before trying again."
                else:
                    status, code = 502, "gee_request_failed"
                    message = "The Earth Engine request failed. Check connectivity and server logs before retrying."
                raise HTTPException(status, detail={"code": code, "message": message}) from exc

        return run


router = APIRouter(prefix="/api/lab2", tags=["lab2"], route_class=Lab2Route)


def lab2_store() -> flow.Lab2Store:
    return flow.Lab2Store()


@router.get("/method")
def method():
    return flow.METHOD


@router.get("/districts")
def districts():
    return flow.districts_geojson()


@router.post("/scenes", response_model=SceneStats)
def scenes(spec: AnnualEviSpec):
    return flow.preview_scenes(spec)


@router.post("/products", response_model=AnnualEviProduct)
def create_product(spec: AnnualEviSpec, store: flow.Lab2Store = Depends(lab2_store)):
    return flow.create_annual_evi(spec, store)


@router.get("/products/{product_id}", response_model=AnnualEviProduct)
def product(product_id: str, store: flow.Lab2Store = Depends(lab2_store)):
    return flow.get_product(store, product_id)


@router.get("/products/{product_id}/layer")
def layer(product_id: str, store: flow.Lab2Store = Depends(lab2_store)):
    flow.tile_fetcher(flow.get_product(store, product_id))
    return {"tile_url": f"/api/lab2/products/{product_id}/tiles/{{z}}/{{x}}/{{y}}.png"}


@router.get("/products/{product_id}/tiles/{z}/{x}/{y}.png")
def tile(product_id: str, z: int, x: int, y: int, store: flow.Lab2Store = Depends(lab2_store)):
    if not 0 <= z <= 18 or not (0 <= x < 2**z and 0 <= y < 2**z):
        raise flow.WorkflowError("tile_out_of_range", "This tile is outside the supported view.", 404)
    data = flow.tile_fetcher(flow.get_product(store, product_id)).fetch_tile(x, y, z)
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, max-age=600"})


@router.get("/products/{product_id}/districts", response_model=list[DistrictResult])
def results(product_id: str, store: flow.Lab2Store = Depends(lab2_store)):
    flow.get_product(store, product_id)
    return store.results(product_id)


@router.post("/products/{product_id}/districts", response_model=DistrictResult)
def summarize(product_id: str, request: DistrictRequest, store: flow.Lab2Store = Depends(lab2_store)):
    return flow.summarize_district(flow.get_product(store, product_id), request.district, store)


@router.get("/results/{result_id}/csv")
def result_csv(result_id: str, store: flow.Lab2Store = Depends(lab2_store)):
    result = store.get(DistrictResult, result_id)
    if result is None:
        raise flow.WorkflowError("result_not_found", "This district result does not exist.", 404)
    output = io.StringIO()
    csv_writer = csv.writer(output)
    csv_writer.writerow(["district", "evi_product_id", "land_use_year", "land_use_code", "land_use",
                         "mean_evi", "valid_pixels", "scale_m", "crs"])
    for row in result.rows:
        csv_writer.writerow([result.district, result.product_id, result.land_use_year, row.code, row.label,
                             row.mean_evi, row.valid_pixels, result.scale_m, result.crs])
    return Response(output.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="lab2-{result.id}.csv"'})


@router.post("/agent", response_model=Lab2AgentResult)
def run_agent(request: Lab2AgentRequest, store: flow.Lab2Store = Depends(lab2_store)):
    return agent.execute_agent(request, store)
