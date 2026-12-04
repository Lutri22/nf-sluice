#!/usr/bin/env python3
"""Nextflow head-job entrypoint. Standard library only.

The same script runs in both modes:

* local mode – started by nf-sluice as a subprocess on the laptop / VM;
* cloud mode – the command of a Google Batch "head" job (see Dockerfile.head),
  so no VM has to stay up while a pipeline runs.

It fetches the launch bundle from nf-sluice, runs ``nextflow run`` with a
local weblog forwarder (which batches events and adds a Google ID token), keeps
logs synced to the run folder, polls for cancel requests, uploads reports and
reports the exit code.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUN_ID = os.environ.get("SLUICE_RUN_ID", "")
TOKEN = os.environ.get("SLUICE_RUN_TOKEN", "")
INGEST = os.environ.get("SLUICE_INGEST_URL", "http://127.0.0.1:8080").rstrip("/")
USE_ID_TOKEN = os.environ.get("SLUICE_ID_TOKEN", "0") == "1"
NEXTFLOW = os.environ.get("SLUICE_NEXTFLOW_BIN", "nextflow")
# Local mode reuses one launch dir per lineage so `-resume` finds Nextflow's cache;
# cloud mode relies on NXF_CLOUDCACHE_PATH instead.
WORK = Path(os.environ.get("SLUICE_HEAD_DIR", "/tmp/sluice-head")) / (os.environ.get("SLUICE_LAUNCH_KEY") or RUN_ID)
METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default"
BASE = f"{INGEST}/internal/head/{RUN_ID}/{TOKEN}"
# The Git token for a private pipeline repository, read once and removed from the environment so
# neither Nextflow nor the pipeline's tasks inherit it. Anything this process logs, posts or
# uploads is scrubbed of it, in case a tool ever prints it.
SCM_TOKEN = os.environ.pop("SLUICE_SCM_TOKEN", "").strip()


def redact(text: str) -> str:
    if SCM_TOKEN and len(SCM_TOKEN) >= 6:
        text = text.replace(SCM_TOKEN, "[redacted]")
    return text


def log(msg: str) -> None:
    print(f"[sluice-head] {time.strftime('%H:%M:%S')} {redact(msg)}", flush=True)


# -- Google credentials from the metadata server ---------------------------------
class _Tokens:
    def __init__(self):
        self._id = (None, 0.0)
        self._access = (None, 0.0)
        self._lock = threading.Lock()

    def _meta(self, path: str) -> str:
        req = urllib.request.Request(f"{METADATA}/{path}", headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read().decode()

    def id_token(self) -> str | None:
        if not USE_ID_TOKEN:
            return None
        with self._lock:
            tok, exp = self._id
            if not tok or time.time() > exp:
                aud = urllib.parse.quote(INGEST, safe="")
                tok = self._meta(f"identity?audience={aud}&format=full")
                self._id = (tok, time.time() + 45 * 60)
            return tok

    def access_token(self) -> str:
        with self._lock:
            tok, exp = self._access
            if not tok or time.time() > exp:
                data = json.loads(self._meta("token"))
                tok = data["access_token"]
                self._access = (tok, time.time() + int(data.get("expires_in", 600)) - 60)
            return tok


TOKENS = _Tokens()


def api(path: str, payload=None, method: str | None = None, timeout: float = 30):
    data = None if payload is None else redact(json.dumps(payload)).encode()
    headers = {"Content-Type": "application/json"}
    tok = TOKENS.id_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    req = urllib.request.Request(BASE + path, data=data, headers=headers,
                                 method=method or ("POST" if data is not None else "GET"))
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                return json.loads(body) if body else None
        except Exception as exc:  # retry transient failures (cold starts, 429, 5xx)
            if attempt == 4:
                raise
            log(f"api {path} failed ({exc}); retrying")
            time.sleep(2 ** attempt)


# -- storage: local paths or gs:// via the JSON API -------------------------------
def put_file(local: Path, dest_dir: str, name: str | None = None) -> None:
    if not local.is_file():
        return
    name = name or local.name
    data = local.read_bytes()
    if SCM_TOKEN and SCM_TOKEN.encode() in data:  # logs and reports never carry the token
        data = data.replace(SCM_TOKEN.encode(), b"[redacted]")
    if dest_dir.startswith("gs://"):
        bucket, _, prefix = dest_dir[5:].partition("/")
        obj = f"{prefix.rstrip('/')}/{name}" if prefix else name
        url = (f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o"
               f"?uploadType=media&name={urllib.parse.quote(obj, safe='')}")
        ctype = "text/html" if name.endswith(".html") else "text/plain"
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Authorization": f"Bearer {TOKENS.access_token()}", "Content-Type": ctype})
        with urllib.request.urlopen(req, timeout=60):
            pass
    else:
        Path(dest_dir).mkdir(parents=True, exist_ok=True)
        dest = Path(dest_dir) / name
        if local.resolve() != dest.resolve() or data != local.read_bytes():
            dest.write_bytes(data)


# -- weblog forwarder --------------------------------------------------------------

def weblog_config(url: str) -> str:
    """Nextflow config that sends task events to `url`. Nextflow 26.10 removed -with-weblog in favour
    of the nf-weblog plugin; this works from 25.10 on. Plugins listed here are added to the
    pipeline's own (nf-schema and the like), not swapped for them."""
    return ("\n// nf-sluice: live run and task events\n"
            "plugins { id 'nf-weblog' }\n"
            f"weblog {{ enabled = true; url = '{url}' }}\n")


