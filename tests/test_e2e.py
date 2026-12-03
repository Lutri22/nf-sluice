"""End-to-end: real HTTP server, real head-job subprocess, fake Nextflow."""
import json
import os
import time
import urllib.error
import urllib.request

import pytest


def call(server, path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(server["url"] + path, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{e.code} {e.read().decode()}") from e


def wait_for(server, run_id, statuses, timeout=40):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = call(server, f"/api/runs/{run_id}")
        # terminal states also wait for the head job to exit (logs + reports uploaded)
        if r["status"] in statuses and (r["status"] in ("running", "starting") or r.get("head_exited")
                                        or r.get("phase") == "check-failed"):
            return r
        time.sleep(0.3)
    raise AssertionError(f"run {run_id} stuck in {r['status']} / {r.get('phase')}")


@pytest.fixture(scope="module")
def pipeline(server):
    return call(server, "/api/pipelines", {"repo": str(server["repo"]), "name": "rnaseq-lite"})


def launch(server, pipeline, **params):
    return call(server, "/api/runs", {"pipeline_id": pipeline["id"], "revision": "1.2.0",
                                      "params": {"input": "/tmp/none.csv", "outdir": "gs://b/{run_name}", **params}})


def test_pipeline_metadata(server, pipeline):
    assert pipeline["default_revision"] == "1.2.0"
    meta = call(server, f"/api/pipelines/{pipeline['id']}/meta?revision=1.2.0")
    assert meta["profiles"] == ["docker", "singularity", "test", "gcb"]
    assert "input_output_options" in meta["schema"]["$defs"]
    revs = call(server, f"/api/pipelines/{pipeline['id']}/revisions")
    assert revs["tags"][0]["name"] == "1.2.0"


def test_validation_blocks_bad_launch(server, pipeline):
    with pytest.raises(AssertionError, match="422"):
        call(server, "/api/runs", {"pipeline_id": pipeline["id"], "params": {"outdir": "x"}})


def test_successful_run_records_everything(server, pipeline):
    run = launch(server, pipeline)
    assert "{run_name}" not in run["params"]["outdir"]
    done = wait_for(server, run["id"], {"succeeded", "failed"})
    assert done["status"] == "succeeded", done.get("error_message")
    assert done["session_id"] and done["nf_version"] == "25.10.0"
    assert len(done["tasks"]) == 1 + 4 * 5 + 1
    assert all(t["status"] == "COMPLETED" for t in done["tasks"])
    assert {n["label"] for n in done["dag"]["nodes"] if n["kind"] == "process"} >= {"STAR_ALIGN", "MULTIQC"}
    assert done["cost"]["estimate"] > 0
    log = call(server, f"/api/runs/{run['id']}/log?file=console.log")
    assert "Pipeline completed successfully" in log["text"]
    assert "token" not in done  # the head-job secret never reaches the browser
    with urllib.request.urlopen(server["url"] + f"/api/runs/{run['id']}/files/report.html") as resp:
        assert b"report" in resp.read().lower()
        # pipeline-written HTML is sandboxed so it cannot act as the signed-in user
        assert resp.headers["Content-Security-Policy"].startswith("sandbox")
        assert resp.headers["X-Content-Type-Options"] == "nosniff"


def test_failure_then_resume_reuses_cache(server, pipeline):
    run = launch(server, pipeline, fail_at="STAR_ALIGN")
    failed = wait_for(server, run["id"], {"succeeded", "failed"})
    assert failed["status"] == "failed"
    assert "STAR_ALIGN" in failed["error_message"]
    resumed = call(server, f"/api/runs/{run['id']}/resume", {"params": {**failed["params"], "fail_at": ""}})
    assert resumed["lineage"] == failed["lineage"] and resumed["resume_of"] == run["id"]
    ok = wait_for(server, resumed["id"], {"succeeded", "failed"})
    assert ok["status"] == "succeeded"
    assert sum(t["status"] == "CACHED" for t in ok["tasks"]) > 0
    assert len(ok["lineage_runs"]) == 2


def test_cancel_stops_run(server, pipeline):
    os.environ["FAKE_NF_SPEED"] = "0.4"
    try:
        run = launch(server, pipeline)
        wait_for(server, run["id"], {"running"})
        time.sleep(1)
        call(server, f"/api/runs/{run['id']}/cancel", {})
        done = wait_for(server, run["id"], {"cancelled", "failed", "succeeded"}, timeout=60)
        assert done["status"] == "cancelled"
    finally:
        os.environ["FAKE_NF_SPEED"] = "8"


def test_schedule_fires_on_tick(server, pipeline):
    ctx = server["app"].state.ctx
    sch = call(server, "/api/schedules", {"name": "nightly", "pipeline_id": pipeline["id"], "cron": "0 2 * * *",
                                          "revision": "1.2.0", "params": {"input": "/tmp/x.csv", "outdir": "gs://b/{date}"}})
    assert sch["next_fire"] > time.time()
    ctx.store.patch("schedules", sch["id"], {"next_fire": time.time() - 1})  # pretend it is 02:00
    out = call(server, "/internal/tick", {})
    assert len(out["schedules"]) == 1
    run = wait_for(server, out["schedules"][0], {"succeeded", "failed"})
    assert run["origin"] == "schedule:nightly" and run["status"] == "succeeded"
    again = call(server, "/internal/tick", {})
    assert again["schedules"] == []  # next_fire moved to tomorrow


def test_bucket_trigger_per_folder_with_sentinel(server, pipeline):
    bucket = server["bucket"]
    (bucket / "old").mkdir()
    (bucket / "old" / "x_R1.fastq.gz").write_text("x")
    trig = call(server, "/api/triggers", {
        "name": "sequencer", "pipeline_id": pipeline["id"], "watch_uri": str(bucket), "pattern": "*.fastq.gz",
        "mode": "per_folder", "sentinel": "CopyComplete.txt", "settle_seconds": 0, "input_param": "input",
        "params": {"outdir": "gs://b/auto/{run_id}"}, "revision": "1.2.0", "ignore_existing": True})
    run_dir = bucket / "run_42"
    run_dir.mkdir()
    for s in ("A", "B"):
        for r in (1, 2):
            (run_dir / f"{s}_S1_L001_R{r}_001.fastq.gz").write_text("x")
    assert call(server, "/internal/tick", {})["triggers"] == []  # no sentinel yet
    (run_dir / "CopyComplete.txt").write_text("")
    fired = call(server, "/internal/tick", {})["triggers"]
    assert len(fired) == 1, [(t.get("last_error"), t.get("pending")) for t in call(server, "/api/triggers")]
    run = wait_for(server, fired[0], {"succeeded", "failed"})
    assert run["origin"] == "trigger:sequencer" and run["status"] == "succeeded", run.get("error_message")
    sheet = open(run["params"]["input"]).read().splitlines()
    assert sheet[0] == "sample,fastq_1,fastq_2,strandedness" and len(sheet) == 3  # default from schema_input.json
    # the samplesheet's samples flowed into the (fake) pipeline
    assert {t.get("tag") for t in run["tasks"] if t.get("tag")} == {"A", "B"}
    assert call(server, "/internal/tick", {})["triggers"] == []  # consumed, does not fire twice
    files = call(server, f"/api/triggers/{trig['id']}/files")
    assert any(f["consumed_by"] == "preexisting" for f in files)


def test_bucket_event_endpoint(server, pipeline):
    ctx = server["app"].state.ctx
    ctx.storage.roots.append("gs://seq-bucket/")
    call(server, "/api/triggers", {"name": "gcs", "pipeline_id": pipeline["id"], "watch_uri": "gs://seq-bucket/incoming/",
                                   "pattern": "*.fastq.gz", "mode": "batch", "settle_seconds": 3600, "ignore_existing": False})
    hit = call(server, "/internal/gcs-event", {"bucket": "seq-bucket", "name": "incoming/r1/A_R1.fastq.gz",
                                               "updated": "2026-12-02T21:00:00Z"})
    assert len(hit["matched_triggers"]) == 1
    miss = call(server, "/internal/gcs-event", {"bucket": "seq-bucket", "name": "elsewhere/A_R1.fastq.gz"})
    assert miss["matched_triggers"] == []


def test_audit_and_overview(server, pipeline):
    actions = {a["action"] for a in call(server, "/api/audit")}
    assert {"pipeline.add", "run.create", "run.cancel", "schedule.create", "trigger.create"} <= actions
    o = call(server, "/api/overview")
    assert o["week"]["runs"] >= 5 and o["week"]["failed"] >= 1
