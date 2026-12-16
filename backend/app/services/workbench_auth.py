"""Google account, OAuth grants and account/project workspace storage."""

import base64
import hashlib
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import time
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token

from backend.app.core.config import _project_root
from backend.app.core.errors import WorkflowError

IDENTITY = "openid email profile"
EARTH = "https://www.googleapis.com/auth/earthengine.readonly"
PROJECTS = "https://www.googleapis.com/auth/cloudplatformprojects.readonly"
COMBINED = "earth_projects"
GRANT_SCOPES = {"earth": {EARTH}, "projects": {PROJECTS}, COMBINED: {EARTH, PROJECTS}}
AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
SESSION_COOKIE = "gee_workbench_session"
OAUTH_COOKIE = "gee_workbench_oauth"
SESSION_LIFETIME = 7 * 24 * 3600
STATE_LIFETIME = 600


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class GoogleConfig:
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str
    cipher: Fernet = field(repr=False)

    @property
    def origin(self) -> str:
        uri = urlsplit(self.redirect_uri)
        return f"{uri.scheme}://{uri.netloc}"

    @property
    def secure(self) -> bool:
        return self.origin.startswith("https://")

    @classmethod
    def from_env(cls):
        mode = os.getenv("WORKBENCH_AUTH_MODE", "local")
        if mode == "local":
            return None
        if mode != "google":
            raise RuntimeError("WORKBENCH_AUTH_MODE must be local or google.")
        names = ("WORKBENCH_GOOGLE_CLIENT_ID", "WORKBENCH_GOOGLE_CLIENT_SECRET",
                 "WORKBENCH_GOOGLE_REDIRECT_URI", "WORKBENCH_TOKEN_KEY")
        values = [os.getenv(name, "").strip() for name in names]
        if missing := [name for name, value in zip(names, values) if not value]:
            raise RuntimeError("Missing Google workbench settings: " + ", ".join(missing))
        url = urlsplit(values[2])
        if (not url.hostname or url.username or url.password or url.query or url.fragment
                or url.path != "/api/auth/google/callback"
                or not (url.scheme == "https" or url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"})):
            raise RuntimeError("Set the Google callback to HTTPS or loopback HTTP at /api/auth/google/callback.")
        return cls(*values[:3], Fernet(values[3].encode()))


@dataclass(frozen=True)
class WorkspaceAccess:
    id: str
    account_id: str
    project_id: str
    display_name: str
    can_compute: bool
    can_map: bool


class AccountStore:
    def __init__(self, config: GoogleConfig, directory: Path | None = None):
        self.config = config
        self.directory = directory or _project_root() / "data" / "accounts"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._token_lock = Lock()
        self._cached_token = lru_cache(maxsize=256)(self._load_token)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts (
                    id TEXT PRIMARY KEY, google_sub TEXT NOT NULL UNIQUE,
                    email TEXT NOT NULL, name TEXT NOT NULL, last_workspace TEXT
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    digest TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id), expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS oauth_attempts (
                    digest TEXT PRIMARY KEY, verifier TEXT NOT NULL, nonce TEXT NOT NULL,
                    kind TEXT NOT NULL, account_id TEXT, expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS grants (
                    account_id TEXT NOT NULL REFERENCES accounts(id), kind TEXT NOT NULL, payload BLOB NOT NULL,
                    PRIMARY KEY(account_id, kind)
                );
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id), project_id TEXT NOT NULL,
                    display_name TEXT NOT NULL, can_compute INTEGER NOT NULL, can_map INTEGER NOT NULL,
                    UNIQUE(account_id, project_id)
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.directory / "identity.sqlite3")
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            with db:
                yield db
        finally:
            db.close()

    def account(self, session: str | None):
        if not session:
            return None
        with self.connect() as db:
            return db.execute("""SELECT a.* FROM accounts a JOIN sessions s ON a.id=s.account_id
                                 WHERE s.digest=? AND s.expires>?""", (_hash(session), int(time()))).fetchone()

    def login(self, identity: dict, previous_session: str | None) -> str:
        session = secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("""INSERT INTO accounts VALUES (?, ?, ?, ?, NULL)
                          ON CONFLICT(google_sub) DO UPDATE SET email=excluded.email, name=excluded.name""",
                       (secrets.token_hex(16), identity["sub"], identity.get("email", ""), identity.get("name", "")))
            account = db.execute("SELECT id FROM accounts WHERE google_sub=?", (identity["sub"],)).fetchone()
            db.execute("DELETE FROM sessions WHERE expires<=? OR digest=?", (int(time()), _hash(previous_session or "")))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                       (_hash(session), account["id"], int(time()) + SESSION_LIFETIME))
        return session

    def logout(self, session: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE digest=?", (_hash(session),))

    def start_oauth(self, kind: str, account, *, consent: bool = False) -> tuple[str, str]:
        state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        with self.connect() as db:
            db.execute("DELETE FROM oauth_attempts WHERE expires<=?", (int(time()),))
            db.execute("INSERT INTO oauth_attempts VALUES (?, ?, ?, ?, ?, ?)",
                       (_hash(state), verifier, nonce, kind, account["id"] if account else None,
                        int(time()) + STATE_LIFETIME))
        scope = {"connect": f"{EARTH} {PROJECTS}", "earth": f"{EARTH} {PROJECTS}", "projects": PROJECTS}.get(kind)
        params = {"client_id": self.config.client_id, "redirect_uri": self.config.redirect_uri,
                  "response_type": "code", "scope": IDENTITY + (f" {scope}" if scope else ""),
                  "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256"}
        if scope:
            params["access_type"] = "offline"
            params["include_granted_scopes"] = "true"
        if kind in {"login", "connect"}:
            params["prompt"] = "select_account"
        else:
            params["login_hint"] = account["google_sub"]
            if consent:
                params["prompt"] = "consent"
        return state, f"{AUTHORIZE}?{urlencode(params)}"

    def consume_oauth(self, state: str):
        with self.connect() as db:
            return db.execute("DELETE FROM oauth_attempts WHERE digest=? AND expires>? RETURNING *",
                              (_hash(state), int(time()))).fetchone()

    def exchange(self, code: str, attempt) -> tuple[dict, dict]:
        try:
            response = httpx.post(TOKEN, data={"grant_type": "authorization_code", "code": code,
                                  "client_id": self.config.client_id, "client_secret": self.config.client_secret,
                                  "redirect_uri": self.config.redirect_uri, "code_verifier": attempt["verifier"]}, timeout=12)
            response.raise_for_status()
            tokens = response.json()
            identity = id_token.verify_oauth2_token(tokens["id_token"], GoogleRequest(), self.config.client_id)
            if not secrets.compare_digest(str(identity.get("nonce", "")), attempt["nonce"]) or not identity.get("sub"):
                raise ValueError("OAuth nonce or identity mismatch")
            return identity, tokens
        except (httpx.HTTPError, GoogleAuthError, KeyError, ValueError) as exc:
            raise WorkflowError("google_exchange_failed", "Google 授权未能完成，请重试。", 502) from exc

    def has_grant(self, account_id: str, kind: str) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM grants WHERE account_id=? AND kind IN (?, ?)",
                              (account_id, kind, COMBINED)).fetchone() is not None

    def save_grant(self, account_id: str, kind: str, tokens: dict) -> None:
        granted = set(tokens.get("scope", "").split())
        if not GRANT_SCOPES[kind] <= granted:
            raise WorkflowError("google_scope_missing", "尚未授予所需的 Google 权限。", 403)
        if GRANT_SCOPES[COMBINED] <= granted:
            kind = COMBINED
        with self._token_lock, self.connect() as db:
            refresh = tokens.get("refresh_token")
            if not refresh:
                row = db.execute("SELECT payload FROM grants WHERE account_id=? AND kind=?", (account_id, kind)).fetchone()
                if row:
                    refresh = self._decrypt(row["payload"]).get("refresh_token")
            # A previously approved account can receive an access token alone.
            # Use it immediately and request renewed consent only when it expires.
            self._store_grant(db, account_id, kind, tokens, refresh)
            self._cached_token.cache_clear()

    def _decrypt(self, payload: bytes) -> dict:
        try:
            return json.loads(self.config.cipher.decrypt(payload))
        except (InvalidToken, ValueError) as exc:
            raise WorkflowError("gee_reconnect", "无法读取旧授权，请重新连接 Google。", 401) from exc

    def _store_grant(self, db, account_id: str, kind: str, tokens: dict, refresh: str | None):
        payload = self.config.cipher.encrypt(json.dumps({
            "refresh_token": refresh, "access_token": tokens["access_token"],
            "expires_at": int(time()) + int(tokens["expires_in"]),
        }).encode())
        db.execute("""INSERT INTO grants VALUES (?, ?, ?)
                      ON CONFLICT(account_id, kind) DO UPDATE SET payload=excluded.payload""", (account_id, kind, payload))

    def access_token(self, account_id: str, kind: str) -> str:
        with self._token_lock:
            token, expiry = self._cached_token(account_id, kind)
            if expiry <= time() + 90:
                self._cached_token.cache_clear()
                token, _ = self._cached_token(account_id, kind)
            return token

    def _load_token(self, account_id: str, kind: str) -> tuple[str, int]:
        with self.connect() as db:
            rows = db.execute("SELECT kind, payload FROM grants WHERE account_id=? AND kind IN (?, ?) "
                              "ORDER BY kind=? DESC", (account_id, kind, COMBINED, COMBINED)).fetchall()
        expired = []
        for row in rows:
            grant = self._decrypt(row["payload"])
            if grant["expires_at"] > time() + 90:
                return grant["access_token"], grant["expires_at"]
            expired.append((row, grant))
        for row, grant in expired:
            refreshed = self._refresh_grant(account_id, row, grant)
            if refreshed:
                return refreshed
        raise WorkflowError("gee_reconnect", "Google 授权已失效，请重新连接。", 401)

    def _refresh_grant(self, account_id: str, row, grant: dict) -> tuple[str, int] | None:
        kind = row["kind"]
        try:
            if grant["refresh_token"]:
                response = httpx.post(TOKEN, data={"grant_type": "refresh_token", "refresh_token": grant["refresh_token"],
                                      "client_id": self.config.client_id, "client_secret": self.config.client_secret}, timeout=12)
                if response.status_code not in {400, 401} or response.json().get("error") != "invalid_grant":
                    response.raise_for_status()
                    refreshed = response.json()
                    if "scope" not in refreshed or GRANT_SCOPES[kind] <= set(refreshed["scope"].split()):
                        with self.connect() as db:
                            self._store_grant(db, account_id, kind, refreshed,
                                              refreshed.get("refresh_token") or grant["refresh_token"])
                        return refreshed["access_token"], int(time()) + int(refreshed["expires_in"])
            with self.connect() as db:
                db.execute("DELETE FROM grants WHERE account_id=? AND kind=? AND payload=?",
                           (account_id, kind, row["payload"]))
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise WorkflowError("google_connection", "暂时无法连接 Google，请稍后重试。", 503) from exc
        return None

    @staticmethod
    def _access(row) -> WorkspaceAccess:
        return WorkspaceAccess(row["id"], row["account_id"], row["project_id"], row["display_name"],
                               bool(row["can_compute"]), bool(row["can_map"]))

    def workspace(self, account_id: str, workspace_id: str) -> WorkspaceAccess | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM workspaces WHERE account_id=? AND id=?", (account_id, workspace_id)).fetchone()
        return self._access(row) if row else None

    def projects(self, account_id: str) -> list[WorkspaceAccess]:
        with self.connect() as db:
            return [self._access(row) for row in db.execute(
                "SELECT * FROM workspaces WHERE account_id=? ORDER BY display_name, project_id", (account_id,))]

    def activate_workspace(self, account_id: str, workspace_id: str) -> WorkspaceAccess | None:
        with self.connect() as db:
            row = db.execute("SELECT * FROM workspaces WHERE account_id=? AND id=?", (account_id, workspace_id)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE accounts SET last_workspace=? WHERE id=?", (workspace_id, account_id))
        return self._access(row)

    def connect_project(self, account_id: str, project_id: str, name: str, can_map: bool, *, select: bool = True) -> WorkspaceAccess:
        with self.connect() as db:
            row = db.execute("""INSERT INTO workspaces VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(account_id, project_id) DO UPDATE SET
                  display_name=excluded.display_name, can_compute=1, can_map=excluded.can_map RETURNING *""",
                             (secrets.token_hex(16), account_id, project_id, name, can_map)).fetchone()
            if select:
                db.execute("UPDATE accounts SET last_workspace=? WHERE id=?", (row["id"], account_id))
        return self._access(row)

    def database_path(self, workspace: WorkspaceAccess) -> Path:
        return self.directory / "workspaces" / (workspace.id + ".sqlite3")