EVENTS: queue.Queue = queue.Queue()


class _Weblog(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            EVENTS.put(json.loads(body))
        except json.JSONDecodeError:
            pass
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


_CACHED_SEEN: set[str] = set()


def queue_cached_tasks(trace_file: Path) -> int:
    """Nextflow's weblog doesn't announce tasks reused from the cache on -resume, but its trace
    file lists them as CACHED. Pass those on as task events so the run view shows them."""
    try:
        lines = trace_file.read_text().splitlines()
    except OSError:
        return 0
    if len(lines) < 2:
        return 0
    cols = lines[0].split("\t")
    added = 0
    for line in lines[1:]:
        row = dict(zip(cols, line.split("\t")))
        tid = row.get("task_id", "")
        if row.get("status") != "CACHED" or not tid.isdigit() or tid in _CACHED_SEEN:
            continue
        _CACHED_SEEN.add(tid)
        name = row.get("name", "")
        process, _, tag = name.partition(" (")
        trace = {"task_id": int(tid), "name": name, "process": process, "status": "CACHED",
                 "hash": row.get("hash"), "native_id": row.get("native_id")}
        if tag.endswith(")"):
            trace["tag"] = tag[:-1]
        if (row.get("exit") or "").lstrip("-").isdigit():
            trace["exit"] = int(row["exit"])
        EVENTS.put({"event": "process_completed", "trace": trace})
        added += 1
    return added


def _forward_loop(stop: threading.Event) -> None:
    while not (stop.is_set() and EVENTS.empty()):
        batch = []
        try:
            batch.append(EVENTS.get(timeout=1))
            while len(batch) < 250:
                batch.append(EVENTS.get_nowait())
        except queue.Empty:
            pass
        if batch:
            try:
                api("/events", batch)
            except Exception as exc:
                log(f"dropping {len(batch)} events: {exc}")


def checkout_local(repo: str, rev: str) -> str:
    """Check out one revision (tag, branch or commit) of a local Git repository into the launch
    folder. The path stays the same for every run of a lineage, which keeps -resume working."""
    dest = WORK / "pipeline"
    if dest.exists():
        shutil.rmtree(dest)
    git = ["git", "-c", "advice.detachedHead=false"]
    r = subprocess.run(git + ["clone", "--quiet", "--depth", "1", "--branch", rev, f"file://{Path(repo).resolve()}",
                              str(dest)], capture_output=True, text=True)
    if r.returncode != 0:  # a commit SHA: full clone, then check it out
        if dest.exists():
            shutil.rmtree(dest)
        subprocess.run(git + ["clone", "--quiet", str(Path(repo).resolve()), str(dest)],
                       check=True, capture_output=True, text=True)
        subprocess.run(git + ["checkout", "--quiet", rev], cwd=dest, check=True, capture_output=True, text=True)
    return str(dest)


# -- main --------------------------------------------------------------------------
def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    os.chdir(WORK)
    bundle = api("/bundle")
    runs_dir = bundle["runs_uri"]
    (WORK / "params.json").write_text(json.dumps(bundle["params"], indent=2))
    env = {**os.environ, "NXF_ANSI_LOG": "false", **bundle.get("env", {})}
    if SCM_TOKEN and bundle.get("scm"):  # this run's private repository (GitHub, GitLab, ...)
        from scm import nextflow_scm_file  # scm.py sits next to this file, also in the head image
        # Point Nextflow at the file explicitly: the head image sets NXF_HOME, so the default
        # location (~/.nextflow/scm) is not reliable. The file is deleted when the run ends.
        SCM_FILE.write_text(nextflow_scm_file(bundle["scm"], SCM_TOKEN))
        SCM_FILE.chmod(0o600)
        env["NXF_SCM_FILE"] = str(SCM_FILE)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Weblog)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    weblog_url = f"http://127.0.0.1:{server.server_address[1]}/"
    (WORK / "sluice.config").write_text(bundle["config"] + weblog_config(weblog_url))
    stop = threading.Event()
    forwarder = threading.Thread(target=_forward_loop, args=(stop,), daemon=True)
    forwarder.start()

    repo, rev = bundle["repo"], bundle.get("revision") or ""
    common = ["-params-file", str(WORK / "params.json"), "-c", str(WORK / "sluice.config")]
    if rev and Path(repo).exists():
        # Nextflow refuses -r for a local folder, so run a checkout of that revision instead
        try:
            repo = checkout_local(repo, rev)
        except subprocess.CalledProcessError as exc:
            api("/exit", {"exit_code": 1, "error": f"could not check out {rev}: {(exc.stderr or '').strip()[-600:]}"})
            return 1
    elif rev:
        common = ["-r", rev, *common]
    if bundle.get("profile"):
        common += ["-profile", bundle["profile"]]

    api("/status", {"phase": "pulling", "host": os.uname().nodename})
    if not Path(repo).exists():  # remote repo: pull once so preview and run don't race
        pull = subprocess.run([NEXTFLOW, "pull", repo, *(["-r", rev] if rev else [])],
                              env=env, capture_output=True, text=True)
        if pull.returncode != 0:
            log(pull.stdout + pull.stderr)
            api("/exit", {"exit_code": pull.returncode,
                          "error": f"nextflow pull failed: {(pull.stderr or pull.stdout).strip()[-800:]}"})
            return pull.returncode

    if bundle.get("want_dag"):
        threading.Thread(target=_preview, args=(repo, common, env), daemon=True).start()

    cmd = [NEXTFLOW, "-log", str(WORK / "nextflow.log"), "run", repo, *common,
           "-name", bundle["run_name"],
           "-with-report", "report.html", "-with-timeline", "timeline.html",
           "-with-trace", "trace.txt", "-with-dag", "dag.mmd"]
    if bundle.get("resume_session"):
        cmd += ["-resume", bundle["resume_session"]]
    log("launching: " + " ".join(cmd))
    console = open(WORK / "console.log", "w")
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            bufsize=1)
    api("/status", {"phase": "running", "pid": proc.pid})

    def pump():
        for line in proc.stdout:
            console.write(line)
            console.flush()
            sys.stdout.write(line)

    threading.Thread(target=pump, daemon=True).start()

    def sync_logs():
        for f in ("nextflow.log", "console.log"):
            try:
                put_file(WORK / f, runs_dir)
            except Exception as exc:
                log(f"log upload failed: {exc}")

    cancel_sent = 0.0
    last_sync = 0.0
    while proc.poll() is None:
        time.sleep(2)
        now = time.time()
        if now - last_sync > 15:
            last_sync = now
            sync_logs()
            queue_cached_tasks(WORK / "trace.txt")
            try:
                ctl = api("/control") or {}
            except Exception:
                ctl = {}
            if ctl.get("cancel") and not cancel_sent:
                log("cancel requested: sending SIGINT to nextflow")
                proc.send_signal(signal.SIGINT)
                cancel_sent = now
        if cancel_sent and now - cancel_sent > 180 and proc.poll() is None:
            log("nextflow did not stop; terminating")
            proc.terminate()

    code = proc.wait()
    time.sleep(1)
    queue_cached_tasks(WORK / "trace.txt")  # before the forwarder stops, so they're sent
    stop.set()
    forwarder.join(timeout=60)
    console.close()
    sync_logs()
    for f in ("report.html", "timeline.html", "trace.txt", "dag.mmd"):
        try:
            put_file(WORK / f, runs_dir)
        except Exception as exc:
            log(f"upload {f} failed: {exc}")
    dag = WORK / "dag.mmd"
    if dag.is_file():
        try:
            api("/dag", {"mermaid": dag.read_text(), "final": True})
        except Exception:
            pass
    api("/exit", {"exit_code": code, "cancelled": bool(cancel_sent)})
    log(f"nextflow exited with {code}")
    return code


