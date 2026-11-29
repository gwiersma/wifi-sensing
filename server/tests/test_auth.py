"""OIDC login, sessions, CSRF, API tokens and the route/role matrix (issue #40)."""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import stat
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import OctKey, RSAKey
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.websockets import WebSocketDisconnect

from wifisense import auth as auth_mod
from wifisense.auth import AuthManager, required_role
from wifisense.config import Config
from wifisense.engine import Engine
from wifisense.web import Hub, create_app

ISSUER = "https://idp.test/application/o/wifisense/"
CLIENT_ID = "wifisense"
CLIENT_SECRET = "s3cret/with:odd chars"
BASE = "http://testserver"
ADMIN_TOKEN = "adm-" + "A" * 40
VIEWER_TOKEN = "view-" + "B" * 40
KEY = RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)
OTHER_KEY = RSAKey.generate_key(2048, parameters={"kid": "k1"}, private=True)


class Provider:
    """A tiny OIDC provider behind httpx.MockTransport."""

    def __init__(self):
        self.users: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}
        self.overrides: dict = {}
        self.sign_with = KEY
        self.header = {"alg": "RS256", "kid": "k1"}
        self.discovery_issuer = ISSUER
        self.end_session = True
        self.token_requests: list[httpx.Request] = []
        self.jwks_fetches = 0

    def issue_code(self, user: str, authorize_url: str) -> str:
        q = {k: v[0] for k, v in parse_qs(urlsplit(authorize_url).query).items()}
        code = f"code-{len(self.codes)}"
        self.codes[code] = {"user": user, **q}
        return code

    def id_token(self, entry: dict) -> str:
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": entry["user"], "iat": now, "exp": now + 300,
                  "nonce": entry["nonce"], **self.users[entry["user"]], **self.overrides}
        claims = {k: v for k, v in claims.items() if v is not None}
        return jwt.encode(self.header, claims, self.sign_with)

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == ISSUER + ".well-known/openid-configuration":
            meta = {"issuer": self.discovery_issuer, "authorization_endpoint": "https://idp.test/authorize",
                    "token_endpoint": "https://idp.test/token", "jwks_uri": "https://idp.test/jwks",
                    "userinfo_endpoint": "https://idp.test/userinfo",
                    "id_token_signing_alg_values_supported": ["RS256"]}
            if self.end_session:
                meta["end_session_endpoint"] = "https://idp.test/logout"
            return httpx.Response(200, json=meta)
        if url == "https://idp.test/jwks":
            self.jwks_fetches += 1
            return httpx.Response(200, json={"keys": [KEY.as_dict(private=False)]})
        if url == "https://idp.test/token":
            self.token_requests.append(request)
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            entry = self.codes.pop(form.get("code"), None)
            expected = "Basic " + base64.b64encode(b"wifisense:s3cret%2Fwith%3Aodd%20chars").decode()
            if (entry is None or request.headers.get("authorization") != expected
                    or form.get("redirect_uri") != entry["redirect_uri"]):
                return httpx.Response(400, json={"error": "invalid_grant"})
            challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=")
            if challenge.decode() != entry["code_challenge"] or entry["code_challenge_method"] != "S256":
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "PKCE"})
            return httpx.Response(200, json={"access_token": f"at-{entry['user']}", "token_type": "Bearer",
                                             "id_token": self.id_token(entry)})
        if url == "https://idp.test/userinfo":
            user = request.headers["authorization"].removeprefix("Bearer at-")
            return httpx.Response(200, json={"sub": user, **self.users.get(user, {})})
        return httpx.Response(404)


def make_config(tmp_path, **auth):
    oidc = {"issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
            "allowed_groups": ["wifisense-admins"], "viewer_groups": ["wifisense-viewers"],
            "allowed_emails": ["boss@example.com"], **auth.pop("oidc", {})}
    return Config.model_validate({
        "data_dir": str(tmp_path),
        "rooms": [{"name": "Study", "nodes": [{"id": "a", "mac": "00:11:22:33:44:55", "x": 0, "y": 0}]}],
        "auth": {"mode": "oidc", "public_base_url": BASE, "oidc": oidc,
                 "api_tokens": [{"name": "script-admin", "token": ADMIN_TOKEN, "role": "admin"},
                                {"name": "script-viewer", "token": VIEWER_TOKEN, "role": "viewer"}],
                 **auth},
    })


