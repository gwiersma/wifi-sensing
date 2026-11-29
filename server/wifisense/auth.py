"""Optional OpenID Connect login, sessions, API tokens and per-route access control.

With `auth.mode: none` nothing in this module is installed. With `auth.mode: oidc`
an ASGI middleware guards every HTTP route and the WebSocket; see `required_role`
for the access matrix.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import posixpath
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
from authlib.common.security import generate_token
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import KeySet, OctKey
from joserfc.jwt import JWTClaimsRegistry

from .config import Auth

log = logging.getLogger(__name__)

Role = Literal["viewer", "admin"]
Access = Literal["public", "node", "viewer", "admin"]
RANK = {"viewer": 1, "admin": 2}
SESSION_COOKIE = "wifisense_session"
FLOW_COOKIE = "wifisense_login"
FLOW_MAX_AGE = 600
CSRF_HEADER = "x-csrf-token"
TOKEN_HEADER = "x-api-token"
AUTH_HEADER = "X-Wifisense-Auth"     # Tells auth.js that a 401 came from the login check.
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ID_TOKEN_ALGS = {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
LEEWAY_S = 60
METADATA_TTL_S = 3600
JWKS_REFRESH_MIN_S = 30


class AuthError(Exception):
    """A login failed. The message is safe to show to the user."""


# ------------------------------------------------------------------ access policy
NODE_ROUTES = (re.compile(r"^/api/ota/node$"), re.compile(r"^/api/ota/image/[^/]+/[^/]+$"))
ADMIN_PAGES = re.compile(r"^/(?:flash|ota)(?:/.*)?$|^/static/(?:flash|ota)\.html$|^/static/firmware-[^/]*$|^/api/ota(?:/.*)?$")
PUBLIC_ROUTES = {("GET", "/healthz"), ("GET", "/auth/login"), ("GET", "/auth/callback"),
                 ("GET", "/auth/me"), ("GET", "/auth/logged-out")}


def normalize_path(path: str) -> str:
    """Collapse `//`, `.` and `..` the way the static file server would."""
    path = posixpath.normpath("/" + re.sub(r"/+", "/", path))
    return "/" + path.lstrip("/")


def required_role(method: str, path: str) -> Access:
    """Return who may call `method path`. Unknown routes fall to the strict default:
    reading needs a viewer, anything else an admin."""
    method = "GET" if method in ("HEAD", "WEBSOCKET") else method
    path = normalize_path(path)
    if (method, path) in PUBLIC_ROUTES:
        return "public"
    if any(p.match(path) for p in NODE_ROUTES):
        return "node"           # ESP32 nodes; ota.py checks the node token.
    if method == "POST" and path == "/auth/logout":
        return "viewer"
    if ADMIN_PAGES.match(path):
        return "admin"
    return "viewer" if method == "GET" else "admin"


# ---------------------------------------------------------------------- helpers
@dataclass(frozen=True)
class Principal:
    kind: Literal["session", "token"]
    name: str
    role: Role
    email: str = ""
    sid: str = ""
    csrf: str = ""
    exp: float = float("inf")

    def public(self) -> dict:
        return {"name": self.name, "email": self.email, "role": self.role, "via": self.kind}


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def safe_next(value: str | None) -> str:
    """Allow only local absolute paths as a post-login target (no open redirects)."""
    if value and re.fullmatch(r"/(?![/\\])[^\s\\]*", value) and not value.startswith("/auth/"):
        return value
    return "/"


def load_session_secret(auth: Auth, data_dir: str) -> str:
    """Return the configured secret, or a random one persisted (0600) in data_dir."""
    if auth.session_secret:
        return auth.session_secret
    path = Path(data_dir) / "session_secret"
    try:
        secret = path.read_text().strip()
        if len(secret) >= 32:
            return secret
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(48)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(secret)
    os.replace(tmp, path)
    log.info("Generated a new session secret in %s", path)
    return secret


def _header(scope: dict, name: bytes) -> str:
    for key, value in scope.get("headers", ()):
        if key == name:
            return value.decode("latin-1")
    return ""


def _cookie(scope: dict, name: str) -> str:
    for part in _header(scope, b"cookie").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return ""


# ------------------------------------------------------------------- OIDC client
class OidcClient:
    """Discovery, code exchange and ID token validation for one provider."""

    def __init__(self, auth: Auth, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = auth.oidc
        self.redirect_uri = f"{auth.public_base_url}/auth/callback"
        self.transport = transport
        self._meta: dict | None = None
        self._meta_at = 0.0
        self._keys: KeySet | None = None
        self._keys_at = 0.0

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, timeout=self.cfg.timeout_s, follow_redirects=False)

    async def _get_json(self, url: str, **kw) -> dict:
        async with self._client() as c:
            r = await c.get(url, headers={"Accept": "application/json", **kw.pop("headers", {})}, **kw)
        if r.status_code != 200:
            raise AuthError(f"The identity provider returned HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as e:
            raise AuthError("The identity provider returned invalid JSON") from e
        if not isinstance(data, dict):
            raise AuthError("The identity provider returned invalid JSON")
        return data

    async def metadata(self) -> dict:
        if self._meta and time.monotonic() - self._meta_at < METADATA_TTL_S:
            return self._meta
        url = self.cfg.issuer.rstrip("/") + "/.well-known/openid-configuration"
        meta = await self._get_json(url)
        if str(meta.get("issuer", "")).rstrip("/") != self.cfg.issuer.rstrip("/"):
            raise AuthError("The discovery document is for a different issuer")
        https = self.cfg.issuer.startswith("https://")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = meta.get(key)
            if not isinstance(value, str) or not value.startswith("https://" if https else ("https://", "http://")):
                raise AuthError(f"The discovery document has no valid {key}")
        self._meta, self._meta_at = meta, time.monotonic()
        return meta

    async def keys(self, refresh: bool = False) -> KeySet:
        now = time.monotonic()
        if self._keys is None or (refresh and now - self._keys_at >= JWKS_REFRESH_MIN_S):
            data = await self._get_json((await self.metadata())["jwks_uri"])
            try:
                self._keys = KeySet.import_key_set(data)
            except (JoseError, ValueError, TypeError, KeyError) as e:
                raise AuthError("The provider's JWKS is invalid") from e
            self._keys_at = now
        return self._keys

    async def authorization_url(self, state: str, nonce: str, verifier: str) -> str:
        meta = await self.metadata()
        query = urlencode({
            "response_type": "code", "client_id": self.cfg.client_id, "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.cfg.scopes), "state": state, "nonce": nonce,
            "code_challenge": create_s256_code_challenge(verifier), "code_challenge_method": "S256",
        })
        endpoint = meta["authorization_endpoint"]
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}"

    async def exchange(self, code: str, verifier: str) -> dict:
        meta = await self.metadata()
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                "code_verifier": verifier, "client_id": self.cfg.client_id}
        auth = None
        if self.cfg.client_secret:
            if self.cfg.token_endpoint_auth_method == "client_secret_basic":
                auth = httpx.BasicAuth(quote(self.cfg.client_id, safe=""), quote(self.cfg.client_secret, safe=""))
            else:
                data["client_secret"] = self.cfg.client_secret
        async with self._client() as c:
            r = await c.post(meta["token_endpoint"], data=data, auth=auth, headers={"Accept": "application/json"})
        if r.status_code != 200:
            log.warning("Token exchange failed with HTTP %d", r.status_code)
            raise AuthError("The identity provider rejected the login")
        try:
            tokens = r.json()
        except ValueError as e:
            raise AuthError("The identity provider returned invalid JSON") from e
        if not isinstance(tokens, dict) or not isinstance(tokens.get("id_token"), str):
            raise AuthError("The identity provider returned no ID token")
        return tokens

    async def validate_id_token(self, id_token: str, nonce: str) -> dict:
        meta = await self.metadata()
        supported = meta.get("id_token_signing_alg_values_supported") or ["RS256"]
        algs = sorted(ID_TOKEN_ALGS & set(supported)) or ["RS256"]
        try:
            try:
                token = jwt.decode(id_token, await self.keys(), algorithms=algs)
            except (JoseError, ValueError):
                # The provider may have rotated its keys: refetch the JWKS once and retry.
                token = jwt.decode(id_token, await self.keys(refresh=True), algorithms=algs)
        except (JoseError, ValueError) as e:
            raise AuthError("The ID token signature is invalid") from e
        claims = token.claims
        registry = JWTClaimsRegistry(
            leeway=LEEWAY_S,
            iss={"essential": True, "value": meta["issuer"]},
            aud={"essential": True, "value": self.cfg.client_id},
            sub={"essential": True},
            exp={"essential": True},
            iat={"essential": True},
            nonce={"essential": True, "value": nonce},
        )
        try:
            registry.validate(claims)
        except JoseError as e:
            raise AuthError("The ID token is invalid or expired") from e
        if not isinstance(claims.get("nonce"), str) or not hmac.compare_digest(claims["nonce"], nonce):
            raise AuthError("The ID token is invalid or expired")
        aud = claims["aud"]
        if (isinstance(aud, list) and len(aud) > 1 or "azp" in claims) and claims.get("azp") != self.cfg.client_id:
            raise AuthError("The ID token is for a different client")
        return claims

    async def userinfo(self, access_token: str | None) -> dict:
        meta = await self.metadata()
        url = meta.get("userinfo_endpoint")
        if not access_token or not isinstance(url, str) or not url.startswith(("https://", "http://")):
            return {}
        try:
            return await self._get_json(url, headers={"Authorization": f"Bearer {access_token}"})
        except (AuthError, httpx.HTTPError):
            log.warning("Could not read the userinfo endpoint; using ID token claims only")
            return {}

    async def logout_url(self, post_logout_redirect_uri: str, id_token: str | None) -> str | None:
        try:
            endpoint = (await self.metadata()).get("end_session_endpoint")
        except (AuthError, httpx.HTTPError):
            return None
        if not isinstance(endpoint, str) or not endpoint.startswith(("https://", "http://")):
            return None
        params = {"client_id": self.cfg.client_id, "post_logout_redirect_uri": post_logout_redirect_uri}
        if id_token:
            params["id_token_hint"] = id_token
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{urlencode(params)}"


# ---------------------------------------------------------------------- manager
def get_route_path(scope: dict) -> str:
    """The request path without the ASGI root_path (mount or ingress prefix).

    Same rules Starlette's router uses to match routes, so role checks always
    apply to the route that will actually handle the request. Kept here instead
    of importing Starlette's private helper. root_path comes from the server or
    mount configuration, never from client headers.
    """
    path = scope["path"]
    root_path = scope.get("root_path", "") or ""
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path):]
    return path


class AuthManager:
    """Holds the auth configuration, the signing keys and the OIDC client."""

    def __init__(self, auth: Auth, data_dir: str, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = auth
        secret = load_session_secret(auth, data_dir).encode()
        # Separate keys per purpose so a login-flow cookie can never pass as a session.
        self._session_key = OctKey.import_key(hmac.new(secret, b"wifisense session v1", hashlib.sha256).digest())
        self._flow_key = OctKey.import_key(hmac.new(secret, b"wifisense login flow v1", hashlib.sha256).digest())
        self._tokens = [(_digest(t.token), t.name, t.role) for t in auth.api_tokens]
        self.oidc = OidcClient(auth, transport)
        self.base = urlsplit(auth.public_base_url)
        self.base_origin = f"{self.base.scheme}://{self.base.netloc}".lower()
        self._revoked: dict[str, float] = {}
        self._id_tokens: dict[str, tuple[str, float]] = {}   # sid -> id_token for logout hints (memory only)

    # -------------------------------------------------------- signed cookies
    def _sign(self, key: OctKey, claims: dict) -> str:
        return jwt.encode({"alg": "HS256"}, claims, key)

    def _verify(self, key: OctKey, value: str, typ: str) -> dict | None:
        if not value or len(value) > 4096:
            return None
        try:
            claims = jwt.decode(value, key, algorithms=["HS256"]).claims
        except (JoseError, ValueError):
            return None
        if claims.get("typ") != typ or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] <= time.time():
            return None
        return claims

    def make_session(self, name: str, email: str, role: Role, id_token: str | None) -> tuple[str, Principal]:
        now = time.time()
        p = Principal("session", name, role, email, secrets.token_urlsafe(16), secrets.token_urlsafe(32),
                      now + self.cfg.session_max_age_s)
        if id_token:
            self._prune()
            self._id_tokens[p.sid] = (id_token, p.exp)
        return self._sign(self._session_key, {"typ": "session", "sid": p.sid, "name": name, "email": email,
                                              "role": role, "csrf": p.csrf, "iat": int(now), "exp": int(p.exp)}), p

    def session(self, value: str) -> Principal | None:
        c = self._verify(self._session_key, value, "session")
        if not c or c.get("role") not in RANK or not isinstance(c.get("sid"), str) or c["sid"] in self._revoked:
            return None
        return Principal("session", str(c.get("name", "")), c["role"], str(c.get("email", "")),
                         c["sid"], str(c.get("csrf", "")), float(c["exp"]))

    def revoke(self, p: Principal) -> str | None:
        self._prune()
        self._revoked[p.sid] = p.exp
        token = self._id_tokens.pop(p.sid, None)
        return token[0] if token else None

    def is_revoked(self, p: Principal) -> bool:
        return p.sid in self._revoked

    def _prune(self) -> None:
        now = time.time()
        for store in (self._revoked, self._id_tokens):
            for sid in [s for s, v in store.items() if (v if isinstance(v, float) else v[1]) <= now]:
                store.pop(sid, None)

    def make_flow(self, state: str, nonce: str, verifier: str, next_url: str) -> str:
        return self._sign(self._flow_key, {"typ": "flow", "state": state, "nonce": nonce, "verifier": verifier,
                                           "next": next_url, "exp": int(time.time()) + FLOW_MAX_AGE})

    def flow(self, value: str) -> dict | None:
        return self._verify(self._flow_key, value, "flow")

    # ----------------------------------------------------------- api tokens
    def api_token(self, presented: str) -> Principal | None:
        """Constant-time lookup: every configured token is compared, whatever matches."""
        if not presented or not self._tokens:
            return None
        digest = _digest(presented)
        found = None
        for expected, name, role in self._tokens:
            if hmac.compare_digest(digest, expected):
                found = Principal("token", name, role)
        return found

    # ---------------------------------------------------------------- roles
    def role_for(self, claims: dict) -> Role | None:
        o = self.cfg.oidc
        groups = claims.get(o.groups_claim) or []
        if isinstance(groups, str):
            groups = [groups]
        groups = {g for g in groups if isinstance(g, str)} if isinstance(groups, list) else set()
        email = claims.get("email") if claims.get("email_verified") is True else None
        email = email.strip().lower() if isinstance(email, str) else None

        def match(group_list: list[str], emails: list[str]) -> bool:
            return bool(groups & set(group_list)) or (email is not None and email in {e.strip().lower() for e in emails})
        if match(o.allowed_groups, o.allowed_emails):
            return "admin"
        if match(o.viewer_groups, o.viewer_emails):
            return "viewer"
        return None if o.default_role == "none" else o.default_role

    # ---------------------------------------------------------- request view
    def local_url(self, scope: dict, path: str) -> str:
        """Apply the ASGI mount or the configured public path for a prefix-stripping proxy."""
        prefix = (scope.get("root_path") or self.base.path).strip("/")
        if not prefix:
            return path
        if {".", ".."}.intersection(unquote(urlsplit(path).path).split("/")):
            path = "/"
        return "/" + quote(prefix, safe="/%") + path

    def origin(self, scope: dict) -> str:
        """The origin the client used, honouring X-Forwarded-* only with trust_proxy."""
        scheme = scope.get("scheme", "http")
        host = _header(scope, b"host")
        if self.cfg.trust_proxy:
            scheme = _header(scope, b"x-forwarded-proto").split(",")[0].strip() or scheme
            host = _header(scope, b"x-forwarded-host").split(",")[0].strip() or host
        scheme = {"ws": "http", "wss": "https"}.get(scheme, scheme)
        return f"{scheme}://{host}".lower()

    def secure(self, scope: dict) -> bool:
        return self.base.scheme == "https" or self.origin(scope).startswith("https://")

    def origin_allowed(self, scope: dict) -> bool:
        origin = _header(scope, b"origin")
        if not origin:
            referer = _header(scope, b"referer")
            if not referer:
                return True     # Non-browser clients; the CSRF token still has to match.
            parts = urlsplit(referer)
            origin = f"{parts.scheme}://{parts.netloc}"
        return origin.lower() in {self.base_origin, self.origin(scope)}

    def principal(self, scope: dict) -> tuple[Principal | None, bool]:
        """Return (principal, bad_credentials). Bearer tokens that are not API tokens are
        ignored here because /api/ota uses the Authorization header for its own token."""
        if presented := _header(scope, TOKEN_HEADER.encode()):
            p = self.api_token(presented)
            return p, p is None
        authz = _header(scope, b"authorization")
        if authz[:7].lower() == "bearer " and (p := self.api_token(authz[7:].strip())):
            return p, False
        return self.session(_cookie(scope, SESSION_COOKIE)), False


# ------------------------------------------------------------------- middleware
def _json(status: int, detail: str, extra: dict | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status, headers={"Cache-Control": "no-store", **(extra or {})})


class AuthMiddleware:
    """Pure ASGI middleware so the WebSocket is checked before it is accepted."""

    def __init__(self, app, manager: AuthManager):
        self.app = app
        self.auth = manager

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        ws = scope["type"] == "websocket"
        method = "WEBSOCKET" if ws else scope["method"].upper()
        path = get_route_path(scope)
        access = required_role(method, path)
        p, bad = self.auth.principal(scope)
        scope.setdefault("state", {})["principal"] = p
        if access in ("public", "node"):
            return await self.app(scope, receive, send)

        denial: tuple[int, str] | None = None
        if bad:
            denial = (401, "Invalid API token")
        elif p is None:
            denial = (401, "Authentication required")
        elif RANK[p.role] < RANK[access]:
            denial = (403, "This requires the admin role")
        elif p.kind == "session" and (ws or method not in SAFE_METHODS) and not self.auth.origin_allowed(scope):
            denial = (403, "Cross-origin request blocked")
        elif p.kind == "session" and not ws and method not in SAFE_METHODS and not (
                (sent := _header(scope, CSRF_HEADER.encode())) and hmac.compare_digest(sent, p.csrf)):
            denial = (403, "Missing or invalid CSRF token")

        if denial:
            status, detail = denial
            if ws:
                return await send({"type": "websocket.close", "code": 1008, "reason": detail})
            if status == 401 and not bad and method == "GET" and "text/html" in _header(scope, b"accept") \
                    and not path.startswith("/api/"):
                query = scope.get("query_string", b"").decode("latin-1")
                target = path + (f"?{query}" if query else "")
                login_url = self.auth.local_url(scope, "/auth/login")
                response = RedirectResponse(login_url + "?" + urlencode({"next": safe_next(target)}), 303)
            else:
                response = _json(status, detail, {AUTH_HEADER: "login-required"} if status == 401 else None)
            return await response(scope, receive, send)

        if ws and p.kind == "session":
            send = self._expiring_send(send, p)
        return await self.app(scope, receive, send)

    def _expiring_send(self, send, p: Principal):
        """Close a live WebSocket once its session expires or is logged out."""
        closed = False

        async def wrapped(message):
            nonlocal closed
            if closed:
                return
            if message["type"] == "websocket.send" and (time.time() >= p.exp or self.auth.is_revoked(p)):
                closed = True
                return await send({"type": "websocket.close", "code": 1008, "reason": "Session expired"})
            return await send(message)
        return wrapped


# ---------------------------------------------------------------------- routes
def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width'>"
        f"<title>{html.escape(title)}</title><link rel=stylesheet href='../static/style.css'></head>"
        f"<body><main class=installer><h1>{html.escape(title)}</h1>{body}</main></body></html>",
        status, headers={"Cache-Control": "no-store"})


def router(manager: AuthManager) -> APIRouter:
    api = APIRouter(prefix="/auth", include_in_schema=False)

    def set_cookie(response, request: Request, name: str, value: str, max_age: int) -> None:
        response.set_cookie(name, value, max_age=max_age, path="/", httponly=True,
                            secure=manager.secure(request.scope), samesite="lax")

    def clear_cookie(response, request: Request, name: str) -> None:
        response.delete_cookie(name, path="/", httponly=True, secure=manager.secure(request.scope), samesite="lax")

    def failed(request: Request, message: str, status: int = 400) -> HTMLResponse:
        response = _page("Sign-in failed", f"<p>{html.escape(message)}</p><p><a href='login'>Try again</a></p>",
                         status)
        clear_cookie(response, request, FLOW_COOKIE)
        return response

    @api.get("/login")
    async def login(request: Request, next: str | None = None):
        state, nonce, verifier = generate_token(32), generate_token(32), generate_token(64)
        try:
            url = await manager.oidc.authorization_url(state, nonce, verifier)
        except (AuthError, httpx.HTTPError) as e:
            log.warning("OIDC discovery failed: %s", e)
            return _page("Sign-in unavailable", "<p>The identity provider cannot be reached.</p>", 502)
        response = RedirectResponse(url, 302, headers={"Cache-Control": "no-store"})
        set_cookie(response, request, FLOW_COOKIE, manager.make_flow(state, nonce, verifier, safe_next(next)),
                   FLOW_MAX_AGE)
        return response

    @api.get("/callback")
    async def callback(request: Request, code: str | None = None, state: str | None = None,
                       error: str | None = None):
        flow = manager.flow(request.cookies.get(FLOW_COOKIE, ""))
        if error:
            return failed(request, f"The identity provider reported: {error[:200]}")
        if not flow or not state or not code or not hmac.compare_digest(state, str(flow.get("state", ""))):
            return failed(request, "The sign-in request expired or did not match. Please try again.")
        try:
            tokens = await manager.oidc.exchange(code, flow["verifier"])
            claims = await manager.oidc.validate_id_token(tokens["id_token"], flow["nonce"])
            info = await manager.oidc.userinfo(tokens.get("access_token"))
        except AuthError as e:
            log.warning("OIDC login rejected: %s", e)
            return failed(request, str(e), 401)
        except httpx.HTTPError as e:
            log.warning("OIDC provider unreachable: %s", type(e).__name__)
            return failed(request, "The identity provider cannot be reached.", 502)
        if info and info.get("sub") == claims["sub"]:
            claims = {**info, **claims, manager.cfg.oidc.groups_claim:
                      claims.get(manager.cfg.oidc.groups_claim) or info.get(manager.cfg.oidc.groups_claim)}
        name = str(claims.get("name") or claims.get("preferred_username") or claims.get("email")
                   or claims["sub"])[:128]
        role = manager.role_for(claims)
        if role is None:
            log.warning("OIDC user %r has no role in wifisense", name)
            return failed(request, "Your account is not allowed to use WiFi Sensing.", 403)
        value, _ = manager.make_session(name, str(claims.get("email") or "")[:256], role, tokens["id_token"])
        log.info("User %r signed in as %s", name, role)
        target = manager.local_url(request.scope, safe_next(flow.get("next")))
        response = RedirectResponse(target, 303, headers={"Cache-Control": "no-store"})
        set_cookie(response, request, SESSION_COOKIE, value, manager.cfg.session_max_age_s)
        clear_cookie(response, request, FLOW_COOKIE)
        return response

    @api.get("/me")
    async def me(request: Request):
        p: Principal | None = request.scope.get("state", {}).get("principal")
        body = {"mode": "oidc", "user": p.public() if p else None}
        if p and p.kind == "session":
            body["csrf_token"] = p.csrf
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @api.post("/logout")
    async def logout(request: Request):
        p: Principal | None = request.scope.get("state", {}).get("principal")
        if p is None or p.kind != "session":
            raise HTTPException(400, "Not signed in with a browser session")
        id_token = manager.revoke(p)
        url = await manager.oidc.logout_url(f"{manager.cfg.public_base_url}/auth/logged-out", id_token)
        target = url or manager.local_url(request.scope, "/auth/logged-out")
        response = JSONResponse({"logout_url": target}, headers={"Cache-Control": "no-store"})
        clear_cookie(response, request, SESSION_COOKIE)
        log.info("User %r signed out", p.name)
        return response

    @api.get("/logged-out")
    async def logged_out():
        return _page("Signed out", "<p>You are signed out of WiFi Sensing.</p><p><a href='../'>Sign in again</a></p>")

    return api


def install(app, manager: AuthManager) -> None:
    app.include_router(router(manager))
    app.add_middleware(AuthMiddleware, manager=manager)
    app.state.auth = manager

