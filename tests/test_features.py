"""Pre-run validation, failure details, tuning, presets and notifications."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from test_e2e import call, wait_for


@pytest.fixture(scope="module")
def pipeline(server):
    return call(server, "/api/pipelines", {"repo": str(server["repo"]), "name": "rnaseq-checks"})


@pytest.fixture(scope="module")
def fastqs(server):
    d = server["bucket"] / "fq"
    d.mkdir(exist_ok=True)
    for s in ("A", "B"):
        for r in (1, 2):
            (d / f"{s}_R{r}.fastq.gz").write_text("x")
    return d


def sheet(server, name, text):
    p = server["bucket"] / name
    p.write_text(text)
    return str(p)


def validate(server, pipeline, params, **kw):
    return call(server, "/api/runs/validate", {"pipeline_id": pipeline["id"], "revision": "1.2.0",
                                               "params": params, **kw})


def test_valid_samplesheet_passes(server, pipeline, fastqs):
    s = sheet(server, "good.csv", f"sample,fastq_1,fastq_2,strandedness\nA,{fastqs}/A_R1.fastq.gz,{fastqs}/A_R2.fastq.gz,auto\n"
                                  f"B,{fastqs}/B_R1.fastq.gz,{fastqs}/B_R2.fastq.gz,reverse\n")
    rep = validate(server, pipeline, {"input": s, "outdir": "gs://r/x"})
    assert rep["ok"], rep["errors"]
    assert rep["checked"]["samplesheet_rows"] == 2 and rep["checked"]["files"] >= 5


def test_bad_samplesheet_reports_rows(server, pipeline, fastqs):
    s = sheet(server, "bad.csv", f"sample,fastq_1,fastq_2,strandedness\n"
                                 f"A B,{fastqs}/A_R1.fastq.gz,,auto\n"
                                 f"C,{fastqs}/missing_R1.fastq.gz,,sideways\n"
                                 f"D,{fastqs}/A_R1.fastq.gz,{fastqs}/B_R2.fq,forward\n")
    rep = validate(server, pipeline, {"input": s, "outdir": "gs://r/x"})
    assert not rep["ok"]
    msgs: dict = {}
    for e in rep["errors"]:
        msgs[(e.get("row"), e.get("column"))] = msgs.get((e.get("row"), e.get("column")), "") + " | " + e["message"]
    assert "cannot contain spaces" in msgs[(1, "sample")]
    assert "File not found" in msgs[(2, "fastq_1")]
    assert "Strandedness must be one of" in msgs[(2, "strandedness")]
    assert ".fastq.gz" in msgs[(3, "fastq_2")]
    assert any("Duplicate fastq_1" in e["message"] for e in rep["errors"])


def test_param_errors_and_warnings(server, pipeline):
    rep = validate(server, pipeline, {"input": "x.txt", "min_mapped_reads": 500, "aligner": "bwa", "made_up": 1},
                   profile="docker,nonsense")
    assert not rep["ok"]
    by = {e["param"]: e["message"] for e in rep["errors"]}
    assert "Must be at most 100" in by["min_mapped_reads"]
    assert "Must be one of" in by["aligner"]
    assert "outdir" in by and by["outdir"] == "Required"
    assert any("--made_up" in w["message"] for w in rep["warnings"])
    assert any("nonsense" in w["message"] for w in rep["warnings"])
    # trigger mode: input is filled in later, so it is skipped
    rep2 = validate(server, pipeline, {"outdir": "gs://r/x"}, skip=["input"])
    assert rep2["ok"], rep2["errors"]


def test_launch_is_blocked_by_check(server, pipeline, fastqs):
    s = sheet(server, "bad2.csv", "sample,fastq_1,strandedness\nA,nope.txt,auto\n")
    with pytest.raises(AssertionError, match="pre-run check"):
        call(server, "/api/runs", {"pipeline_id": pipeline["id"], "params": {"input": s, "outdir": "gs://r"}})


class Hook(BaseHTTPRequestHandler):
    got: list = []

    def do_POST(self):  # noqa: N802
        Hook.got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def test_failure_details_and_notification(server, pipeline, fastqs):
    srv = HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    hook = f"http://127.0.0.1:{srv.server_address[1]}/hook"
    call(server, "/api/settings/notifications", {"slack_webhook": hook, "events": ["failed"]}, method="PUT")
    s = sheet(server, "ok.csv", f"sample,fastq_1,strandedness\nA,{fastqs}/A_R1.fastq.gz,auto\n")
    run = call(server, "/api/runs", {"pipeline_id": pipeline["id"], "revision": "1.2.0",
                                     "params": {"input": s, "outdir": "gs://r/x", "fail_at": "STAR_ALIGN"}})
    done = wait_for(server, run["id"], {"failed", "succeeded"})
    f = done["failure"]
    assert f["process"].endswith("STAR_ALIGN") and f["exit"] == 137
    assert "not enough memory" in f["excerpt"]
    tf = call(server, f"/api/runs/{run['id']}/tasks/{f['task_id']}/file?name=.command.sh")
    assert not tf["missing"] and "star_align" in tf["text"]
    for _ in range(50):
        if Hook.got:
            break
        time.sleep(0.1)
    assert Hook.got and "failed" in Hook.got[-1]["text"] and "STAR_ALIGN" in Hook.got[-1]["text"]
    masked = call(server, "/api/settings/notifications")
    assert masked["slack_webhook"].endswith("…") and masked["slack_webhook_set"]
    call(server, "/api/settings/notifications", {"slack_webhook": "", "events": ["failed"]}, method="PUT")
    srv.shutdown()


def test_tuning_and_apply(server, pipeline, fastqs):
    s = sheet(server, "tune.csv", f"sample,fastq_1,strandedness\nA,{fastqs}/A_R1.fastq.gz,auto\nB,{fastqs}/B_R1.fastq.gz,auto\n")
    run = call(server, "/api/runs", {"pipeline_id": pipeline["id"], "revision": "1.2.0",
                                     "params": {"input": s, "outdir": "gs://r/t"}})
    assert wait_for(server, run["id"], {"failed", "succeeded"})["status"] == "succeeded"
    t = call(server, f"/api/runs/{run['id']}/tuning")
    rows = {r["process"]: r for r in t["processes"]}
    assert rows["STAR_ALIGN"]["verdict"] == "at-risk" and rows["STAR_ALIGN"]["suggested"]["memory"] > rows["STAR_ALIGN"]["requested"]["memory"]
    assert rows["FASTQC"]["verdict"] == "oversized" and rows["FASTQC"]["saving"] > 0
    assert "withName: 'FASTQC'" in t["config"]
    pt = call(server, f"/api/pipelines/{pipeline['id']}/tuning")
    assert pt["runs"] >= 1 and not pt["applied"]
    out = call(server, f"/api/pipelines/{pipeline['id']}/tuning/apply", {"config": t["config"]})
    out2 = call(server, f"/api/pipelines/{pipeline['id']}/tuning/apply", {"config": "process { cpus = 1 }"})
    assert out2["extra_config"].count("nf-cockpit tuning") == 2 and "FASTQC" not in out2["extra_config"]
    assert call(server, f"/api/pipelines/{pipeline['id']}/tuning")["applied"]


def test_presets(server, pipeline):
    p = call(server, f"/api/pipelines/{pipeline['id']}/presets",
             {"name": "Human stranded", "params": {"genome": "GRCh38", "aligner": "star_salmon"}, "profile": "docker"})
    again = call(server, f"/api/pipelines/{pipeline['id']}/presets",
                 {"name": "human stranded", "params": {"genome": "GRCh37"}})
    assert again["id"] == p["id"] and again["params"] == {"genome": "GRCh37"}
    assert len(call(server, f"/api/pipelines/{pipeline['id']}/presets")) == 1
    call(server, f"/api/presets/{p['id']}", method="DELETE")
    assert call(server, f"/api/pipelines/{pipeline['id']}/presets") == []


def test_scheduled_run_with_bad_params_fails_fast(server, pipeline):
    ctx = server["app"].state.ctx
    sch = call(server, "/api/schedules", {"name": "broken nightly", "pipeline_id": pipeline["id"], "cron": "0 3 * * *",
                                          "revision": "1.2.0", "params": {"input": "not-a-csv", "outdir": "gs://r"}})
    ctx.store.patch("schedules", sch["id"], {"next_fire": time.time() - 1})
    fired = call(server, "/internal/tick", {})["schedules"]
    run = call(server, f"/api/runs/{fired[0]}")
    assert run["status"] == "failed" and run["phase"] == "check-failed"
    assert "pre-run check" in run["error_message"]
    ctx.store.patch("schedules", sch["id"], {"enabled": False})
