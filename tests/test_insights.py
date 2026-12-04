"""Results browser, run comparison, budget limits and spot-VM retries."""
import time

import pytest
from starlette.testclient import TestClient

from nf_sluice import budget
from nf_sluice.main import build_context, create_app
from nf_sluice.settings import load_settings
from nf_sluice.store import SqliteStore


@pytest.fixture
def app(tmp_path, monkeypatch):
    def make(**env):
        for k, v in {"SLUICE_ENV_FILE": "/nonexistent", "SLUICE_DATA_DIR": str(tmp_path / "data"),
                     "SLUICE_MODE": "local", "SLUICE_STORAGE_ROOTS": str(tmp_path / "bucket"),
                     "SLUICE_EXECUTOR": "google-batch", **env}.items():
            monkeypatch.setenv(k, v)
        (tmp_path / "bucket").mkdir(exist_ok=True)
        ctx = build_context(load_settings(), SqliteStore(tmp_path / "t.db"))
        ctx.store.set("pipelines", "p", {"name": "rnaseq", "repo": "nf-core/rnaseq"})
        return ctx, TestClient(create_app(ctx, heartbeat=False), base_url="http://127.0.0.1:8080")
    return make


def _run(ctx, **params):
    return ctx.engine.create_run(ctx.store.get("pipelines", "p"), params=params, user="a@example.org")


# -- results ---------------------------------------------------------------------------------
def test_results_browser_lists_previews_and_sandboxes(app, tmp_path):
    ctx, client = app()
    out = tmp_path / "bucket" / "results" / "run1"
    (out / "multiqc" / "star_salmon").mkdir(parents=True)
    (out / "multiqc" / "star_salmon" / "multiqc_report.html").write_text("<html><script>x()</script></html>")
    (out / "salmon").mkdir()
    (out / "salmon" / "counts.tsv").write_text("gene\tLIVER_1\nACTB\t120\n")
    (out / "pipeline_info.txt").write_text("done")
    run = _run(ctx, outdir=str(out))

    top = client.get(f"/api/runs/{run['id']}/results").json()
    assert sorted(e["path"] for e in top["entries"]) == ["multiqc", "pipeline_info.txt", "salmon"]
    assert top["highlights"] == [{"name": "MultiQC report", "path": "multiqc/star_salmon/multiqc_report.html"}]
    sub = client.get(f"/api/runs/{run['id']}/results?path=salmon").json()
    assert [e["path"] for e in sub["entries"]] == ["salmon/counts.tsv"]

    tsv = client.get(f"/api/runs/{run['id']}/results/file?path=salmon/counts.tsv")
    assert tsv.status_code == 200 and tsv.text.startswith("gene") and tsv.headers["content-type"].startswith("text/plain")
    html = client.get(f"/api/runs/{run['id']}/results/file?path=multiqc/star_salmon/multiqc_report.html")
    assert html.headers["content-security-policy"].startswith("sandbox")  # pipeline HTML can't act as the user
    dl = client.get(f"/api/runs/{run['id']}/results/file?path=salmon/counts.tsv&download=1")
    assert "attachment" in dl.headers["content-disposition"]

    assert client.get(f"/api/runs/{run['id']}/results?path=../../..").status_code == 400
    assert client.get(f"/api/runs/{run['id']}/results/file?path=salmon/../../../t.db").status_code == 400
    elsewhere = _run(ctx, outdir="/etc")
    assert client.get(f"/api/runs/{elsewhere['id']}/results").status_code == 403
    assert client.get(f"/api/runs/{_run(ctx)['id']}/results").status_code == 404  # no --outdir


# -- comparison ----------------------------------------------------------------------------
def test_compare_two_runs(app):
    ctx, client = app()
    a = _run(ctx, input="a.csv", genome="GRCh38", star={"threads": 8})
    b = _run(ctx, input="b.csv", genome="GRCh38", star={"threads": 16}, skip_qc=True)
    for rid, rt, peak in ((a["id"], 60_000, 30e9), (b["id"], 30_000, 20e9)):
        ctx.store.task_patch(rid, 1, {"process": "NFCORE:RNASEQ:STAR_ALIGN", "status": "COMPLETED", "realtime": rt,
                                      "peak_rss": peak, "cpus": 8, "memory": 32e9})
    r = client.get(f"/api/compare?a={a['id']}&b={b['id']}").json()
    assert {p["key"]: (p["a"], p["b"]) for p in r["params"]} == {
        "input": ("a.csv", "b.csv"), "star.threads": (8, 16), "skip_qc": (None, True)}
    star = next(p for p in r["processes"] if p["process"] == "STAR_ALIGN")
    assert star["a"]["median_realtime"] == 60_000 and star["b"]["median_realtime"] == 30_000
    assert r["same_pipeline"] is True


