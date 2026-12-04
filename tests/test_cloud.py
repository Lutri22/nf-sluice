"""Cloud-mode wiring without GCP: role split, IAP guard, Batch job request, bundle env."""
import os

import pytest
from starlette.testclient import TestClient

from nf_sluice.executors import BatchExecutor
from nf_sluice.main import build_context, create_app
from nf_sluice.settings import load_settings
from nf_sluice.store import SqliteStore

CLOUD_ENV = {
    "SLUICE_MODE": "cloud", "SLUICE_GCP_PROJECT": "p1", "SLUICE_GCP_REGION": "europe-west4",
    "SLUICE_WORK_DIR": "gs://b/work", "SLUICE_RUNS_URI": "gs://b/sluice/runs", "SLUICE_STAGING_URI": "gs://b/sluice",
    "SLUICE_HEAD_IMAGE": "europe-west4-docker.pkg.dev/p1/sluice/head:latest",
    "SLUICE_INGEST_URL": "https://sluice-ingest-123.europe-west4.run.app",
    "SLUICE_HEAD_SERVICE_ACCOUNT": "head@p1.iam.gserviceaccount.com", "SLUICE_SCM_SECRET": "gh-token",
    "SLUICE_STORAGE_ROOTS": "gs://seq/",
    "SLUICE_IAP_AUDIENCE": "/projects/123/locations/europe-west4/services/sluice",
}


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    for k, v in {**CLOUD_ENV, "SLUICE_DATA_DIR": str(tmp_path), "SLUICE_ENV_FILE": "/nonexistent"}.items():
        monkeypatch.setenv(k, v)

    def make(role):
        monkeypatch.setenv("SLUICE_SERVICE_ROLE", role)
        s = load_settings()
        return build_context(s, SqliteStore(tmp_path / f"{role}.db"))
    return make


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, params=None, json=None):
        self.calls.append((url, params, json))

        class R:
            status_code = 200
            text = ""
            def json(self_inner):
                return {"name": "projects/p1/locations/europe-west4/jobs/x"}
        return R()


def test_role_split_and_iap(cloud):
    ui = TestClient(create_app(cloud("ui"), heartbeat=False))
    assert ui.get("/api/me").status_code == 401          # no IAP assertion
    assert ui.post("/internal/tick").status_code == 404   # ingest routes not on the UI service
    ingest = TestClient(create_app(cloud("ingest"), heartbeat=False))
    assert ingest.get("/api/me").status_code == 404
    assert ingest.post("/internal/tick").status_code == 200


def test_batch_head_job_request(cloud):
    ctx = cloud("ingest")
    assert isinstance(ctx.executor, BatchExecutor)
    fake = FakeSession()
    ctx.executor._session = fake
    ctx.store.set("pipelines", "p", {"name": "rnaseq", "repo": "nf-core/rnaseq", "default_revision": "3.14.0"})
    run = ctx.engine.create_run({**ctx.store.get("pipelines", "p")}, params={"input": "gs://seq/s.csv"}, user="a@example.org")
    assert ctx.engine.dispatch() == [run["id"]]
    url, params, body = fake.calls[0]
    assert url.endswith("/projects/p1/locations/europe-west4/jobs") and params["job_id"] == f"sluice-{run['id']}"
    spec = body["taskGroups"][0]["taskSpec"]
    env = spec["runnables"][0]["environment"]
    assert env["variables"]["SLUICE_INGEST_URL"] == CLOUD_ENV["SLUICE_INGEST_URL"]
    assert env["variables"]["SLUICE_ID_TOKEN"] == "1"
    assert env["secretVariables"]["SLUICE_SCM_TOKEN"] == "projects/p1/secrets/gh-token/versions/latest"
    assert body["allocationPolicy"]["instances"][0]["policy"]["provisioningModel"] == "STANDARD"
    assert body["allocationPolicy"]["serviceAccount"]["email"] == CLOUD_ENV["SLUICE_HEAD_SERVICE_ACCOUNT"]
    assert ctx.store.get("runs", run["id"])["status"] == "starting"

    bundle = ctx.engine.bundle(ctx.store.get("runs", run["id"]))
    assert bundle["env"]["NXF_CLOUDCACHE_PATH"].startswith("gs://b/work")
    assert bundle["runs_uri"] == f"gs://b/sluice/runs/{run['id']}"
    cfg = bundle["config"]
    assert "process.executor = 'google-batch'" in cfg and "google.location = 'europe-west4'" in cfg
    assert f"'sluice-run': '{run['id']}'" in cfg and "'sluice-user': 'a'" in cfg


def test_private_ip_and_private_git_server(cloud, monkeypatch):
    for k, v in {"SLUICE_BATCH_PRIVATE_IP": "true", "SLUICE_BATCH_SUBNETWORK": "regions/europe-west4/subnetworks/hpc",
                 "SLUICE_GIT_SERVER": "https://gitlab.example.org", "SLUICE_SCM_TOKEN": "glpat-SECRET"}.items():
        monkeypatch.setenv(k, v)
    ctx = cloud("ingest")
    fake = FakeSession()
    ctx.executor._session = fake
    ctx.store.set("pipelines", "p", {"name": "x", "repo": "https://gitlab.example.org/team/x.git"})
    run = ctx.engine.create_run(ctx.store.get("pipelines", "p"), params={"input": "gs://seq/s.csv"}, user="a@example.org")
    ctx.engine.dispatch()
    _, _, body = fake.calls[0]
    nic = body["allocationPolicy"]["network"]["networkInterfaces"][0]
    assert nic == {"noExternalIpAddress": True, "subnetwork": "regions/europe-west4/subnetworks/hpc"}
    # the head job reads the token from Secret Manager; it is never in the request or the bundle
    assert body["taskGroups"][0]["taskSpec"]["runnables"][0]["environment"]["secretVariables"]["SLUICE_SCM_TOKEN"] \
        == "projects/p1/secrets/gh-token/versions/latest"
    bundle = ctx.engine.bundle(ctx.store.get("runs", run["id"]))
    assert "SECRET" not in repr(body) + repr(bundle)
    assert "google.batch.usePrivateAddress = true" in bundle["config"]
    assert bundle["scm"]["platform"] == "gitlab"


def test_gcs_event_feeds_trigger(cloud):
    ctx = cloud("ingest")
    client = TestClient(create_app(ctx, heartbeat=False))
    ctx.store.set("pipelines", "p", {"name": "rnaseq", "repo": "nf-core/rnaseq"})
    ctx.store.set("triggers", "t", {"name": "seq", "pipeline_id": "p", "watch_uri": "gs://seq/runs/", "pattern": "*.fastq.gz",
                                    "mode": "per_folder", "sentinel": "CopyComplete.txt", "enabled": True})
    for name in ("runs/r1/A_R1.fastq.gz", "runs/r1/A_R2.fastq.gz", "runs/r1/CopyComplete.txt", "other/x.fastq.gz"):
        client.post("/internal/gcs-event", json={"bucket": "seq", "name": name})
    files = ctx.store.query("trigger_files", {"trigger_id": "t"})
    assert sorted(f["kind"] for f in files) == ["data", "data", "sentinel"]