@pytest.fixture
def provider():
    p = Provider()
    p.users = {
        "alice": {"name": "Alice", "email": "alice@example.com", "email_verified": True, "groups": ["wifisense-admins"]},
        "victor": {"name": "Victor", "groups": ["wifisense-viewers", "family"]},
        "mallory": {"name": "Mallory", "groups": ["other"]},
        "boss": {"name": "Boss", "email": "Boss@Example.com", "email_verified": True},
        "unverified": {"name": "Unverified", "email": "boss@example.com", "email_verified": False},
    }
    return p


def build(tmp_path, provider, **auth):
    cfg = make_config(tmp_path, **auth)
    engine = Engine(cfg)
    manager = AuthManager(cfg.auth, cfg.data_dir, transport=httpx.MockTransport(provider.handler))
    app = create_app(engine, Hub(), auth=manager)
    return app, manager


@pytest.fixture
def app(tmp_path, provider):
    return build(tmp_path, provider)[0]


def client_for(app, base_url=BASE):
    return TestClient(app, base_url=base_url, follow_redirects=False)


def login(client, provider, user, next_url="/") -> httpx.Response:
    r = client.get("/auth/login", params={"next": next_url})
    assert r.status_code == 302, r.text
    location = r.headers["location"]
    code = provider.issue_code(user, location)
    state = parse_qs(urlsplit(location).query)["state"][0]
    return client.get("/auth/callback", params={"code": code, "state": state})


def signed_in(app, provider, user) -> tuple[TestClient, str]:
    client = client_for(app)
    r = login(client, provider, user)
    assert r.status_code == 303, r.text
    csrf = client.get("/auth/me").json()["csrf_token"]
    return client, csrf


# ------------------------------------------------------------------ OIDC flow
def test_login_uses_pkce_state_nonce_and_sets_a_session(app, provider):
    client = client_for(app)
    r = client.get("/auth/login", params={"next": "/flash?x=1"})
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert r.headers["location"].startswith("https://idp.test/authorize?")
    assert q["response_type"] == ["code"] and q["client_id"] == [CLIENT_ID]
    assert q["redirect_uri"] == [f"{BASE}/auth/callback"]
    assert q["code_challenge_method"] == ["S256"] and len(q["code_challenge"][0]) == 43
    assert len(q["state"][0]) >= 32 and len(q["nonce"][0]) >= 32 and q["state"] != q["nonce"]
    assert q["scope"] == ["openid profile email groups"]
    flow_cookie = r.headers["set-cookie"].lower()
    assert "httponly" in flow_cookie and "samesite=lax" in flow_cookie

    code = provider.issue_code("alice", r.headers["location"])
    r = client.get("/auth/callback", params={"code": code, "state": q["state"][0]})
    assert r.status_code == 303 and r.headers["location"] == "/flash?x=1"
    cookies = r.headers.get_list("set-cookie")
    session = next(c for c in cookies if c.startswith("wifisense_session="))
    assert "HttpOnly" in session and "SameSite=lax" in session and "Max-Age=43200" in session
    assert "Secure" not in session    # Plain-HTTP base URL in this test.
    me = client.get("/auth/me").json()
    assert me["user"] == {"name": "Alice", "email": "alice@example.com", "role": "admin", "via": "session"}
    assert client.get("/api/state").status_code == 200
    assert len(provider.token_requests) == 1


def test_secure_cookie_when_public_url_is_https(tmp_path, provider):
    app, _ = build(tmp_path, provider, public_base_url="https://wifisense.example.com")
    client = client_for(app, "https://wifisense.example.com")
    r = login(client, provider, "alice")
    session = next(c for c in r.headers.get_list("set-cookie") if c.startswith("wifisense_session="))
    assert "Secure" in session and "HttpOnly" in session and "SameSite=lax" in session
    r = client.get("/auth/login")
    assert "Secure" in r.headers["set-cookie"]


@pytest.mark.parametrize("override", [
    {"iss": "https://evil.test/"},
    {"aud": "someone-else"},
    {"aud": ["someone-else", "another"]},
    {"aud": [CLIENT_ID, "other"], "azp": "other"},
    {"nonce": "not-the-nonce"},
    {"nonce": None},
    {"exp": int(time.time()) - 3600},
    {"iat": None},
    {"sub": None},
], ids=["iss", "aud", "aud-list", "azp", "nonce", "no-nonce", "expired", "no-iat", "no-sub"])
def test_invalid_id_tokens_are_rejected(app, provider, override):
    provider.overrides = override
    client = client_for(app)
    r = login(client, provider, "alice")
    assert r.status_code == 401
    assert "wifisense_session=" not in str(r.headers.get_list("set-cookie")).replace('wifisense_session=""', "")
    assert client.get("/auth/me").json()["user"] is None


