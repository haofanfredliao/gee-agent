"""Account and project isolation through the hosted API and OAuth callback."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import time
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import ee
import anyio
import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from backend.app.agents import workbench
from backend.app.api.routes_auth import probe_project
from backend.app.api.workbench_tiles import fetch_png
from backend.app.main import create_app
from backend.app.services.earth_engine import current_project, earth_scope, initialize_gee, submit_with_earth_context
from backend.app.services.workbench_auth import EARTH, PROJECTS, SESSION_COOKIE, AccountStore, GoogleConfig

ORIGIN = "https://workbench.test"
CALLBACK = "/api/auth/google/callback"


class HostedWorkbenchTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = AccountStore(GoogleConfig("client-id", "client-secret", ORIGIN + CALLBACK,
                                               Fernet(Fernet.generate_key())), Path(directory.name))
        self.app = create_app(accounts=self.store)
        self.headers = {"Origin": ORIGIN}

    def client(self, subject=None):
        client = TestClient(self.app, base_url=ORIGIN)
        self.addCleanup(client.close)
        if subject:
            session = self.store.login({"sub": subject, "email": "alias@example.com"}, None)
            client.cookies.set(SESSION_COOKIE, session)
        return client

    def scope(self, client, project):
        return self.store.connect_project(self.store.account(client.cookies[SESSION_COOKIE])["id"],
                                          project, project, True).id

    def test_oauth_state_is_one_time_browser_bound_and_account_bound(self):
        client = self.client()
        start = client.get("/api/auth/google/start/login", follow_redirects=False)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertIn("nonce", query)
        self.assertEqual(query["scope"], ["openid email profile"])
        params = {"state": query["state"][0], "code": "example"}
        with patch.object(self.store, "exchange", return_value=({"sub": "owner", "email": "owner@example.com"}, {})) as exchange:
            self.assertIn("invalid", self.client().get(CALLBACK, params=params, follow_redirects=False).headers["location"])
            self.assertIn("signed_in", client.get(CALLBACK, params=params, follow_redirects=False).headers["location"])
            self.assertIn("invalid", client.get(CALLBACK, params=params, follow_redirects=False).headers["location"])
            exchange.assert_called_once()
        start = client.get("/api/auth/google/start/earth", follow_redirects=False)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertTrue({EARTH, PROJECTS}.issubset(query["scope"][0].split()))
        params["state"] = query["state"][0]
        tokens = {"scope": EARTH, "access_token": "private-token", "refresh_token": "private-refresh", "expires_in": 3600}
        with patch.object(self.store, "exchange", return_value=({"sub": "other"}, tokens)):
            reply = client.get(CALLBACK, params=params, follow_redirects=False)
            self.assertIn("wrong_account", reply.headers["location"])
            self.assertFalse(client.get("/api/auth/session").json()["earth_connected"])
        start = client.get("/api/auth/google/start/earth", follow_redirects=False)
        params["state"] = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        with patch.object(self.store, "exchange", return_value=({"sub": "owner"}, tokens)):
            self.assertIn("connected", client.get(CALLBACK, params=params, follow_redirects=False).headers["location"])
        account = self.store.account(client.cookies[SESSION_COOKIE])
        self.assertEqual(self.store.access_token(account["id"], "earth"), "private-token")
        with self.store.connect() as db:
            stored = db.execute("SELECT payload FROM grants").fetchone()[0]
        self.assertNotIn(b"private-token", stored)
        self.assertNotIn("private-token", client.get("/api/auth/session").text)
        self.assertEqual(client.post("/api/auth/logout", json={}).status_code, 403)
        self.assertEqual(client.post("/api/auth/logout", json={}, headers=self.headers).status_code, 200)
        self.assertIsNone(client.get("/api/auth/session").json()["account"])

    def test_connect_gets_both_grants_and_lists_projects_then_restores_the_existing_workspace(self):
        client = self.client()
        identity = {"sub": "both", "email": "member@example.com"}
        grant = {"scope": f"openid email profile {EARTH} {PROJECTS}", "access_token": "combined-access",
                 "refresh_token": "combined-refresh", "expires_in": 3600}
        for returning in (False, True):
            start = client.get("/api/auth/google/start/connect", follow_redirects=False)
            query = parse_qs(urlsplit(start.headers["location"]).query)
            self.assertEqual(set(query["scope"][0].split()), {"openid", "email", "profile", EARTH, PROJECTS})
            self.assertEqual(query["prompt"], ["select_account"])
            self.assertEqual(query["access_type"], ["offline"])
            self.assertEqual(query["include_granted_scopes"], ["true"])
            self.assertNotIn("login_hint", query)
            with patch.object(self.store, "exchange", return_value=(identity, grant)) as exchange:
                reply = client.get(CALLBACK, params={"state": query["state"][0], "code": "auth-code"}, follow_redirects=False)
            self.assertIn("auth=connected", reply.headers["location"])
            exchange.assert_called_once()
            info = client.get("/api/auth/session").json()
            self.assertTrue(info["earth_connected"])
            self.assertTrue(info["discovery_connected"])
            if not returning:
                self.assertIsNone(info["active_workspace"])
                upstream = httpx.Response(200, json={"projects": [{"projectId": "project-first"}]})
                with patch("backend.app.api.routes_auth._google_request", return_value=upstream) as request:
                    self.assertEqual(client.get("/api/auth/projects/discover").json()["projects"][0]["id"], "project-first")
                self.assertEqual(request.call_args.args[0].headers["Authorization"], "Bearer combined-access")
                workspace = self.scope(client, "project-first")
                client.post("/api/auth/logout", json={}, headers=self.headers).raise_for_status()
                grant = {key: value for key, value in grant.items() if key != "refresh_token"}
            else:
                self.assertEqual(info["active_workspace"], workspace)
                self.assertEqual(client.get(f"/api/workbench/w/{workspace}/workspace").json()["project"], "project-first")
        account = self.store.account(client.cookies[SESSION_COOKIE])
        with self.store.connect() as db:
            grants = db.execute("SELECT payload FROM grants WHERE account_id=?", (account["id"],)).fetchall()
        self.assertEqual(len(grants), 1)
        self.assertEqual(self.store._decrypt(grants[0]["payload"])["refresh_token"], "combined-refresh")
        start = client.get("/api/auth/google/start/projects", follow_redirects=False)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        self.assertEqual(set(query["scope"][0].split()), {"openid", "email", "profile", PROJECTS})
        self.assertEqual(query["login_hint"], [identity["sub"]])
        self.assertNotIn("prompt", query)

    def test_partial_consent_retains_login_and_allows_manual_project_connection(self):
        for scope, expected in (("openid email profile", "earth_scope_missing"), (EARTH, "connected")):
            with self.subTest(scope=scope):
                client = self.client()
                start = client.get("/api/auth/google/start/connect", follow_redirects=False)
                query = parse_qs(urlsplit(start.headers["location"]).query)
                tokens = {"scope": scope, "access_token": "access", "expires_in": 3600}
                with patch.object(self.store, "exchange", return_value=({"sub": expected}, tokens)):
                    reply = client.get(CALLBACK, params={"state": query["state"][0], "code": "auth-code"}, follow_redirects=False)
                self.assertIn(f"auth={expected}", reply.headers["location"])
                info = client.get("/api/auth/session").json()
                self.assertIsNotNone(info["account"])
                self.assertEqual(info["earth_connected"], scope == EARTH)
                self.assertFalse(info["discovery_connected"])
                if info["earth_connected"]:
                    with patch("backend.app.api.routes_auth.probe_project", return_value=True) as probe:
                        result = client.post("/api/auth/projects/select", json={"project_id": "project-first"}, headers=self.headers)
                    self.assertEqual(result.status_code, 200)
                    probe.assert_called_once_with("access", "project-first")
                start = client.get("/api/auth/google/start/earth", follow_redirects=False)
                query = parse_qs(urlsplit(start.headers["location"]).query)
                self.assertNotIn("prompt", query)
                self.assertTrue({EARTH, PROJECTS}.issubset(query["scope"][0].split()))
                self.assertEqual(query["login_hint"], [expected])

    def test_combined_token_without_refresh_enables_discovery_and_falls_back_to_legacy_grant(self):
        client = self.client("existing")
        account = self.store.account(client.cookies[SESSION_COOKIE])
        self.store.save_grant(account["id"], "earth", {
            "scope": EARTH, "access_token": "legacy-access", "refresh_token": "legacy-refresh", "expires_in": 3600,
        })
        start = client.get("/api/auth/google/start/earth", follow_redirects=False)
        query = parse_qs(urlsplit(start.headers["location"]).query)
        tokens = {"scope": f"{EARTH} {PROJECTS}", "access_token": "combined-access", "expires_in": 300}
        with patch.object(self.store, "exchange", return_value=({"sub": "existing"}, tokens)):
            reply = client.get(CALLBACK, params={"state": query["state"][0], "code": "auth-code"}, follow_redirects=False)
        self.assertIn("auth=connected", reply.headers["location"])
        self.assertTrue(client.get("/api/auth/session").json()["discovery_connected"])
        self.assertEqual(self.store.access_token(account["id"], "projects"), "combined-access")
        with patch("backend.app.services.workbench_auth.time", return_value=time() + 301), patch(
                "backend.app.services.workbench_auth.httpx.post") as refresh:
            result = client.get("/api/auth/projects/discover")
            self.assertEqual(result.status_code, 401)
            self.assertEqual(self.store.access_token(account["id"], "earth"), "legacy-access")
        refresh.assert_not_called()

    def test_combined_grant_refresh_is_shared_by_earth_engine_and_discovery(self):
        client = self.client("combined-refresh")
        account_id = self.store.account(client.cookies[SESSION_COOKIE])["id"]
        both = f"{EARTH} {PROJECTS}"
        self.store.save_grant(account_id, "earth", {
            "scope": both, "access_token": "expired", "refresh_token": "refresh", "expires_in": 0,
        })
        upstream = httpx.Response(200, json={"scope": both, "access_token": "renewed", "expires_in": 3600},
                                  request=httpx.Request("POST", "https://oauth2.googleapis.com/token"))
        with patch("backend.app.services.workbench_auth.httpx.post", return_value=upstream) as refresh:
            self.assertEqual(self.store.access_token(account_id, "projects"), "renewed")
            self.assertEqual(self.store.access_token(account_id, "earth"), "renewed")
        refresh.assert_called_once()

    def test_history_assets_and_ids_do_not_cross_accounts_or_projects(self):
        a, b = self.client("user-a"), self.client("user-b")
        x = self.scope(a, "project-alpha")
        y = self.scope(a, "project-bravo")
        z = self.scope(b, "project-alpha")
        self.assertNotEqual(x, z)
        prefix = "/api/workbench/w/"
        self.assertEqual(self.client().get(f"{prefix}{x}/runs").status_code, 401)
        self.assertEqual(a.get("/api/workbench/runs").status_code, 409)
        self.assertEqual(a.get("/api/lab2/products").status_code, 404)
        self.assertEqual(b.get(f"{prefix}{x}/runs").status_code, 404)
        self.assertEqual(a.get(f"{prefix}{x}/workspace").json()["project"], "project-alpha")

        geometry = {"ref": "geometry", "geometry": {"type": "point", "coordinates": [10, 45]}}
        paths = [prefix + scope for scope in (x, y, z)]
        asset = a.post(paths[0] + "/assets", json={**geometry, "title": "private-alpha"}, headers=self.headers)
        self.assertEqual(asset.status_code, 200, asset.text)
        key = asset.json()["id"]
        for client, path in ((a, paths[1]), (b, paths[2])):
            self.assertEqual(client.get(path + "/assets").json(), [])
            self.assertEqual(client.get(path + f"/assets/{key}").status_code, 404)
        self.assertEqual(a.post(paths[0] + "/assets", json=geometry).status_code, 403)

        with patch.object(workbench, "choose_tool", return_value=("workspace_help", workbench.WorkspaceHelp(topic="visibility"), 35)):
            submitted = a.post(paths[0] + "/runs", json={"message": "你能看到哪些资产？"}, headers=self.headers)
        self.assertEqual(submitted.status_code, 202, submitted.text)
        url = f"/runs/{submitted.json()['id']}"
        details = a.get(paths[0] + url)
        self.assertIn("project-alpha", details.json()["reply"])
        self.assertEqual(details.headers["Cache-Control"], "private, no-store")
        for client, path in ((a, paths[1]), (b, paths[2])):
            self.assertEqual(client.get(path + url).status_code, 404)
            self.assertEqual(client.get(path + "/conversations").json()["items"], [])
            self.assertEqual(client.delete(path + f'/conversations/{submitted.json()["id"]}', headers=self.headers).status_code, 404)
            self.assertEqual(client.get(path + url + "/tables/table-1.csv").status_code, 404)
            self.assertEqual(client.get(path + url + "/rasters/result/tiles/0/0/0.png").status_code, 404)
        self.assertEqual(a.delete(paths[0] + f'/conversations/{submitted.json()["id"]}').status_code, 403)
        self.assertEqual([item["id"] for item in a.get(paths[0] + "/runs").json()], [submitted.json()["id"]])

    def test_project_selection_distinguishes_compute_and_render(self):
        client = self.client("collaborator")
        self.assertEqual(client.get("/api/auth/session").json()["workspaces"], [])
        with patch.object(self.store, "access_token", return_value="access"), patch(
                "backend.app.api.routes_auth.probe_project", return_value=False) as probe:
            response = client.post("/api/auth/projects/select", json={"project_id": "project-team"}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        probe.assert_called_once_with("access", "project-team")
        project = response.json()
        self.assertTrue(project["can_compute"])
        self.assertFalse(project["can_map"])
        self.assertEqual(client.get("/api/auth/session").json()["active_workspace"], project["id"])

    def test_compute_and_map_probe_checks_tile_and_preserves_partial_access(self):
        prefix = "https://earthengine.googleapis.com/v1/projects/project-team"
        successful = [httpx.Response(200, json={"result": 1}),
                      httpx.Response(200, json={"name": "projects/project-team/maps/opaque"}),
                      httpx.Response(200, content=b"\x89PNG\r\n\x1a\n")]
        with patch("backend.app.api.routes_auth._google_request", side_effect=successful) as request:
            self.assertTrue(probe_project("access", "project-team"))
            self.assertEqual([call.args[2] for call in request.call_args_list],
                             [prefix + "/value:compute", prefix + "/maps", prefix + "/maps/opaque/tiles/0/0/0"])
        with patch("backend.app.api.routes_auth._google_request",
                   side_effect=[successful[0], httpx.Response(403)]):
            self.assertFalse(probe_project("access", "project-team"))

    def test_project_discovery_explains_disabled_resource_manager_api(self):
        client = self.client("discovery-user")
        self.store.save_grant(self.store.account(client.cookies[SESSION_COOKIE])["id"], "projects", {
            "scope": PROJECTS, "access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
        })
        upstream = httpx.Response(403, json={"error": {"details": [{"reason": "SERVICE_DISABLED"}]}})
        with patch.object(self.store, "access_token", return_value="access"), patch(
                "backend.app.api.routes_auth._google_request", return_value=upstream):
            reply = client.get("/api/auth/projects/discover")
        self.assertEqual(reply.status_code, 503)
        self.assertEqual(reply.json()["detail"]["code"], "project_discovery_api_disabled")

    def test_project_discovery_cache_is_account_scoped_and_refreshable(self):
        clients = [self.client(subject) for subject in ("first-discovery", "second-discovery")]
        for client in clients:
            self.store.save_grant(self.store.account(client.cookies[SESSION_COOKIE])["id"], "projects", {
                "scope": PROJECTS, "access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
            })
        upstream = [httpx.Response(200, json={"projects": [{"projectId": name}]})
                    for name in ("project-alpha", "project-beta", "project-gamma")]
        path = "/api/auth/projects/discover"
        with patch("backend.app.api.routes_auth._google_request", side_effect=upstream) as request:
            for client, suffix, project in ((clients[0], "", "project-alpha"), (clients[0], "", "project-alpha"),
                                            (clients[1], "", "project-beta"), (clients[0], "?refresh=true", "project-gamma")):
                self.assertEqual(client.get(path + suffix).json()["projects"][0]["id"], project)
        self.assertEqual(request.call_count, 3)

    def test_saved_workspace_switch_skips_upstream_and_checks_ownership(self):
        client, other = self.client("saved-owner"), self.client("saved-other")
        workspace = self.scope(client, "project-alpha")
        self.scope(client, "project-beta")
        for account_client in (client, other):
            self.store.save_grant(self.store.account(account_client.cookies[SESSION_COOKIE])["id"], "earth", {
                "scope": EARTH, "access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
            })
        path = "/api/auth/projects/activate"
        with patch("backend.app.api.routes_auth.probe_project") as probe:
            self.assertEqual(client.post(path, json={"workspace_id": workspace}, headers=self.headers).json()["id"], workspace)
            self.assertEqual(other.post(path, json={"workspace_id": workspace}, headers=self.headers).status_code, 404)
            self.assertEqual(client.get("/api/auth/session").json()["active_workspace"], workspace)
        probe.assert_not_called()

    def test_earth_engine_transport_is_scoped_across_threads(self):
        def initialize(credentials, project):
            state = ee.data._get_state()
            state.credentials = credentials
            state.cloud_api_user_project = project
            state.initialized = True

        def values():
            initialize_gee()
            return current_project(), ee.data._get_state().credentials.token, ee.data._get_projects_path()

        with patch.object(ee, "Initialize", side_effect=initialize), ThreadPoolExecutor(2) as executor:
            with earth_scope("x", "project-alpha", lambda: "token-a"):
                first = submit_with_earth_context(executor, values)
                with earth_scope("y", "project-bravo", lambda: "token-b"):
                    second = submit_with_earth_context(executor, values)
                    self.assertEqual(second.result(), ("project-bravo", "token-b", "projects/project-bravo"))
                self.assertEqual(first.result(), ("project-alpha", "token-a", "projects/project-alpha"))


class ScopedTileTransportTest(TestCase):
    def test_reuses_connection_with_only_the_current_workspace_credentials(self):
        url = "https://earthengine.googleapis.com/v1/projects/p/maps/m/tiles/10/22/31"
        fetcher = Mock()
        fetcher.format_tile_url.return_value = url
        with patch("backend.app.api.workbench_tiles._gee_tiles.get", return_value=httpx.Response(200, content=b"png")) as get:
            for project, token in (("project-alpha", "first"), ("project-beta", "second")):
                with earth_scope(project, project, lambda: token):
                    self.assertEqual(fetch_png(fetcher, 22, 31, 10), b"png")
                get.assert_called_with(url, headers={"Authorization": f"Bearer {token}", "X-Goog-User-Project": project})
        fetcher.fetch_tile.assert_not_called()

    def test_does_not_send_bearer_token_to_an_unexpected_hostname(self):
        fetcher = Mock()
        fetcher.format_tile_url.return_value = "https://earthengine.googleapis.com.other.test/version/tile"
        with earth_scope("w", "project-alpha", lambda: "token"), patch("backend.app.api.workbench_tiles._gee_tiles.get") as get:
            with self.assertRaisesRegex(Exception, "无效的瓦片地址"):
                fetch_png(fetcher, 22, 31, 10)
        get.assert_not_called()


class SlowMapTest(IsolatedAsyncioTestCase):
    async def test_tiles_share_successes_only_inside_the_same_workspace_and_display(self):
        with TemporaryDirectory() as directory:
            store = AccountStore(GoogleConfig("fixture", "fixture", ORIGIN + CALLBACK, Fernet(Fernet.generate_key())),
                                 Path(directory))
            app = create_app(accounts=store)
            session = store.login({"sub": "tile-reader"}, None)
            account = store.account(session)
            primary = store.connect_project(account["id"], "project-alpha", "Alpha", True)
            secondary = store.connect_project(account["id"], "project-bravo", "Bravo", True)
            tile = "/runs/demo/rasters/demo/tiles/6/1/0.png"
            path = f"/api/workbench/w/{primary.id}" + tile
            started, release = Event(), Event()
            responses = []

            def fetch(*_args):
                started.set()
                if not release.wait(3):
                    raise AssertionError("The test did not release the tile")
                return b"\x89PNG\r\n\x1a\n" + current_project().encode()

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                         cookies={SESSION_COOKIE: session}) as client:
                async def collect():
                    responses.append(await client.get(path))

                with patch("backend.app.api.routes_workbench._raster_tile", side_effect=fetch) as upstream:
                    async with anyio.create_task_group() as tasks:
                        tasks.start_soon(collect)
                        try:
                            with anyio.fail_after(2):
                                while not started.is_set():
                                    await anyio.sleep(.01)
                            tasks.start_soon(collect)
                            await anyio.sleep(.05)
                        finally:
                            release.set()
                    self.assertTrue(all(response.status_code == 200 for response in responses))
                    self.assertEqual({response.headers["X-Tile-Cache"] for response in responses}, {"miss", "shared"})
                    self.assertEqual(upstream.call_count, 1)

                    cached = await client.get(path)
                    self.assertEqual(cached.headers["X-Tile-Cache"], "hit")
                    self.assertIn("tile_total;dur=", cached.headers["Server-Timing"])
                    self.assertEqual(cached.headers["Cache-Control"], "private, no-store")
                    styled = await client.get(path, params={"display": "f" * 32})
                    self.assertEqual(styled.headers["X-Tile-Cache"], "miss")
                    other = await client.get(f"/api/workbench/w/{secondary.id}" + tile)
                    self.assertTrue(other.content.endswith(b"project-bravo"))
                    self.assertEqual(upstream.call_count, 3)

                    with patch.object(upstream, "side_effect", None), patch.object(upstream, "return_value", b"invalid"):
                        invalid = path.replace("/1/", "/2/")
                        self.assertEqual((await client.get(invalid)).status_code, 502)
                        self.assertEqual((await client.get(invalid)).status_code, 502)
                    self.assertEqual(upstream.call_count, 5)
                    client.cookies.clear()
                    self.assertEqual((await client.get(path)).status_code, 401)

    async def test_pending_tiles_leave_logout_and_workbench_requests_available(self):
        with TemporaryDirectory() as directory:
            store = AccountStore(GoogleConfig("fixture", "fixture", ORIGIN + CALLBACK, Fernet(Fernet.generate_key())),
                                 Path(directory))
            app = create_app(accounts=store)
            session = store.login({"sub": "slow-map"}, None)
            account = store.account(session)
            workspace = store.connect_project(account["id"], "project-alpha", "Project alpha", True)
            started, lock, release = set(), Lock(), Event()
            prefix = f"/api/workbench/w/{workspace.id}"

            def slow_tile(_run_id, _artifact_id, _z, x, _y, _display, _store):
                self.assertEqual(current_project(), "project-alpha")
                with lock:
                    started.add(x)
                if not release.wait(5):
                    raise AssertionError("Timed out waiting for the workspace controls")
                return b"\x89PNG\r\n\x1a\ntile"

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                         cookies={SESSION_COOKIE: session}, headers={"Origin": ORIGIN}) as client:
                with patch("backend.app.api.routes_workbench._raster_tile", side_effect=slow_tile):
                    async with anyio.create_task_group() as tasks:
                        try:
                            for x in range(40):
                                tasks.start_soon(client.get, prefix + f"/runs/demo/rasters/demo/tiles/6/{x}/0.png")
                            with anyio.fail_after(2):
                                while len(started) < 4:
                                    await anyio.sleep(.01)
                                self.assertEqual((await client.get(prefix + "/assets")).status_code, 200)
                                self.assertEqual((await client.post("/api/auth/logout")).status_code, 200)
                                self.assertEqual((await client.get(prefix + "/assets")).status_code, 401)
                                self.assertEqual(len(started), 4)
                        finally:
                            release.set()
