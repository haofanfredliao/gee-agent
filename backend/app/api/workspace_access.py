"""Bind hosted workbench requests and their background work to one workspace."""

import re

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from backend.app.services.earth_engine import earth_scope
from backend.app.services.workbench_auth import SESSION_COOKIE, AccountStore

_PREFIX = "/api/workbench"
_SCOPED = re.compile(r"^/api/workbench/w/([0-9a-f]{32})(/.*)$")


class WorkspaceAccessMiddleware:
    def __init__(self, app, accounts: AccountStore):
        self.app = app
        self.accounts = accounts

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith(_PREFIX + "/"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        account = await run_in_threadpool(self.accounts.account, request.cookies.get(SESSION_COOKIE))
        if not account:
            await self.deny(scope, receive, send, 401, "login_required", "请先用 Google 登录。")
            return
        match = _SCOPED.fullmatch(path)
        if not match:
            await self.deny(scope, receive, send, 409, "workspace_required", "请选择 Earth Engine 项目。")
            return
        workspace = await run_in_threadpool(self.accounts.workspace, account["id"], match[1])
        if not workspace:
            await self.deny(scope, receive, send, 404, "workspace_not_found", "找不到这个工作区。")
            return
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("origin") != self.accounts.config.origin:
            await self.deny(scope, receive, send, 403, "invalid_origin", "请从工作台页面提交。")
            return
        internal_path = _PREFIX + match[2]
        state = {**scope.get("state", {}), "workspace_data": self.accounts.database_path(workspace)}
        scoped = {**scope, "path": internal_path, "raw_path": internal_path.encode(), "state": state}

        async def private_response(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "private, no-store"
            await send(message)

        with earth_scope(workspace.id, workspace.project_id, lambda: self.accounts.access_token(account["id"], "earth")):
            await self.app(scoped, receive, private_response)

    @staticmethod
    async def deny(scope, receive, send, status, code, message):
        response = JSONResponse({"detail": {"code": code, "message": message}}, status,
                                headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)