# -- budget ----------------------------------------------------------------------------------
def test_monthly_budget_blocks_or_warns(app):
    ctx, client = app()
    spent = _run(ctx)
    ctx.engine.patch_run(spent["id"], {"cost": {"estimate": 12.5}})
    assert client.put("/api/settings/budget", json={"monthly_limit": 10, "action": "stop"}).status_code == 200
    assert client.get("/api/settings/budget").json()["month_spend"] == 12.5
    r = client.post("/api/runs", json={"pipeline_id": "p", "params": {}, "skip_validation": True})
    assert r.status_code == 409 and "limit" in r.json()["message"]
    # scheduled and triggered runs are recorded as not launched, with the reason
    run = ctx.automation._create(ctx.store.get("pipelines", "p"), params={}, origin="schedule:nightly")
    got = ctx.store.get("runs", run["id"])
    assert got["status"] == "failed" and got["error_message"].startswith("Not launched:")

    client.put("/api/settings/budget", json={"monthly_limit": 10, "action": "warn"})
    r = client.post("/api/runs", json={"pipeline_id": "p", "params": {}, "skip_validation": True})
    assert r.status_code == 200 and r.json()["budget"]["state"] == "month"
    assert client.put("/api/settings/budget", json={"monthly_limit": -1}).status_code == 422


def test_run_limit_stops_or_flags_a_running_run(app):
    ctx, client = app()
    client.put("/api/settings/budget", json={"run_limit": 0.01, "action": "stop"})
    run = _run(ctx)
    ctx.engine.patch_run(run["id"], {"status": "running"})
    now = time.time() * 1000
    ctx.store.task_patch(run["id"], 1, {"process": "X", "status": "COMPLETED", "cpus": 64, "memory": 256e9,
                                        "start": now - 3600_000, "complete": now, "realtime": 3600_000})
    assert budget.enforce(ctx.engine) == [run["id"]]
    got = ctx.store.get("runs", run["id"])
    assert got["budget"]["state"] == "stopped" and got["cancel_requested"] and got["cost"]["estimate"] > 0.01
    assert budget.enforce(ctx.engine) == []  # acts once

    client.put("/api/settings/budget", json={"run_limit": 0.01, "action": "warn"})
    other = _run(ctx)
    ctx.engine.patch_run(other["id"], {"status": "running"})
    ctx.store.task_patch(other["id"], 1, {"process": "X", "status": "COMPLETED", "cpus": 64, "memory": 256e9,
                                          "start": now - 3600_000, "complete": now, "realtime": 3600_000})
    budget.enforce(ctx.engine)
    got = ctx.store.get("runs", other["id"])
    assert got["budget"]["state"] == "over" and not got.get("cancel_requested")


def test_budgets_are_off_when_costs_are(app):
    ctx, client = app(SLUICE_EXECUTOR="slurm")
    client.put("/api/settings/budget", json={"monthly_limit": 0.01, "action": "stop"})
    ctx.engine.patch_run(_run(ctx)["id"], {"cost": {"estimate": 99}})
    assert client.post("/api/runs", json={"pipeline_id": "p", "params": {}, "skip_validation": True}).status_code == 200


# -- spot VMs ----------------------------------------------------------------------------------
def test_spot_retries_and_standard_vm_fallback(app):
    ctx, client = app(SLUICE_SPOT="true", SLUICE_SPOT_ATTEMPTS="2")
    run = _run(ctx)
    cfg = ctx.engine.build_config(ctx.store.get("runs", run["id"]), None)
    assert "google.batch.spot = true" in cfg and "google.batch.maxSpotAttempts = 2" in cfg

    # the run fails because spot VMs kept being reclaimed: it is resumed once on standard VMs
    ctx.engine.patch_run(run["id"], {"status": "running", "session_id": "s-1"})
    ctx.store.task_patch(run["id"], 7, {"process": "STAR_ALIGN", "status": "FAILED", "exit": 50001, "tag": "S1"})
    ctx.engine.finish(run["id"], status="failed")
    failed = ctx.store.get("runs", run["id"])
    again = ctx.store.get("runs", failed["spot_fallback"]["run_id"])
    assert again["origin"] == "spot-fallback" and again["spot"] is False and again["resume_of"] == run["id"]
    cfg = ctx.engine.build_config(again, None)
    assert "google.batch.spot = false" in cfg and "maxSpotAttempts" not in cfg

    # ... but only once, and not for other failures
    ctx.engine.patch_run(again["id"], {"status": "running", "session_id": "s-1"})
    ctx.store.task_patch(again["id"], 7, {"process": "STAR_ALIGN", "status": "FAILED", "exit": 50001})
    ctx.engine.finish(again["id"], status="failed")
    assert "spot_fallback" not in ctx.store.get("runs", again["id"])
    other = _run(ctx)
    ctx.engine.patch_run(other["id"], {"status": "running", "session_id": "s-2"})
    ctx.store.task_patch(other["id"], 1, {"process": "X", "status": "FAILED", "exit": 137})
    ctx.engine.finish(other["id"], status="failed")
    assert "spot_fallback" not in ctx.store.get("runs", other["id"])

    # resuming by hand can switch spot off too
    r = client.post(f"/api/runs/{again['id']}/resume", json={"spot": False}).json()
    assert r["spot"] is False
