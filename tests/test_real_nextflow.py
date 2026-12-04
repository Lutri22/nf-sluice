"""Integration tests with real Nextflow (not the simulator).

They run only when SLUICE_TEST_NEXTFLOW points to a working `nextflow` (CI installs one):

    SLUICE_TEST_NEXTFLOW=$(which nextflow) python -m pytest tests/test_real_nextflow.py

The whole path is real: nf-sluice's API, its head job, Nextflow with the local executor, and the
weblog events, trace, DAG and reports Nextflow produces. This catches format changes between
Nextflow releases that the simulator can't.
"""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NEXTFLOW = os.environ.get("SLUICE_TEST_NEXTFLOW", "")
pytestmark = pytest.mark.skipif(not NEXTFLOW or not Path(NEXTFLOW).exists(),
                                reason="set SLUICE_TEST_NEXTFLOW to a real nextflow to run these")
TIMEOUT = 420  # first runs download Nextflow plugins and start a JVM per task


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def real(tmp_path_factory):
    import uvicorn

    base = tmp_path_factory.mktemp("realnf")
    repo = base / "real-pipeline"
    shutil.copytree(ROOT / "devtools" / "real-pipeline", repo)
    git = ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
    for cmd in (["git", "init", "-q", "-b", "main"], git + ["add", "."], git + ["commit", "-qm", "init"],
                ["git", "tag", "1.0.0"]):
        subprocess.run(cmd, cwd=repo, check=True)
    data = base / "bucket" / "run_A"
    data.mkdir(parents=True)
    for s in ("LIVER_1", "LIVER_2"):
        (data / f"{s}_R1.fastq.gz").write_text("ACGT" * 200)
    sheet = base / "bucket" / "samplesheet.csv"
    sheet.write_text("sample,fastq_1\n" + "".join(f"{s},{data}/{s}_R1.fastq.gz\n" for s in ("LIVER_1", "LIVER_2")))

    port = _free_port()
    env = {
        "SLUICE_ENV_FILE": str(base / "none.env"), "SLUICE_MODE": "local", "SLUICE_EXECUTOR": "local",
        "SLUICE_DATA_DIR": str(base / "data"), "SLUICE_WORK_DIR": str(base / "work"),
        "SLUICE_STORAGE_ROOTS": str(base / "bucket"), "SLUICE_NEXTFLOW_BIN": NEXTFLOW,
        "SLUICE_PORT": str(port), "SLUICE_INGEST_URL": f"http://127.0.0.1:{port}",
        "SLUICE_PUBLIC_URL": f"http://127.0.0.1:{port}", "SLUICE_TRIGGER_POLL_SECONDS": "0",
        "SLUICE_TICK_SECONDS": "2",
    }
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        from nf_sluice.main import build_context, create_app
        from nf_sluice.settings import load_settings
        app = create_app(build_context(load_settings()), heartbeat=True)
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}"
    pipeline = call(url, "/api/pipelines", {"repo": str(repo), "name": "real-pipeline"})
    yield {"url": url, "pipeline": pipeline, "sheet": str(sheet), "base": base}
    srv.should_exit = True