def test_bad_signature_is_rejected(tmp_path, provider):
    app, manager = build(tmp_path, provider)
    assert login(client_for(app), provider, "alice").status_code == 303
    manager.oidc._keys_at -= 3600       # An old JWKS cache may be refreshed (key rotation)...
    provider.sign_with = OTHER_KEY      # ...but a token signed by another key (same kid) still fails.
    r = login(client_for(app), provider, "alice")
    assert r.status_code == 401 and "signature" in r.text
    assert provider.jwks_fetches == 2
    # Refetching is rate limited, so bad tokens cannot hammer the provider.
    assert login(client_for(app), provider, "alice").status_code == 401
    assert provider.jwks_fetches == 2


@pytest.mark.parametrize("header,key", [
    ({"alg": "HS256", "kid": "k1"}, OctKey.import_key(b"x" * 32)),
    ({"alg": "RS256", "kid": "unknown"}, KEY),
], ids=["hs256-confusion", "unknown-kid"])
def test_wrong_algorithm_or_key_is_rejected(app, provider, header, key):
    provider.header, provider.sign_with = header, key
    assert login(client_for(app), provider, "alice").status_code == 401


def test_alg_none_is_rejected(app, provider, monkeypatch):
    def unsigned(entry):
        now = int(time.time())
        claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": "alice", "iat": now, "exp": now + 300,
                  "nonce": entry["nonce"], "groups": ["wifisense-admins"]}
        enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
        return f"{enc({'alg': 'none'})}.{enc(claims)}."
    monkeypatch.setattr(provider, "id_token", unsigned)
    assert login(client_for(app), provider, "alice").status_code == 401


def test_discovery_for_another_issuer_is_rejected(app, provider):
    provider.discovery_issuer = "https://evil.test/"
    r = client_for(app).get("/auth/login")
    assert r.status_code == 502 and "location" not in r.headers


def test_state_must_match_the_login_cookie(app, provider):
    client = client_for(app)
    r = client.get("/auth/login")
    code = provider.issue_code("alice", r.headers["location"])
    assert client.get("/auth/callback", params={"code": code, "state": "forged"}).status_code == 400
    # Without the flow cookie (e.g. a login started in another browser).
    other = client_for(app)
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    assert other.get("/auth/callback", params={"code": code, "state": state}).status_code == 400
    # Provider-reported errors are shown escaped.
    r = client.get("/auth/callback", params={"error": "<script>x</script>"})
    assert r.status_code == 400 and "<script>x" not in r.text


def test_tampered_login_cookie_is_rejected(app, provider):
    client = client_for(app)
    r = client.get("/auth/login")
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    code = provider.issue_code("alice", r.headers["location"])
    value = client.cookies["wifisense_login"]
    client.cookies.set("wifisense_login", value[:-4] + ("AAAA" if not value.endswith("AAAA") else "BBBB"))
    assert client.get("/auth/callback", params={"code": code, "state": state}).status_code == 400


def test_open_redirects_are_neutralised(app, provider):
    for target in ("//evil.com/x", "https://evil.com", "/\\evil.com", "javascript:alert(1)", "/auth/logout"):
        client = client_for(app)
        assert login(client, provider, "alice", target).headers["location"] == "/"


# ------------------------------------------------------------------- roles
@pytest.mark.parametrize("user,role", [("alice", "admin"), ("boss", "admin"), ("victor", "viewer")])
def test_roles_from_groups_and_emails(app, provider, user, role):
    client, _ = signed_in(app, provider, user)
    assert client.get("/auth/me").json()["user"]["role"] == role


@pytest.mark.parametrize("user", ["mallory", "unverified"])
def test_users_without_a_role_get_no_session(app, provider, user):
    client = client_for(app)
    r = login(client, provider, user)
    assert r.status_code == 403
    assert client.get("/auth/me").json()["user"] is None


def test_default_role_and_userinfo_groups(tmp_path, provider):
    app, _ = build(tmp_path, provider, oidc={"default_role": "viewer"})
    client, _ = signed_in(app, provider, "mallory")
    assert client.get("/auth/me").json()["user"]["role"] == "viewer"
    # Groups only in userinfo still count (some providers omit them from the ID token).
    provider.overrides = {"groups": None}
    client, _ = signed_in(app, provider, "alice")
    assert client.get("/auth/me").json()["user"]["role"] == "admin"


