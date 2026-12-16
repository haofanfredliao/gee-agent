"""Isolate Earth Engine SDK transport state for signed-in workspaces."""

import os
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from threading import Lock
from typing import Callable

import ee
from google.oauth2.credentials import Credentials

from backend.app.core.config import GEE_PROJECT_ID
from backend.app.core.errors import WorkflowError
from backend.app.core.tile_timing import tile_stage

_initialization_lock = Lock()


@dataclass
class EarthAccess:
    workspace_id: str
    project_id: str
    token: Callable[[], str]
    sdk_state: object


_access: ContextVar[EarthAccess | None] = ContextVar("earth_access", default=None)


def enable_scoped_sdk():
    from ee import _state

    if ee.data._get_state is _scoped_sdk_state:
        return
    # The Python SDK shares algorithm definitions, but routes credentials and
    # request transports through this single state accessor (SDK 1.7.16).
    if ee.data._get_state.__module__ != "ee.data" or not hasattr(_state, "EEState"):
        raise RuntimeError("Unsupported Earth Engine SDK state API.")
    ee.data._get_state = _scoped_sdk_state


def _scoped_sdk_state():
    from ee import _state

    access = _access.get()
    return access.sdk_state if access else _state.get_state()


@contextmanager
def earth_scope(workspace_id: str, project_id: str, token: Callable[[], str]):
    from ee import _state

    marker = _access.set(EarthAccess(workspace_id, project_id, token, _state.EEState()))
    try:
        yield
    finally:
        _access.reset(marker)


def current_project() -> str | None:
    access = _access.get()
    return access.project_id if access else GEE_PROJECT_ID


def scope_key() -> str | None:
    access = _access.get()
    return access.workspace_id if access else None


def scoped_tile_headers() -> dict[str, str] | None:
    access = _access.get()
    if access is None:
        return None
    with tile_stage("gee_auth"):
        return {"Authorization": f"Bearer {access.token()}", "X-Goog-User-Project": access.project_id}


def submit_with_earth_context(executor, function, *args):
    return executor.submit(copy_context().run, function, *args)


def initialize_gee() -> None:
    access = _access.get()
    if access is None and os.getenv("WORKBENCH_AUTH_MODE") == "google":
        raise WorkflowError("workspace_required", "请选择 Earth Engine 项目。", 409)
    project = current_project()
    if not project:
        raise WorkflowError("gee_project_missing", "Configure GEE_PROJECT_ID in .env.", 503)
    if ee.data.is_initialized():
        return
    with tile_stage("gee_init"):
        credentials = Credentials(access.token()) if access else "persistent"
        with _initialization_lock:
            if not ee.data.is_initialized():
                ee.Initialize(credentials=credentials, project=project)
