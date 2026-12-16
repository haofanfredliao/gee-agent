"""Browser login and Earth Engine project selection."""

import secrets
from dataclasses import asdict
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from backend.app.api.workbench_io import run_remote
from backend.app.core.errors import WorkflowError
from backend.app.services.read_cache import ReadCache
from backend.app.services.workbench_auth import (
    OAUTH_COOKIE, SESSION_COOKIE, SESSION_LIFETIME, STATE_LIFETIME, AccountStore,
)

router = APIRouter(prefix="/api/auth", tags=["google-auth"])
EE = "https://earthengine.googleapis.com/v1"
RESOURCE_MANAGER = "https://cloudresourcemanager.googleapis.com/v3/projects:search"
_HOME = "/workbench/"
_discovery = ReadCache(ttl=60, max_entries=64)


class ProjectSelection(BaseModel):
    project_id: str = Field(pattern=r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
    display_name: str | None = Field(default=None, max_length=100)
    activate: bool = True


class WorkspaceActivation(BaseModel):
    workspace_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def _identity(request: Request, *, required=True):
    store: AccountStore | None = request.app.state.accounts
    if store is None:
        if required:
            raise HTTPException(404, "Google 登录未启用。")
        return None, None
    account = store.account(request.cookies.get(SESSION_COOKIE))
    if account is None and required:
        raise HTTPException(401, "请先用 Google 登录。")
    return store, account


def _same_origin(request: Request, store: AccountStore):
    if request.headers.get("origin") != store.config.origin:
        raise HTTPException(403, "请从工作台页面提交。")


@router.get("/session")
def session_info(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    store, account = _identity(request, required=False)
    if store is None or account is None:
        return {"enabled": store is not None, "account": None}
    account_id = account["id"]
    return {"enabled": True, "account": {"name": account["name"], "email": account["email"]},
            "earth_connected": store.has_grant(account_id, "earth"),
            "discovery_connected": store.has_grant(account_id, "projects"),
            "active_workspace": account["last_workspace"],
            "workspaces": [asdict(item) for item in store.projects(account_id)]}


@router.get("/google/start/{kind}")
def start_google(kind: Literal["login", "connect", "earth", "projects"], request: Request, consent: bool = False):
    store, account = _identity(request, required=kind in {"earth", "projects"})
    if store is None:
        raise HTTPException(404, "Google 登录未启用。")
    if request.url.netloc != urlsplit(store.config.origin).netloc:
        suffix = "?consent=true" if consent else ""
        return RedirectResponse(f"{store.config.origin}/api/auth/google/start/{kind}{suffix}", status_code=303)
    state, destination = store.start_oauth(kind, account, consent=consent)
    response = RedirectResponse(destination, status_code=303, headers={"Cache-Control": "no-store"})
    response.set_cookie(OAUTH_COOKIE, state, max_age=STATE_LIFETIME, path="/api/auth/google/callback",
                        secure=store.config.secure, httponly=True, samesite="lax")
    return response


def _grant_notice(store: AccountStore, account, kind: str, tokens: dict) -> str:
    try:
        store.save_grant(account["id"], kind, tokens)
    except WorkflowError as exc:
        if exc.code in {"google_refresh_missing", "gee_reconnect"}:
            return f"{kind}_consent_required"
        if exc.code == "google_scope_missing":
            return f"{kind}_scope_missing"
        return "failed"
    return "connected" if kind == "earth" else "discover"


@router.get("/google/callback", include_in_schema=False)
def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    store, account = _identity(request, required=False)
    request_state = request.cookies.get(OAUTH_COOKIE, "")
    attempt = (store.consume_oauth(state) if store and state and state.isascii() and request_state.isascii() and
               secrets.compare_digest(state, request_state) else None)
    notice, session = "invalid", None
    if attempt:
        notice = "cancelled" if error or not code else "failed"
        if code and not error:
            try:
                identity, tokens = store.exchange(code, attempt)
                kind = attempt["kind"]
                if kind in {"login", "connect"}:
                    session = store.login(identity, request.cookies.get(SESSION_COOKIE))
                    notice = "signed_in"
                    if kind == "connect":
                        notice = _grant_notice(store, store.account(session), "earth", tokens)
                elif not account or account["id"] != attempt["account_id"] or account["google_sub"] != identity["sub"]:
                    notice = "wrong_account"
                else:
                    notice = _grant_notice(store, account, kind, tokens)
            except WorkflowError:
                pass
    response = RedirectResponse(f"{_HOME}?auth={notice}", status_code=303,
                                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.delete_cookie(OAUTH_COOKIE, path="/api/auth/google/callback")
    if session:
        response.set_cookie(SESSION_COOKIE, session, max_age=SESSION_LIFETIME, path="/",
                            secure=store.config.secure, httponly=True, samesite="lax")
    return response


@router.post("/logout")
def logout(request: Request, response: Response):
    store, _ = _identity(request)
    _same_origin(request, store)
    store.logout(request.cookies[SESSION_COOKIE])
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


def _google_request(client, method, url, **options):
    try:
        return client.request(method, url, **options)
    except httpx.RequestError as exc:
        raise WorkflowError("google_connection", "暂时无法连接 Google，请重试。", 503) from exc


def _google_error(response) -> tuple[set[str], str]:
    try:
        detail = response.json()["error"]
        reasons = {item["reason"] for item in detail.get("details", [])
                   if isinstance(item, dict) and isinstance(item.get("reason"), str)}
        return reasons, detail.get("message", "").casefold()
    except (KeyError, ValueError, AttributeError, TypeError):
        return set(), ""


@router.get("/projects/discover")
async def discover_projects(request: Request, response: Response, page: str | None = None, refresh: bool = False):
    response.headers["Cache-Control"] = "no-store"
    return await run_remote(_discover, request, page, refresh)


def _discover(request: Request, page: str | None, refresh: bool):
    store, account = _identity(request)
    account_id = account["id"]
    if not store.has_grant(account_id, "projects"):
        raise WorkflowError("project_discovery_reconnect", "请先授权查找 Google Cloud 项目。", 401)
    return _discovery.read((store.directory, account_id, page), lambda: _search_projects(store, account_id, page),
                           refresh=refresh)


def _search_projects(store: AccountStore, account_id: str, page: str | None):
    token = store.access_token(account_id, "projects")
    with httpx.Client(timeout=12, headers={"Authorization": f"Bearer {token}"}) as client:
        params = {"query": "state:ACTIVE", "pageSize": 100}
        if page:
            params["pageToken"] = page
        data = _google_request(client, "GET", RESOURCE_MANAGER, params=params)
    if data.status_code == 401:
        raise WorkflowError("project_discovery_reconnect", "查找项目的 Google 授权已失效，请重新授权。", 401)
    if not data.is_success:
        reasons, _ = _google_error(data)
        if "SERVICE_DISABLED" in reasons:
            raise WorkflowError("project_discovery_api_disabled", "请在创建登录应用的 Google Cloud 项目里启用 Cloud Resource Manager API，然后重试。也可以直接粘贴 Project ID。", 503)
        raise WorkflowError("project_discovery_unavailable", "暂时无法读取云项目列表。你可以直接粘贴 Project ID。", 502)
    result = data.json()
    return {"projects": [{"id": item["projectId"], "name": item.get("displayName") or item["projectId"]}
                         for item in result.get("projects", [])], "next": result.get("nextPageToken")}


_VALUE = {"result": "0", "values": {"0": {"constantValue": 1}}}
_IMAGE = {"result": "0", "values": {"0": {"functionInvocationValue": {
    "functionName": "Image.constant", "arguments": {"value": {"constantValue": 1}}
}}}}


def _probe_error(response) -> WorkflowError:
    reasons, message = _google_error(response)
    if response.status_code == 401:
        return WorkflowError("gee_reconnect", "Earth Engine 授权已失效，请重新连接。", 401)
    if "SERVICE_DISABLED" in reasons:
        return WorkflowError("gee_api_disabled", "这个项目尚未启用 Earth Engine API。", 403)
    if "not registered" in message or "registration" in message:
        return WorkflowError("gee_project_unregistered", "这个项目尚未完成 Earth Engine 注册。", 403)
    if response.status_code in {403, 404}:
        return WorkflowError("gee_project_unavailable", "无法使用这个项目计算。请核对 Project ID 和 Earth Engine 使用权限。", 403)
    return WorkflowError("gee_probe_unavailable", "Earth Engine 暂时无法验证这个项目，请重试。", 503)


def probe_project(token: str, project_id: str) -> bool:
    """Verify computation and a real PNG tile with the selected principal/project."""
    root = f"projects/{project_id}"
    with httpx.Client(timeout=15, headers={"Authorization": f"Bearer {token}", "X-Goog-User-Project": project_id}) as client:
        value = _google_request(client, "POST", f"{EE}/{root}/value:compute", json={"expression": _VALUE})
        if not value.is_success:
            raise _probe_error(value)
        if value.json().get("result") != 1:
            raise WorkflowError("gee_probe_unavailable", "Earth Engine 计算验证返回了意外结果，请重试。", 503)
        layer = _google_request(client, "POST", f"{EE}/{root}/maps", json={"expression": _IMAGE, "fileFormat": "PNG"})
        if layer.status_code == 403:
            return False
        if not layer.is_success:
            raise _probe_error(layer)
        resource = layer.json().get("name", "")
        suffix = resource.removeprefix(root + "/maps/")
        if resource == suffix:
            # Earth Engine can use a numeric project name in its response.
            namespace, _, suffix = resource.rpartition("/maps/")
            if not namespace.startswith("projects/") or not namespace[9:].isdigit():
                suffix = ""
        if not suffix or not all(char.isascii() and (char.isalnum() or char in "-_") for char in suffix):
            raise WorkflowError("gee_probe_unavailable", "Earth Engine 返回了无效的地图资源，请重试。", 503)
        tile = _google_request(client, "GET", f"{EE}/{resource}/tiles/0/0/0")
        if tile.status_code == 403:
            return False
        if not tile.is_success:
            raise _probe_error(tile)
        if not tile.content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise WorkflowError("gee_probe_unavailable", "Earth Engine 返回了无效的地图瓦片，请重试。", 503)
        return True


@router.post("/projects/select")
async def select_project(selection: ProjectSelection, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await run_remote(_select_project, selection, request)


def _select_project(selection: ProjectSelection, request: Request):
    store, account = _identity(request)
    _same_origin(request, store)
    account_id = account["id"]
    token = store.access_token(account_id, "earth")
    can_map = probe_project(token, selection.project_id)
    return asdict(store.connect_project(account_id, selection.project_id,
                                        selection.display_name or selection.project_id, can_map, select=selection.activate))


@router.post("/projects/activate")
def activate_workspace(selection: WorkspaceActivation, request: Request, response: Response):
    store, account = _identity(request)
    _same_origin(request, store)
    account_id = account["id"]
    if not store.has_grant(account_id, "earth"):
        raise WorkflowError("gee_reconnect", "请先连接 Earth Engine。", 401)
    workspace = store.activate_workspace(account_id, selection.workspace_id)
    if workspace is None:
        raise WorkflowError("workspace_not_found", "找不到这个工作区。", 404)
    response.headers["Cache-Control"] = "no-store"
    return asdict(workspace)