# -------------------------------------------------------------- route matrix
MAC = "00:11:22:33:44:55"
SAMPLE = {"room_id": "study", "floor_id": "ground_floor", "chip": "esp32c6", "mac": MAC, "job_id": "0" * 32}

# Every route the app serves, with who may use it. A new route must be added here.
MATRIX = {
    ("GET", "/healthz"): "public",
    ("GET", "/auth/login"): "public",
    ("GET", "/auth/callback"): "public",
    ("GET", "/auth/me"): "public",
    ("GET", "/auth/logged-out"): "public",
    ("POST", "/auth/logout"): "viewer",
    ("GET", "/"): "viewer",
    ("GET", "/openapi.json"): "viewer",
    ("GET", "/api/docs"): "viewer",
    ("GET", "/docs/oauth2-redirect"): "viewer",
    ("GET", "/redoc"): "viewer",
    ("GET", "/api/state"): "viewer",
    ("GET", "/api/rooms"): "viewer",
    ("GET", "/api/rooms/{room_id}/layout"): "viewer",
    ("GET", "/api/rooms/{room_id}/activity"): "viewer",
    ("GET", "/api/floors"): "viewer",
    ("GET", "/api/floors/{floor_id}/plan"): "viewer",
    ("WEBSOCKET", "/ws"): "viewer",
    ("GET", "/flash"): "admin",
    ("GET", "/ota"): "admin",
    ("POST", "/api/calibrate"): "admin",
    ("POST", "/api/training/record"): "admin",
    ("POST", "/api/training/clear"): "admin",
    ("POST", "/api/occupancy/record"): "admin",
    ("POST", "/api/occupancy/clear"): "admin",
    ("PUT", "/api/rooms/{room_id}/layout"): "admin",
    ("PUT", "/api/floors/{floor_id}/layout"): "admin",
    ("POST", "/api/rooms"): "admin",
    ("PUT", "/api/rooms/{room_id}"): "admin",
    ("DELETE", "/api/rooms/{room_id}"): "admin",
    ("PUT", "/api/rooms/{room_id}/shape"): "admin",
    ("POST", "/api/rooms/from-boxes"): "admin",
    ("POST", "/api/rooms/{room_id}/reset-fall"): "admin",
    ("DELETE", "/api/rooms/{room_id}/activity"): "admin",
    ("POST", "/api/floors"): "admin",
    ("PUT", "/api/floors/{floor_id}"): "admin",
    ("DELETE", "/api/floors/{floor_id}"): "admin",
    ("PUT", "/api/floors/{floor_id}/plan"): "admin",
    ("DELETE", "/api/floors/{floor_id}/plan"): "admin",
    ("PUT", "/api/floors/{floor_id}/plan-calibration"): "admin",
    ("GET", "/api/ota/status"): "admin",
    ("PUT", "/api/ota/firmware/{chip}"): "admin",
    ("POST", "/api/ota/update"): "admin",
    ("POST", "/api/ota/node"): "node",
    ("GET", "/api/ota/image/{mac}/{job_id}"): "node",
}
STATIC = {"/static/app.js": "viewer", "/static/style.css": "viewer", "/static/auth.js": "viewer",
          "/static/flash.html": "admin", "/static/ota.html": "admin", "/static/./flash.html": "admin",
          "/static//ota.html": "admin", "/static/x/../flash.html": "admin", "/static/firmware-esp32.json": "admin"}
DENIED = {"Authentication required", "This requires the admin role", "Invalid API token"}


def app_routes(app) -> set[tuple[str, str]]:
    found = set()
    routes = list(app.routes)
    while routes:
        route = routes.pop()
        if hasattr(route, "original_router"):      # FastAPI >= 0.165 wraps included routers.
            routes.extend(route.original_router.routes)
        elif isinstance(route, APIWebSocketRoute):
            found.add(("WEBSOCKET", route.path))
        elif isinstance(route, (APIRoute, Route)):
            found |= {(m, route.path) for m in route.methods - {"HEAD"}}
        else:
            assert isinstance(route, Mount) and route.path == "/static"
    return found


def test_matrix_covers_every_route(app):
    assert app_routes(app) == set(MATRIX)
    for (method, path), access in MATRIX.items():
        assert required_role(method, path.format(**SAMPLE)) == access, (method, path)
    for path, access in STATIC.items():
        assert required_role("GET", path) == access, path
    # Unknown routes default to viewer for reads and admin for writes.
    assert required_role("GET", "/api/new-thing") == "viewer"
    assert required_role("PATCH", "/api/state") == "admin"
    assert required_role("OPTIONS", "/") == "admin"


