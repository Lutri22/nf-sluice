"""HPC executors, cost display and OpenID Connect sign-in."""
import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from nf_sluice.main import build_context, create_app
from nf_sluice.oidc import SESSION_COOKIE, sign
from nf_sluice.settings import load_settings
from nf_sluice.store import SqliteStore

SECRET = "x" * 40


def _ctx(tmp_path, monkeypatch, **env):
    for k, v in {"SLUICE_ENV_FILE": "/nonexistent", "SLUICE_DATA_DIR": str(tmp_path), "SLUICE_MODE": "local",
                 "SLUICE_STORAGE_ROOTS": str(tmp_path), **env}.items():
        monkeypatch.setenv(k, v)
    return build_context(load_settings(), SqliteStore(tmp_path / "t.db"))


# -- HPC ---------------------------------------------------------------------------------
def test_slurm_config_and_no_cloud_settings(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, monkeypatch, SLUICE_EXECUTOR="slurm", SLUICE_HPC_QUEUE="genomics",
               SLUICE_HPC_CLUSTER_OPTIONS="--account=lab-123 --qos=normal", SLUICE_HPC_QUEUE_SIZE="200",
               SLUICE_WORK_DIR="/scratch/nf-sluice/work")
    ctx.store.set("pipelines", "p", {"name": "x", "repo": "nf-core/rnaseq"})
    run = ctx.engine.create_run(ctx.store.get("pipelines", "p"), params={}, user="a@example.org")
    cfg = ctx.engine.build_config(ctx.store.get("runs", run["id"]), None)
    assert "process.executor = 'slurm'" in cfg
    assert "process.queue = 'genomics'" in cfg
    assert "process.clusterOptions = '--account=lab-123 --qos=normal'" in cfg
    assert "executor.queueSize = 200" in cfg
    assert "workDir = '/scratch/nf-sluice/work'" in cfg
    assert "google." not in cfg  # no cloud settings on a cluster


def test_costs_follow_the_executor_unless_set(tmp_path, monkeypatch):
    def me(**env):
        app = create_app(_ctx(tmp_path, monkeypatch, **env), heartbeat=False)
        return TestClient(app, base_url="http://127.0.0.1:8080").get("/api/me").json()["config"]
    assert me(SLUICE_EXECUTOR="google-batch")["costs"] is True
    cfg = me(SLUICE_EXECUTOR="slurm", SLUICE_HPC_QUEUE="short")
    assert cfg["costs"] is False and cfg["hpc"] is True and cfg["queue"] == "short"
    assert me(SLUICE_EXECUTOR="slurm", SLUICE_COSTS="true")["costs"] is True  # clusters that charge per CPU-hour