def call(url, path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url + path, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raise AssertionError(f"{e.code} {e.read().decode()}") from e


def wait_done(real, run_id):
    deadline = time.time() + TIMEOUT
    while time.time() < deadline:
        r = call(real["url"], f"/api/runs/{run_id}")
        if r["status"] in ("succeeded", "failed", "cancelled") and r.get("head_exited"):
            return r
        time.sleep(1)
    log = call(real["url"], f"/api/runs/{run_id}/log?file=head.log")["text"][-3000:]
    raise AssertionError(f"run {run_id} stuck in {r['status']}/{r.get('phase')}\n{log}")


def logs(real, run_id):
    out = []
    for f in ("head.log", "console.log", "nextflow.log"):
        text = call(real["url"], f"/api/runs/{run_id}/log?file={f}")["text"]
        out.append(f"--- {f}\n{text[-2500:]}")
    return "\n".join(out)


def launch(real, **params):
    return call(real["url"], "/api/runs", {"pipeline_id": real["pipeline"]["id"], "revision": "1.0.0",
                                           "params": {"input": real["sheet"], "outdir": str(real["base"] / "out"),
                                                      **params}})


def test_metadata_comes_from_the_real_repository(real):
    meta = call(real["url"], f"/api/pipelines/{real['pipeline']['id']}/meta?revision=1.0.0")
    assert "input_output_options" in meta["schema"]["$defs"]
    assert real["pipeline"]["default_revision"] == "1.0.0"


def test_a_real_run_is_recorded_completely(real):
    run = wait_done(real, launch(real)["id"])
    assert run["status"] == "succeeded", (run.get("error_message"), logs(real, run["id"]))
    assert run["nf_version"].startswith(("24.", "25.", "26.")), run.get("nf_version")
    tasks = run["tasks"]
    by_proc = {}
    for t in tasks:
        by_proc.setdefault(t["process"].split(":")[-1], []).append(t)
    assert {k: len(v) for k, v in by_proc.items()} == {"COUNT": 2, "ALIGN": 2, "REPORT": 1}, by_proc.keys()
    assert all(t["status"] == "COMPLETED" for t in tasks)
    # resource fields from Nextflow's trace drive the task panel, cost and right-sizing
    align = by_proc["ALIGN"][0]
    assert align["cpus"] == 1 and align["memory"] == 512 * 1024 ** 2
    assert align.get("realtime", 0) > 0 and align.get("workdir")
    labels = {n["label"] for n in run["dag"]["nodes"] if n["kind"] == "process"}
    assert labels >= {"COUNT", "ALIGN", "REPORT"}, labels
    with urllib.request.urlopen(real["url"] + f"/api/runs/{run['id']}/files/report.html") as r:
        assert b"<html" in r.read(2000).lower()
    trace = urllib.request.urlopen(real["url"] + f"/api/runs/{run['id']}/files/trace.txt").read().decode()
    assert "ALIGN" in trace and "peak_rss" in trace.splitlines()[0]
    tuning = call(real["url"], f"/api/runs/{run['id']}/tuning")
    assert {r["process"] for r in tuning["processes"]} >= {"COUNT", "ALIGN"}
    assert (real["base"] / "out" / "summary.txt").exists()


def test_failure_details_and_resume_with_real_cache(real):
    failed = wait_done(real, launch(real, fail_at="ALIGN")["id"])
    assert failed["status"] == "failed"
    assert failed["error_message"].startswith("ALIGN (LIVER_2) failed with exit code 137"), json.dumps(
        {"msg": failed["error_message"], "failure": failed.get("failure"),
         "tasks": [(t["process"], t.get("tag"), t["status"], t.get("exit")) for t in failed["tasks"]]}, indent=1)
    fail = failed.get("failure") or {}
    assert fail.get("process", "").endswith("ALIGN") and fail.get("tag") == "LIVER_2", fail
    assert fail.get("exit") == 137 and "not enough memory" in fail.get("excerpt", ""), fail

    resumed = call(real["url"], f"/api/runs/{failed['id']}/resume", {"params": {**failed["params"], "fail_at": ""}})
    ok = wait_done(real, resumed["id"])
    assert ok["status"] == "succeeded", ok.get("error_message")
    # Both COUNT tasks come from the cache. ALIGN reruns for both samples: its script reads
    # params.fail_at, which changed, and Nextflow includes it in the task hash.
    states = sorted((t["process"].split(":")[-1], t.get("tag") or "", t["status"]) for t in ok["tasks"])
    assert states == [("ALIGN", "LIVER_1", "COMPLETED"), ("ALIGN", "LIVER_2", "COMPLETED"),
                      ("COUNT", "LIVER_1", "CACHED"), ("COUNT", "LIVER_2", "CACHED"), ("REPORT", "", "COMPLETED")], states
    assert len(ok["lineage_runs"]) == 2