def denied(r: httpx.Response) -> bool:
    if r.status_code not in (401, 403):
        return False
    try:
        return r.json().get("detail") in DENIED
    except ValueError:
        return False


HTTP_ROUTES = [(m, p) for (m, p), a in MATRIX.items() if m != "WEBSOCKET" and a in ("viewer", "admin")
               and p != "/auth/logout"]


@pytest.mark.parametrize("who", ["anonymous", "viewer", "admin", "viewer-token", "admin-token"])
def test_role_matrix_http(app, provider, who):
    if who in ("viewer", "admin"):
        client, csrf = signed_in(app, provider, {"viewer": "victor", "admin": "alice"}[who])
        headers = {"X-CSRF-Token": csrf}
    else:
        client = client_for(app)
        headers = {"X-API-Token": {"viewer-token": VIEWER_TOKEN, "admin-token": ADMIN_TOKEN}.get(who, "")}
        headers = {k: v for k, v in headers.items() if v}
    role = {"anonymous": 0, "viewer": 1, "viewer-token": 1, "admin": 2, "admin-token": 2}[who]
    targets = [(m, p.format(**SAMPLE)) for m, p in HTTP_ROUTES] + [("GET", p) for p in STATIC]
    for method, path in targets:
        access = required_role(method, path)
        json_body = {} if method in ("POST", "PUT") else None
        r = client.request(method, path, headers=headers, json=json_body)
        allowed = role >= {"viewer": 1, "admin": 2}[access]
        assert denied(r) != allowed, (who, method, path, r.status_code, r.text[:200])
        if not allowed:
            assert r.status_code == (401 if role == 0 else 403)


def test_public_and_node_routes_need_no_login(app):
    client = client_for(app)
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/auth/me").json() == {"mode": "oidc", "user": None}
    assert client.get("/auth/logged-out").status_code == 200
    # OTA node endpoints keep their own node-token check (OTA is disabled here: 404, not a login prompt).
    assert client.post("/api/ota/node", json={}).status_code in (404, 422)
    assert client.get(f"/api/ota/image/{MAC}/{'0' * 32}").status_code == 404