def test_env_file_keeps_quotes_that_belong_to_the_value(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("SLUICE_EXTRA_CONFIG=singularity.enabled = true; singularity.cacheDir = '/project/containers'\n"
                   "SLUICE_HPC_QUEUE=\"genomics\"\n")
    for k in ("SLUICE_EXTRA_CONFIG", "SLUICE_HPC_QUEUE"):
        monkeypatch.delenv(k, raising=False)
    s = _ctx(tmp_path, monkeypatch, SLUICE_ENV_FILE=str(env)).settings
    assert s.extra_nextflow_config == "singularity.enabled = true; singularity.cacheDir = '/project/containers'"
    assert s.hpc_queue == "genomics"  # a surrounding pair of quotes is still removed


# -- OpenID Connect ------------------------------------------------------------------------
class FakeProvider:
    """A minimal OpenID provider: discovery document and token endpoint."""

    def __init__(self):
        self.expect = {}          # what the next token request must carry
        self.claims = {}          # what the ID token says
        self.token_requests = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def _json(self, body, status=200):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                if self.path == "/.well-known/openid-configuration":
                    self._json({"issuer": provider.issuer, "authorization_endpoint": f"{provider.issuer}/authorize",
                                "token_endpoint": f"{provider.issuer}/token",
                                "token_endpoint_auth_methods_supported": ["client_secret_basic"]})
                else:
                    self._json({}, 404)

            def do_POST(self):  # noqa: N802
                form = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                form = {k: v[0] for k, v in form.items()}
                provider.token_requests.append(form)
                basic = "Basic " + base64.b64encode(b"nf-sluice:s3cret").decode()
                verifier_ok = provider.expect.get("challenge") == base64.urlsafe_b64encode(
                    hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
                if (self.headers.get("Authorization") != basic or form.get("code") != "good-code" or not verifier_ok
                        or form.get("redirect_uri") != "http://127.0.0.1:8080/auth/callback"):
                    return self._json({"error": "invalid_grant"}, 400)
                payload = base64.urlsafe_b64encode(json.dumps(provider.claims).encode()).rstrip(b"=").decode()
                self._json({"id_token": f"eyJhbGciOiJSUzI1NiJ9.{payload}.sig", "access_token": "at"})

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def oidc(tmp_path, monkeypatch):
    prov = FakeProvider()
    ctx = _ctx(tmp_path, monkeypatch, SLUICE_AUTH="oidc", SLUICE_OIDC_ISSUER=prov.issuer,
               SLUICE_OIDC_CLIENT_ID="nf-sluice", SLUICE_OIDC_CLIENT_SECRET="s3cret", SLUICE_SESSION_SECRET=SECRET,
               SLUICE_PUBLIC_URL="http://127.0.0.1:8080", SLUICE_OIDC_ADMIN_GROUPS="genomics-admins",
               SLUICE_DEFAULT_ROLE="viewer")
    client = TestClient(create_app(ctx, heartbeat=False), base_url="http://127.0.0.1:8080", follow_redirects=False)
    yield prov, client, ctx
    prov.server.shutdown()


def sign_in(prov, client, **claims):
    r = client.get("/auth/login?next=/%23/runs")
    assert r.status_code == 302
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    assert r.headers["location"].startswith(prov.issuer + "/authorize?")
    assert q["code_challenge_method"] == "S256" and q["client_id"] == "nf-sluice" and "openid" in q["scope"]
    prov.expect["challenge"] = q["code_challenge"]
    prov.claims = {"iss": prov.issuer, "aud": "nf-sluice", "exp": time.time() + 300, "nonce": q["nonce"],
                   "email": "Alice@Example.org", "email_verified": True, **claims}
    return client.get(f"/auth/callback?code=good-code&state={q['state']}"), q


def test_sign_in_flow_sets_a_session_and_maps_groups_to_roles(oidc):
    prov, client, ctx = oidc
    assert client.get("/").status_code == 302 and client.get("/").headers["location"].startswith("/auth/login")
    r = client.get("/api/me")
    assert r.status_code == 401 and r.json()["message"] == "Please sign in"

    r, _ = sign_in(prov, client, groups=["genomics-admins", "everyone"])
    assert r.status_code == 302 and r.headers["location"] == "/#/runs"
    me = client.get("/api/me").json()
    assert me["email"] == "alice@example.org" and me["role"] == "admin" and me["config"]["auth"] == "oidc"
    assert client.get("/").status_code == 200
    # the session cookie is HTTP-only and keeps only the groups that matter
    cookie = [h for h in r.headers.get_list("set-cookie") if h.startswith(SESSION_COOKIE)][0]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("Lax", "lax")
    assert "everyone" not in base64.urlsafe_b64decode(client.cookies[SESSION_COOKIE].split(".")[0] + "==").decode()

    # writes still need the same origin (cookies would otherwise allow CSRF)
    assert client.post("/api/pipelines", json={"repo": "x"}, headers={"Origin": "https://evil.example"}).status_code == 403
    client.get("/auth/logout")
    assert client.get("/api/me").status_code == 401


@pytest.mark.parametrize("claims,status", [
    ({"nonce": "replayed"}, 403),
    ({"aud": "someone-else"}, 403),
    ({"aud": ["nf-sluice", "other"], "azp": "other"}, 403),
    ({"iss": "https://other-issuer.example"}, 403),
    ({"exp": time.time() - 3600}, 403),
    ({"email_verified": False}, 403),
    ({"email": None}, 403),
])
def test_bad_id_tokens_are_refused(oidc, claims, status):
    prov, client, _ = oidc
    r, _ = sign_in(prov, client, **claims)
    assert r.status_code == status, r.text
    assert client.get("/api/me").status_code == 401


def test_tampered_state_or_session_is_refused(oidc):
    prov, client, ctx = oidc
    r = client.get("/auth/login")
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    assert client.get("/auth/callback?code=good-code&state=forged").status_code == 400
    assert client.get(f"/auth/callback?error=access_denied&state={q['state']}").status_code == 403
    # a session signed with another key, or an expired one, is not accepted
    client.cookies.set(SESSION_COOKIE, sign("y" * 40, {"email": "mallory@example.org", "exp": time.time() + 600}))
    assert client.get("/api/me").status_code == 401
    client.cookies.set(SESSION_COOKIE, sign(SECRET, {"email": "alice@example.org", "exp": time.time() - 1}))
    assert client.get("/api/me").status_code == 401
    client.cookies.set(SESSION_COOKIE, sign(SECRET, {"email": "bob@example.org", "exp": time.time() + 600}))
    assert client.get("/api/me").json()["role"] == "viewer"


def test_no_open_redirect_after_sign_in(oidc):
    prov, client, _ = oidc
    r = client.get("/auth/login?next=//evil.example/steal")
    q = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    prov.expect["challenge"] = q["code_challenge"]
    prov.claims = {"iss": prov.issuer, "aud": "nf-sluice", "exp": time.time() + 300, "nonce": q["nonce"],
                   "email": "alice@example.org"}
    r = client.get(f"/auth/callback?code=good-code&state={q['state']}")
    assert r.status_code == 302 and r.headers["location"] == "/"


def test_oidc_settings_are_checked_at_start_up(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="SLUICE_OIDC_ISSUER"):
        _ctx(tmp_path, monkeypatch, SLUICE_AUTH="oidc", SLUICE_PUBLIC_URL="https://sluice.example.org")
    with pytest.raises(RuntimeError, match="at least 32"):
        _ctx(tmp_path, monkeypatch, SLUICE_AUTH="oidc", SLUICE_OIDC_ISSUER="https://sso.example.org/realms/x",
             SLUICE_OIDC_CLIENT_ID="c", SLUICE_SESSION_SECRET="short", SLUICE_PUBLIC_URL="https://sluice.example.org")
    with pytest.raises(RuntimeError, match="https"):
        _ctx(tmp_path, monkeypatch, SLUICE_AUTH="oidc", SLUICE_OIDC_ISSUER="http://sso.example.org",
             SLUICE_OIDC_CLIENT_ID="c", SLUICE_SESSION_SECRET=SECRET, SLUICE_PUBLIC_URL="https://sluice.example.org")
    with pytest.raises(RuntimeError, match="none, iap or oidc"):
        _ctx(tmp_path, monkeypatch, SLUICE_AUTH="ldap")
