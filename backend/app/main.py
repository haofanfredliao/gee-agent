"""FastAPI 应用入口：健康检查 + 挂载 /chat。"""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.routes_auth import router as auth_router
from backend.app.api.workspace_access import WorkspaceAccessMiddleware
from backend.app.api.routes_workbench import router as workbench_router
from backend.app.api.routes_workspace_assets import router as workspace_assets_router
from backend.app.core.config import ALLOWED_ORIGINS
from backend.app.core.errors import WorkflowError
from backend.app.services.earth_engine import enable_scoped_sdk
from backend.app.services.workbench_auth import AccountStore, GoogleConfig

lab2_build = Path(__file__).resolve().parents[2] / "frontend" / "lab2" / "dist"


class WorkbenchFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path in {".", "index.html"} or response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(*, include_lab2_compat: bool = True, accounts: AccountStore | None = None) -> FastAPI:
    app = FastAPI(title="GEE Geo Assistant API", version="0.1.0")
    if accounts is None and (config := GoogleConfig.from_env()):
        accounts = AccountStore(config)
    app.state.accounts = accounts
    if accounts:
        enable_scoped_sdk()
        app.add_middleware(WorkspaceAccessMiddleware, accounts=accounts)
    else:
        app.add_middleware(
            CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_credentials=True,
            allow_methods=["*"], allow_headers=["*"],
        )

    @app.exception_handler(WorkflowError)
    async def workflow_error(_request: Request, exc: WorkflowError):
        return JSONResponse({"detail": {"code": exc.code, "message": str(exc)}}, exc.status,
                            headers={"Cache-Control": "no-store"})

    @app.get("/health")
    def health():
        return {"status": "ok"}

    app.include_router(auth_router)
    if not accounts:
        from backend.app.api.routes_chat import router as chat_router
        from backend.app.api.routes_sandbox import router as sandbox_router

        app.include_router(chat_router, prefix="/chat", tags=["chat"])
        app.include_router(sandbox_router, prefix="/sandbox", tags=["sandbox"])
    if include_lab2_compat and not accounts:
        from backend.app.api.routes_lab2 import router as lab2_router

        app.include_router(lab2_router)
    app.include_router(workbench_router)
    app.include_router(workspace_assets_router)
    if (lab2_build / "index.html").is_file():
        @app.get("/", include_in_schema=False)
        def workbench_home():
            return RedirectResponse("/workbench/")

        app.mount("/workbench", WorkbenchFiles(directory=lab2_build, html=True), name="workbench")
        if not accounts:
            app.mount("/lab2", WorkbenchFiles(directory=lab2_build, html=True), name="lab2-workbench")
    return app


app = create_app()