def test_anonymous_browser_is_sent_to_login(app):
    r = client_for(app).get("/flash", headers={"Accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == "/auth/login?next=%2Fflash"
    r = client_for(app).get("/api/state", headers={"Accept": "text/html"})
    assert r.status_code == 401 and r.headers["X-Wifisense-Auth"] == "login-required"


def test_oidc_under_ingress_prefix(tmp_path, provider):
    prefix = "/api/hassio_ingress/test-token"
    provider.end_session = False
    app, _ = build(tmp_path, provider, public_base_url=BASE + prefix)
    mounted = Starlette()
    mounted.mount(prefix, app)
    client = client_for(mounted)

    headers = {"Accept": "text/html"}
    response = client.get(f"{prefix}/?view=map", headers=headers)
    assert response.status_code == 303
    assert response.headers["location"] == f"{prefix}/auth/login?next=%2F%3Fview%3Dmap"
    assert client.get(f"{prefix}/api/state", headers=headers).status_code == 401
    assert client.get(f"{prefix}/auth/me").json()["user"] is None

    authorization = client.get(response.headers["location"]).headers["location"]
    code = provider.issue_code("victor", authorization)
    params = parse_qs(urlsplit(authorization).query)
    assert params["redirect_uri"] == [f"{BASE}{prefix}/auth/callback"]
    callback = client.get(params["redirect_uri"][0], params={"code": code, "state": params["state"][0]})
    assert callback.status_code == 303
    assert callback.headers["location"] == f"{prefix}/?view=map"
    assert client.get(callback.headers["location"]).status_code == 200
    for route in ("/ota", "/api/ota/status", "/static/flash.html"):
        assert client.get(prefix + route).status_code == 403

    csrf = client.get(f"{prefix}/auth/me").json()["csrf_token"]
    logout = client.post(f"{prefix}/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout.json() == {"logout_url": f"{prefix}/auth/logged-out"}
    logged_out = client.get(logout.json()["logout_url"])
    assert logged_out.status_code == 200
    assert "href='../'" in logged_out.text
    assert "href='../static/style.css'" in logged_out.text


@pytest.mark.parametrize("who,ok", [("anonymous", False), ("victor", True), ("alice", True)])
def test_websocket_requires_a_session(app, provider, who, ok):
    client = client_for(app) if who == "anonymous" else signed_in(app, provider, who)[0]
    if ok:
        with client.websocket_connect("/ws", headers={"Origin": BASE}) as ws:
            ws.send_text("ping")
    else:
        with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("/ws"):
            pass
        assert e.value.code == 1008


def test_websocket_checks_origin_and_accepts_api_tokens(app, provider):
    client, _ = signed_in(app, provider, "victor")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws", headers={"Origin": "https://evil.test"}):
        pass
    with client_for(app).websocket_connect("/ws", headers={"Authorization": f"Bearer {VIEWER_TOKEN}"}) as ws:
        ws.send_text("ping")
    with pytest.raises(WebSocketDisconnect), client_for(app).websocket_connect("/ws", headers={"X-API-Token": "x" * 40}):
        pass


# ------------------------------------------------------------------- CSRF
def test_csrf_is_required_for_session_writes(app, provider):
    client, csrf = signed_in(app, provider, "alice")
    body = {"duration": 10}
    assert client.post("/api/calibrate", json=body).status_code == 403
    assert client.post("/api/calibrate", json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    r = client.post("/api/calibrate", json=body, headers={"X-CSRF-Token": csrf, "Origin": "https://evil.test"})
    assert r.status_code == 403 and r.json()["detail"] == "Cross-origin request blocked"
    r = client.post("/api/calibrate", json=body, headers={"X-CSRF-Token": csrf, "Referer": "https://evil.test/x"})
    assert r.status_code == 403
    assert client.post("/api/calibrate", json=body, headers={"X-CSRF-Token": csrf, "Origin": BASE}).status_code == 200
    assert client.post("/api/calibrate", json=body, headers={"X-CSRF-Token": csrf}).status_code == 200
    # Another user's CSRF token does not work for this session.
    _, other_csrf = signed_in(app, provider, "boss")
    assert client.post("/api/calibrate", json=body, headers={"X-CSRF-Token": other_csrf}).status_code == 403
    # Reads need no token.
    assert client.get("/api/rooms").status_code == 200


def test_api_tokens_skip_csrf_but_not_roles(app):
    client = client_for(app)
    body = {"duration": 10}
    assert client.post("/api/calibrate", json=body, headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}).status_code == 200
    assert client.post("/api/calibrate", json=body, headers={"X-API-Token": ADMIN_TOKEN}).status_code == 200
    assert client.post("/api/calibrate", json=body, headers={"X-API-Token": VIEWER_TOKEN}).status_code == 403
    assert client.get("/api/state", headers={"X-API-Token": VIEWER_TOKEN}).status_code == 200
    assert client.get("/api/state", headers={"X-API-Token": ADMIN_TOKEN[:-1] + "Z"}).status_code == 401
    assert client.get("/api/state", headers={"Authorization": f"Bearer {ADMIN_TOKEN}x"}).status_code == 401
    assert client.get("/auth/me", headers={"X-API-Token": VIEWER_TOKEN}).json()["user"] == \
        {"name": "script-viewer", "email": "", "role": "viewer", "via": "token"}


def test_api_tokens_compare_in_constant_time_and_are_never_logged(app, tmp_path, monkeypatch, caplog):
    calls = []
    real = auth_mod.hmac.compare_digest

    def spy(a, b):
        calls.append((len(a), len(b)))
        return real(a, b)
    monkeypatch.setattr(auth_mod.hmac, "compare_digest", spy)
    caplog.set_level(logging.DEBUG)
    client = client_for(app)
    client.get("/api/state", headers={"X-API-Token": ADMIN_TOKEN})
    client.get("/api/state", headers={"X-API-Token": "wrong-" + "x" * 40})
    client.get("/api/state", headers={"Authorization": f"Bearer {VIEWER_TOKEN}"})
    # Every configured token is compared each time, on fixed-length digests.
    assert calls[:2] == [(32, 32), (32, 32)] and len(calls) == 6
    for secret in (ADMIN_TOKEN, VIEWER_TOKEN, CLIENT_SECRET):
        assert secret not in caplog.text
    cfg = make_config(tmp_path)
    assert ADMIN_TOKEN not in repr(cfg) and CLIENT_SECRET not in repr(cfg)


def test_ota_admin_routes_need_admin_role_and_the_ota_token(tmp_path, provider):
    cfg = make_config(tmp_path)
    cfg.ota.enabled, cfg.ota.admin_token, cfg.ota.node_token = True, "a" * 32, "b" * 32
    manager = AuthManager(cfg.auth, cfg.data_dir, transport=httpx.MockTransport(provider.handler))
    app = create_app(Engine(cfg), Hub(), auth=manager)
    ota = {"Authorization": "Bearer " + "a" * 32}
    viewer, csrf_v = signed_in(app, provider, "victor")
    assert viewer.get("/api/ota/status", headers=ota).status_code == 403
    admin, csrf = signed_in(app, provider, "alice")
    assert admin.get("/api/ota/status").status_code == 401                 # ota.py: no OTA token
    assert admin.get("/api/ota/status", headers=ota).status_code == 200
    assert admin.post("/api/ota/update", json={}, headers=ota).status_code == 403   # CSRF
    assert admin.post("/api/ota/update", json={}, headers={**ota, "X-CSRF-Token": csrf}).status_code == 409
    # Scripts: API token in X-API-Token, OTA token in Authorization.
    r = client_for(app).get("/api/ota/status", headers={**ota, "X-API-Token": ADMIN_TOKEN})
    assert r.status_code == 200
    # The node heartbeat still works with only the node token.
    beat = {"mac": MAC, "chip": "esp32c6", "version": "v1", "build": "0" * 64, "boot": "1" * 16,
            "status": "ready", "job": "", "progress": 0}
    assert client_for(app).post("/api/ota/node", json=beat, headers={"Authorization": "Bearer " + "b" * 32}).status_code == 200


# --------------------------------------------------------- session lifetime
def test_logout_revokes_the_session_and_uses_rp_initiated_logout(app, provider):
    client, csrf = signed_in(app, provider, "alice")
    stolen = client.cookies["wifisense_session"]
    assert client.post("/auth/logout").status_code == 403          # CSRF required
    r = client.post("/auth/logout", headers={"X-CSRF-Token": csrf})
    url = r.json()["logout_url"]
    q = parse_qs(urlsplit(url).query)
    assert url.startswith("https://idp.test/logout?")
    assert q["client_id"] == [CLIENT_ID] and q["post_logout_redirect_uri"] == [f"{BASE}/auth/logged-out"]
    assert "id_token_hint" in q
    assert "wifisense_session" not in client.cookies
    replay = client_for(app)
    replay.cookies.set("wifisense_session", stolen)
    assert replay.get("/api/state").status_code == 401


def test_logout_without_end_session_endpoint(app, provider):
    provider.end_session = False
    client, csrf = signed_in(app, provider, "victor")
    assert client.post("/auth/logout", headers={"X-CSRF-Token": csrf}).json() == {"logout_url": "/auth/logged-out"}


def test_sessions_expire_server_side_and_cannot_be_forged(app, provider, monkeypatch):
    client, _ = signed_in(app, provider, "alice")
    value = client.cookies["wifisense_session"]
    header, payload, sig = value.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    assert claims["exp"] - claims["iat"] == 12 * 3600
    # Changing the role invalidates the signature.
    forged = dict(claims, role="admin", name="evil")
    enc = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
    other = client_for(app)
    other.cookies.set("wifisense_session", f"{header}.{enc}.{sig}")
    assert other.get("/api/state").status_code == 401
    # The cookie's own lifetime is not trusted: the server checks exp.
    real_time = time.time
    monkeypatch.setattr(auth_mod.time, "time", lambda: real_time() + 12 * 3600 + 1)
    assert client.get("/api/state").status_code == 401


def test_session_secret_is_generated_once_and_private(tmp_path, provider):
    _, first = build(tmp_path, provider)
    path = tmp_path / "session_secret"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600 and len(path.read_text()) >= 32
    app, _ = build(tmp_path, provider)
    client, _ = signed_in(app, provider, "alice")
    # A second app with the same data_dir accepts the first app's sessions.
    app2, _ = build(tmp_path, provider)
    other = client_for(app2)
    other.cookies.set("wifisense_session", client.cookies["wifisense_session"])
    assert other.get("/api/state").status_code == 200


# ---------------------------------------------------------------- proxies
def test_trust_proxy_uses_forwarded_headers(tmp_path, provider):
    proxied = {"X-Forwarded-Proto": "https", "X-Forwarded-Host": "home.example.com", "Origin": "https://home.example.com"}
    for trust, ok in ((True, True), (False, False)):
        app, _ = build(tmp_path, provider, trust_proxy=trust)
        client, csrf = signed_in(app, provider, "alice")
        r = client.post("/api/calibrate", json={"duration": 10}, headers={**proxied, "X-CSRF-Token": csrf})
        assert (r.status_code == 200) is ok
        r = client.get("/auth/login", headers=proxied)
        assert ("Secure" in r.headers["set-cookie"]) is trust


# --------------------------------------------------------------- config
def test_oidc_mode_requires_issuer_client_and_base_url(tmp_path):
    with pytest.raises(ValueError):
        Config.model_validate({"auth": {"mode": "oidc", "public_base_url": BASE}})
    with pytest.raises(ValueError):
        Config.model_validate({"auth": {"mode": "oidc", "oidc": {"issuer": ISSUER, "client_id": "x"}}})
    with pytest.raises(ValueError):
        Config.model_validate({"auth": {"api_tokens": [{"name": "short", "token": "too-short"}]}})


def test_env_overrides_secrets(monkeypatch, tmp_path):
    from wifisense.config import load_config
    monkeypatch.setenv("WIFISENSE_OIDC_CLIENT_SECRET", "from-env")
    monkeypatch.setenv("WIFISENSE_SESSION_SECRET", "z" * 40)
    cfg = load_config(None)
    assert cfg.auth.oidc.client_secret == "from-env" and cfg.auth.session_secret == "z" * 40


def test_api_token_env_overrides_config(monkeypatch, tmp_path):
    from wifisense.config import load_config

    config_path = tmp_path / "config.yaml"
    config_path.write_text(json.dumps({"auth": {"api_tokens": [{"name": "viewer", "token": VIEWER_TOKEN}]}}))
    monkeypatch.delenv("WIFISENSE_API_TOKENS", raising=False)
    assert load_config(config_path).auth.api_tokens[0].token == VIEWER_TOKEN

    monkeypatch.setenv("WIFISENSE_API_TOKENS", json.dumps([{"name": "script", "token": ADMIN_TOKEN, "role": "admin"}]))
    token, = load_config(config_path).auth.api_tokens
    assert (token.name, token.token, token.role) == ("script", ADMIN_TOKEN, "admin")

    monkeypatch.setenv("WIFISENSE_API_TOKENS", "[]")
    assert load_config(config_path).auth.api_tokens == []


@pytest.mark.parametrize("raw", ["secret-marker", '[{"name":"test","token":"secret-marker"}]'])
def test_invalid_api_token_env_error_does_not_expose_value(monkeypatch, raw):
    from wifisense.config import load_config

    monkeypatch.setenv("WIFISENSE_API_TOKENS", raw)
    with pytest.raises(ValueError, match="WIFISENSE_API_TOKENS") as error:
        load_config(None)
    assert "secret-marker" not in str(error.value)


# ----------------------------------------------------------- mode: none
def test_mode_none_is_unchanged(tmp_path):
    cfg = Config.model_validate({"data_dir": str(tmp_path),
                                 "rooms": [{"name": "Study", "nodes": [{"id": "a", "mac": MAC, "x": 0, "y": 0}]}]})
    assert cfg.auth.mode == "none"
    app = create_app(Engine(cfg), Hub())
    assert app.user_middleware == []
    assert not any(getattr(r, "path", "").startswith("/auth") for r in app.routes)
    client = TestClient(app)
    for path in ("/", "/flash", "/ota", "/api/state", "/api/rooms", "/static/app.js", "/static/flash.html"):
        r = client.get(path)
        assert r.status_code == 200 and "set-cookie" not in r.headers, path
    assert client.post("/api/calibrate", json={"duration": 10}, headers={"Origin": "https://elsewhere"}).status_code == 200
    assert client.get("/auth/me").status_code == 404
    assert client.get("/healthz").json() == {"status": "ok"}
    with client.websocket_connect("/ws") as ws:
        ws.send_text("ping")
    assert not (tmp_path / "session_secret").exists()


def test_route_path_strips_only_a_real_prefix():
    from wifisense.auth import get_route_path
    assert get_route_path({"path": "/api/state"}) == "/api/state"
    assert get_route_path({"path": "/ingress/x/api/state", "root_path": "/ingress/x"}) == "/api/state"
    assert get_route_path({"path": "/ingress/x", "root_path": "/ingress/x"}) == ""
    # a path that merely starts with the same characters is not under the prefix
    assert get_route_path({"path": "/ingress/xyz/api/state", "root_path": "/ingress/x"}) == "/ingress/xyz/api/state"
    assert get_route_path({"path": "/other/api/state", "root_path": "/ingress/x"}) == "/other/api/state"
