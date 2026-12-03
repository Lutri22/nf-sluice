"""Private pipeline repositories: provider settings, git authentication, Nextflow's SCM file."""
import json
import os
import subprocess

import pytest
from starlette.testclient import TestClient

from nf_sluice import pipelines
from nf_sluice.main import build_context, create_app
from nf_sluice.scm import ScmConfigError, git_env, nextflow_scm_file, provider
from nf_sluice.settings import load_settings
from nf_sluice.store import SqliteStore

TOKEN = "glpat-SECRET'tok\\en"


@pytest.fixture(autouse=True)
def _reset_git_auth():
    yield
    pipelines.configure_git_auth({})


def test_provider_defaults_and_inference():
    assert provider("") == {"server": "https://github.com", "platform": "github", "user": "x-access-token", "name": "github"}
    gl = provider("https://gitlab.acme.org/")
    assert gl == {"server": "https://gitlab.acme.org", "platform": "gitlab", "user": "oauth2", "name": "sluicegit"}
    assert provider("https://gitlab.com")["name"] == "gitlab"
    assert provider("https://git.acme.org", "gitea", "svc-nextflow")["user"] == "svc-nextflow"


@pytest.mark.parametrize("args,match", [
    (("https://git.acme.org",), "SLUICE_GIT_PLATFORM"),          # can't tell what it is
    (("https://git.acme.org", "svn"), "must be one of"),
    (("gitlab.acme.org",), "must be a URL"),
    (("https://dev.azure.com", "azurerepos"), "SLUICE_GIT_USER"),  # no default user name
])
def test_provider_rejects_incomplete_settings(args, match):
    with pytest.raises(ScmConfigError, match=match):
        provider(*args)


def test_git_sends_the_token_only_to_the_configured_server():
    env = git_env(provider("https://gitlab.acme.org"), "tok")
    assert git_env(provider("https://gitlab.acme.org"), "") == {}

    def header_for(url):
        r = subprocess.run(["git", "config", "--get-urlmatch", "http.extraheader", url],
                           env={**os.environ, **env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
                           capture_output=True, text=True)
        return r.stdout.strip()

    assert header_for("https://gitlab.acme.org/team/sub/pipeline.git") == "Authorization: Basic b2F1dGgyOnRvaw=="
    assert header_for("https://github.com/nf-core/rnaseq") == ""
    assert header_for("https://gitlab.acme.org.evil.example/x.git") == ""


def test_nextflow_scm_file_for_github_and_a_private_gitlab():
    gh = nextflow_scm_file(provider(""), "ghp_x")
    assert "github {" in gh and "user = 'x-access-token'" in gh and "password = 'ghp_x'" in gh
    assert "server" not in gh and "token =" not in gh

    gl = nextflow_scm_file(provider("https://gitlab.acme.org"), TOKEN)
    assert "sluicegit {" in gl
    assert "server = 'https://gitlab.acme.org'" in gl and "platform = 'gitlab'" in gl
    escaped = "'glpat-SECRET\\'tok\\\\en'"  # quotes and backslashes can't break out of the Groovy string
    assert f"password = {escaped}" in gl and f"token = {escaped}" in gl


def _local(tmp_path, monkeypatch, **env):
    for k, v in {"SLUICE_ENV_FILE": "/nonexistent", "SLUICE_DATA_DIR": str(tmp_path),
                 "SLUICE_STORAGE_ROOTS": str(tmp_path), "SLUICE_MODE": "local", **env}.items():
        monkeypatch.setenv(k, v)
    return build_context(load_settings(), SqliteStore(tmp_path / "t.db"))


def test_bad_git_settings_stop_start_up(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="SLUICE_GIT_PLATFORM"):
        _local(tmp_path, monkeypatch, SLUICE_GIT_SERVER="https://git.acme.org")


def test_token_reaches_git_but_never_the_browser_or_the_bundle(tmp_path, monkeypatch):
    ctx = _local(tmp_path, monkeypatch, SLUICE_GIT_SERVER="https://gitlab.acme.org", SLUICE_SCM_TOKEN=TOKEN)
    assert pipelines.GIT_AUTH_ENV["GIT_CONFIG_KEY_0"] == "http.https://gitlab.acme.org/.extraHeader"
    assert TOKEN not in repr(ctx.settings)

    client = TestClient(create_app(ctx, heartbeat=False), base_url="http://127.0.0.1:8080")
    assert "SECRET" not in client.get("/api/me").text

    ctx.store.set("pipelines", "p", {"name": "x", "repo": "https://gitlab.acme.org/team/x.git"})
    run = ctx.engine.create_run(ctx.store.get("pipelines", "p"), params={}, user="a@lab.org")
    bundle = ctx.engine.bundle(ctx.store.get("runs", run["id"]))
    assert bundle["scm"]["server"] == "https://gitlab.acme.org"
    assert "SECRET" not in json.dumps(bundle)