def _preview(repo: str, common: list[str], env: dict) -> None:
    pdir = WORK / "preview"
    pdir.mkdir(exist_ok=True)
    try:
        subprocess.run([NEXTFLOW, "-log", str(pdir / "preview.log"), "run", repo, *common, "-preview",
                        "-with-dag", str(pdir / "dag.mmd")],
                       cwd=pdir, env={k: v for k, v in env.items() if k != "NXF_CLOUDCACHE_PATH"}, capture_output=True, timeout=600,
                       check=False)
        dag = pdir / "dag.mmd"
        if dag.is_file():
            api("/dag", {"mermaid": dag.read_text(), "final": False})
    except Exception as exc:
        log(f"preview DAG failed: {exc}")


SCM_FILE = WORK / "scm"


def _run() -> int:
    try:
        return main()
    except Exception as exc:
        # e.g. Nextflow can't be started: say why at once, instead of the app only noticing later
        # that the head job vanished
        log(f"head job failed: {type(exc).__name__}: {exc}")
        try:
            api("/exit", {"exit_code": 1, "error": f"The head job failed before Nextflow could finish: "
                                                    f"{type(exc).__name__}: {exc}"})
        except Exception:
            pass
        return 1
    finally:  # never leave the Git credentials behind, however the run ends
        try:
            SCM_FILE.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(_run())
