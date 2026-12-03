"""Seed a demo nf-sluice server with realistic data for the README screenshots.

    SLUICE_DEMO_DIR=/tmp/nf-sluice-shots SLUICE_PORT=8091 ./nf-sluice.sh demo   # in one terminal
    python3 devtools/screenshots/seed.py                                         # in another
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("SLUICE_URL", "http://127.0.0.1:8091")
D = os.environ.get("SLUICE_DEMO_DIR", "/tmp/nf-sluice-shots")


def call(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        sys.exit(f"{path}: {e.code} {e.read().decode()}")


def wait(rid, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        r = call(f"/api/runs/{rid}")
        if r["status"] in ("succeeded", "failed", "cancelled") and r.get("head_exited"):
            return r
        time.sleep(0.5)
    sys.exit(f"run {rid} stuck: {r['status']}")


for _ in range(60):
    try:
        call("/api/me")
        break
    except Exception:
        time.sleep(1)

pipes = call("/api/pipelines")
p = next((x for x in pipes if x["name"] == "rnaseq-lite"), None) or call(
    "/api/pipelines", {"repo": f"{D}/repo", "name": "rnaseq-lite",
                       "description": "RNA-seq: QC, trimming, STAR alignment and Salmon quantification"})
pid = p["id"]

prev = call("/api/storage/samplesheet/preview", {"uri": f"{D}/bucket/run_001"})
sheet = call("/api/storage/samplesheet", {"rows": prev["rows"], "extra": {"strandedness": "auto"},
                                          "name": "run_001"})
params = {"input": sheet["uri"], "outdir": f"{D}/results/{{run_name}}", "genome": "GRCh38"}

call(f"/api/pipelines/{pid}/presets", {"name": "Human, stranded",
                                       "params": {"genome": "GRCh38", "aligner": "star_salmon"}})

ok = call("/api/runs", {"pipeline_id": pid, "revision": "1.2.0", "params": params, "labels": ["liver-brain"]})
wait(ok["id"])
bad = call("/api/runs", {"pipeline_id": pid, "revision": "1.2.0", "params": {**params, "fail_at": "STAR_ALIGN"}})
bad = wait(bad["id"])
res = call(f"/api/runs/{bad['id']}/resume", {"params": {**bad["params"], "fail_at": ""}})
wait(res["id"])

call("/api/schedules", {"name": "Nightly reference check", "pipeline_id": pid, "cron": "0 2 * * *",
                        "timezone": "Europe/London", "revision": "1.2.0",
                        "params": {**params, "outdir": f"{D}/results/nightly/{{date}}"}})
call("/api/triggers", {"name": "Sequencer drop-folder", "pipeline_id": pid, "watch_uri": f"{D}/bucket",
                       "mode": "per_folder", "sentinel": "CopyComplete.txt", "settle_seconds": 60,
                       "revision": "1.2.0", "params": {"outdir": f"{D}/results/auto/{{run_id}}"},
                       "samplesheet_extra": {"strandedness": "auto"}})

live = call("/api/runs", {"pipeline_id": pid, "revision": "1.2.0", "params": params})
print(json.dumps({"pipeline": pid, "ok": ok["id"], "failed": bad["id"], "resumed": res["id"], "live": live["id"]}))
