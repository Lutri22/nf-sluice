"""Request guards: DNS rebinding (Host), CSRF (Origin) and the IAP audience requirement."""
import pytest
from starlette.testclient import TestClient

from nf_sluice.main import build_context, create_app
from nf_sluice.settings import load_settings
from nf_sluice.store import SqliteStore


@pytest.fixture
def local_app(tmp_path, monkeypatch):
    def make(**env):
        for k, v in {"SLUICE_ENV_FILE": "/nonexistent", "SLUICE_DATA_DIR": str(tmp_path),
                     "SLUICE_STORAGE_ROOTS": str(tmp_path), "SLUICE_MODE": "local", **env}.items():
            monkeypatch.setenv(k, v)
        ctx = build_context(load_settings(), SqliteStore(tmp_path / "t.db"))
        return create_app(ctx, heartbeat=False)
    return make


@pytest.mark.parametrize("host", ["127.0.0.1:8080", "localhost:8080", "LOCALHOST", "[::1]:8080"])
def test_local_hosts_are_served(local_app, host):
    client = TestClient(local_app())
    assert client.get("/api/me", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "127.0.0.1.evil.example", "192.168.1.20:8080", ""])
def test_other_hosts_are_refused_without_sign_in(local_app, host):
    """A DNS-rebinding page reaches 127.0.0.1 under its own name; it must get nothing."""
    client = TestClient(local_app())
    r = client.get("/api/me", headers={"Host": host})
    assert r.status_code == 400
    assert client.post("/api/pipelines", json={"repo": "https://evil.example/x.git"},
                       headers={"Host": host}).status_code == 400


def test_allowed_hosts_extends_the_list(local_app):
    client = TestClient(local_app(SLUICE_ALLOWED_HOSTS="workstation.lab"))
    assert client.get("/api/me", headers={"Host": "workstation.lab:8080"}).status_code == 200


@pytest.mark.parametrize("origin", ["https://evil.example", "http://localhost:3000", "null", "http://127.0.0.1.evil.example:8080"])
def test_cross_origin_writes_are_refused(local_app, origin):
    client = TestClient(local_app(), base_url="http://127.0.0.1:8080")
    r = client.post("/api/pipelines", json={"repo": "https://evil.example/x.git"}, headers={"Origin": origin})
    assert r.status_code == 403
    assert client.get("/api/pipelines").json() == []


def test_same_origin_and_originless_writes_pass_the_guard(local_app):
    client = TestClient(local_app(), base_url="http://127.0.0.1:8080")
    # an invalid body proves the request reached the endpoint (422) instead of the guard (403)
    assert client.post("/api/pipelines", json={}, headers={"Origin": "http://127.0.0.1:8080"}).status_code == 422
    assert client.post("/api/pipelines", json={}).status_code == 422
    # reading cross-origin is left to the browser's same-origin policy
    assert client.get("/api/me", headers={"Origin": "https://evil.example"}).status_code == 200


def test_iap_requires_an_audience(tmp_path, monkeypatch):
    for k, v in {"SLUICE_ENV_FILE": "/nonexistent", "SLUICE_DATA_DIR": str(tmp_path), "SLUICE_AUTH": "iap"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("SLUICE_IAP_AUDIENCE", raising=False)
    with pytest.raises(RuntimeError, match="SLUICE_IAP_AUDIENCE"):
        load_settings()
    monkeypatch.setenv("SLUICE_SERVICE_ROLE", "ingest")  # the ingest service has no browser routes
    assert load_settings().auth == "iap"
