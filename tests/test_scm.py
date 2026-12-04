"""Private pipeline repositories: one token per repository, group or server, never exposed."""
import json
import os
import subprocess

import pytest
from starlette.testclient import TestClient

from nf_sluice import pipelines
from nf_sluice.credentials import CredentialError, Credentials, parse
from nf_sluice.main import build_context, create_app
from nf_sluice.scm import ScmConfigError, nextflow_scm_file, provider
from nf_sluice.settings import load_settings
from nf_sluice.store import SqliteStore

TOKEN = "glpat-SECRET'tok\\en"
CREDS = [
    {"name": "rnaseq", "prefix": "https://gitlab.example.org/genomics/rnaseq", "secret": "git-rnaseq"},
    {"name": "genomics", "prefix": "https://gitlab.example.org/genomics/", "secret": "git-genomics"},
    {"name": "chip", "prefix": "https://github.com/example-bio/chipseq", "secret": "git-chip"},
]
TOKENS = {"projects/p1/secrets/git-rnaseq/versions/latest": "glpat-RNASEQ-SECRET",
          "projects/p1/secrets/git-genomics/versions/latest": "glpat-GROUP-SECRET",
          "projects/p1/secrets/git-chip/versions/latest": "ghp_CHIP-SECRET"}


@pytest.fixture(autouse=True)
def _reset_git_auth():
    yield
    pipelines.configure_git_auth(None)


def registry(entries=CREDS, cloud=True):
    fetched = []

    def fetch(resource):
        fetched.append(resource)
        return TOKENS[resource]
    return Credentials(parse(json.dumps(entries), legacy={}, cloud=cloud), "p1", fetch=fetch), fetched


# -- matching ------------------------------------------------------------------------------
@pytest.mark.parametrize("url,expected", [
    ("https://gitlab.example.org/genomics/rnaseq", "rnaseq"),
    ("https://gitlab.example.org/genomics/rnaseq.git", "rnaseq"),
    ("https://GITLAB.example.org/genomics/rnaseq/", "rnaseq"),
    ("https://gitlab.example.org/genomics/rnaseq-dev", "genomics"),   # whole path segments only
    ("https://gitlab.example.org/genomics/sub/variant-calling", "genomics"),
    ("https://gitlab.example.org/other/x", None),
    ("https://github.com/example-bio/chipseq", "chip"),
    ("https://github.com/nf-core/rnaseq", None),                    # public: no token at all
    ("https://gitlab.example.org.evil.example/genomics/rnaseq", None),
])
def test_each_repository_gets_the_most_specific_credential(url, expected):
    reg, _ = registry()
    cred = reg.for_repo(url)
    assert (cred.name if cred else None) == expected


def test_git_sends_a_token_only_to_its_own_repository(tmp_path):
    reg, fetched = registry()
    env = reg.git_env("https://gitlab.example.org/genomics/rnaseq")
    assert fetched == ["projects/p1/secrets/git-rnaseq/versions/latest"]

    def header_for(url):
        # Run outside any repository and ignore global/system config, so git sees only what
        # nf-sluice sets (a CI checkout, for one, keeps its own GitHub header in .git/config).
        r = subprocess.run(["git", "config", "--get-urlmatch", "http.extraheader", url], cwd=tmp_path,
                           env={**os.environ, **env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                                "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)},
                           capture_output=True, text=True)
        return r.stdout.strip()

    assert header_for("https://gitlab.example.org/genomics/rnaseq/info/refs").startswith("Authorization: Basic ")
    assert header_for("https://gitlab.example.org/genomics/rnaseq.git/info/refs").startswith("Authorization: Basic ")
    for other in ("https://gitlab.example.org/genomics/rnaseq-dev/info/refs",
                  "https://gitlab.example.org/genomics/other/info/refs",
                  "https://github.com/nf-core/rnaseq/info/refs"):
        assert header_for(other) == "", other
    assert reg.git_env("https://github.com/nf-core/rnaseq") == {}
    reg.git_env("https://gitlab.example.org/genomics/rnaseq")
    assert len(fetched) == 1  # cached, not re-read from Secret Manager each time


# -- configuration ---------------------------------------------------------------------------
@pytest.mark.parametrize("entries,cloud,match", [
    ([{"prefix": "https://git.example.org/x", "secret": "s"}], True, "SLUICE_GIT_PLATFORM"),
    ([{"prefix": "gitlab.example.org/x", "secret": "s"}], True, "must be a URL"),
    ([{"prefix": "https://gitlab.example.org/x"}], True, "needs a secret"),
    ([{"prefix": "https://gitlab.example.org/x", "token_env": "T"}], True, "Secret Manager"),
    ([{"prefix": "https://gitlab.example.org/x", "token": "glpat-123"}], False, "unknown field"),
    ([{"prefix": "https://gitlab.example.org/x", "secret": "a"}, {"prefix": "https://gitlab.example.org/x/", "secret": "b"}],
     True, "Two Git credentials"),
])
def test_bad_credential_settings_are_refused(entries, cloud, match):
    with pytest.raises(CredentialError, match=match):
        parse(json.dumps(entries), legacy={}, cloud=cloud)


def test_single_server_settings_still_work(monkeypatch):
    creds = parse("", legacy={"server": "https://gitlab.example.org", "secret": "git-token"}, cloud=True)
    assert [(c.name, c.prefix, c.platform) for c in creds] == [("default", "https://gitlab.example.org", "gitlab")]


def test_provider_and_scm_file():
    assert provider("") == {"server": "https://github.com", "platform": "github", "user": "x-access-token", "name": "github"}
    with pytest.raises(ScmConfigError, match="SLUICE_GIT_USER"):
        provider("https://dev.azure.com", "azurerepos")
    gl = nextflow_scm_file(provider("https://gitlab.example.org"), TOKEN)
    assert "server = 'https://gitlab.example.org'" in gl and "platform = 'gitlab'" in gl
    escaped = "'glpat-SECRET\\'tok\\\\en'"  # quotes and backslashes can't break out of the Groovy string
    assert f"password = {escaped}" in gl and f"token = {escaped}" in gl


# -- end to end in the app ------------------------------------------------------------------
def _local(tmp_path, monkeypatch, **env):
    for k, v in {"SLUICE_ENV_FILE": "/nonexistent", "SLUICE_DATA_DIR": str(tmp_path),
                 "SLUICE_STORAGE_ROOTS": str(tmp_path), "SLUICE_MODE": "local", **env}.items():
        monkeypatch.setenv(k, v)
    return build_context(load_settings(), SqliteStore(tmp_path / "t.db"))


def test_bad_credentials_stop_start_up(tmp_path, monkeypatch):
    with pytest.raises(RuntimeError, match="needs a secret"):
        _local(tmp_path, monkeypatch, SLUICE_GIT_CREDENTIALS='[{"prefix": "https://gitlab.example.org/x"}]')


def test_tokens_never_reach_the_browser_the_bundle_or_other_runs(tmp_path, monkeypatch):
    creds = [{"name": "rnaseq", "prefix": "https://gitlab.example.org/genomics/rnaseq", "token_env": "TOK_RNASEQ"},
             {"name": "chip", "prefix": "https://gitlab.example.org/genomics/chip", "token_env": "TOK_CHIP"}]
    ctx = _local(tmp_path, monkeypatch, SLUICE_GIT_CREDENTIALS=json.dumps(creds),
                 TOK_RNASEQ="glpat-RNASEQ-SECRET", TOK_CHIP="glpat-CHIP-SECRET")
    assert "SECRET" not in repr(ctx.settings) + repr(ctx.credentials)

    client = TestClient(create_app(ctx, heartbeat=False), base_url="http://127.0.0.1:8080")
    ctx.store.set("pipelines", "p", {"name": "rnaseq", "repo": "https://gitlab.example.org/genomics/rnaseq"})
    for path in ("/api/me", "/api/pipelines"):
        assert "SECRET" not in client.get(path).text
    assert client.get("/api/pipelines").json()[0]["credential"] == "rnaseq"

    run = ctx.engine.create_run(ctx.store.get("pipelines", "p"), params={}, user="a@example.org")
    bundle = ctx.engine.bundle(ctx.store.get("runs", run["id"]))
    assert bundle["scm"]["credential"] == "rnaseq" and "SECRET" not in json.dumps(bundle)

    # the head process gets this run's token only; other repositories' tokens are stripped
    captured = {}
    monkeypatch.setattr("subprocess.Popen", lambda cmd, env, **kw: captured.update(env) or type("P", (), {"pid": 1})())
    ctx.executor.submit(ctx.store.get("runs", run["id"]))
    assert captured["SLUICE_SCM_TOKEN"] == "glpat-RNASEQ-SECRET"
    assert "TOK_CHIP" not in captured and "TOK_RNASEQ" not in captured


def test_head_job_scrubs_the_token_from_what_it_uploads(tmp_path, monkeypatch):
    import importlib
    import sys
    monkeypatch.setenv("SLUICE_SCM_TOKEN", "glpat-HEAD-SECRET")
    monkeypatch.setenv("SLUICE_HEAD_DIR", str(tmp_path / "head"))
    monkeypatch.syspath_prepend(str(pipelines.__file__.rsplit("/", 1)[0]))
    sys.modules.pop("headjob", None)
    head = importlib.import_module("headjob")
    assert "SLUICE_SCM_TOKEN" not in os.environ  # Nextflow and the pipeline's tasks won't inherit it
    assert head.redact("fatal: auth glpat-HEAD-SECRET failed") == "fatal: auth [redacted] failed"
    log = tmp_path / "nextflow.log"
    log.write_text("password=glpat-HEAD-SECRET\n")
    head.put_file(log, str(tmp_path / "uploaded"))
    assert (tmp_path / "uploaded" / "nextflow.log").read_text() == "password=[redacted]\n"


def test_urls_with_credentials_are_refused(tmp_path, monkeypatch):
    ctx = _local(tmp_path, monkeypatch)
    client = TestClient(create_app(ctx, heartbeat=False), base_url="http://127.0.0.1:8080")
    r = client.post("/api/pipelines", json={"repo": "https://oauth2:glpat-SECRET@gitlab.example.org/genomics/x"})
    assert r.status_code == 400 and "token" in r.json()["message"]
    assert ctx.store.query("pipelines") == [] and "SECRET" not in json.dumps(ctx.store.query("audit"))
