"""Run lifecycle: create → queue → submit head job → ingest events → finish."""
from __future__ import annotations

import datetime as dt
import json
import re
import secrets
import time
from pathlib import Path

from . import cost as costmod
from . import notify
from .dag import parse_mermaid
from .taskfiles import failure_summary
from .executors import TERMINAL, ExecutorError
from .pipelines import cache_key, slug
from .store import Store, new_id

ACTIVE = ("starting", "running")
TASK_FIELDS = {
    "task_id": "task_id", "process": "process", "name": "name", "tag": "tag", "status": "status",
    "hash": "hash", "native_id": "native_id", "attempt": "attempt", "submit": "submit",
    "start": "start", "complete": "complete", "realtime": "realtime", "duration": "duration",
    "cpus": "cpus", "memory": "memory", "%cpu": "pct_cpu", "%mem": "pct_mem", "peak_rss": "peak_rss",
    "exit": "exit", "workdir": "workdir", "machine_type": "machine_type", "cloud_zone": "cloud_zone",
    "price_model": "price_model", "container": "container", "error_action": "error_action",
}


def _label(value: str) -> str:
    """GCP label values: lowercase letters, digits, - and _, max 63 chars."""
    return re.sub(r"[^a-z0-9_-]", "-", (value or "").lower())[:63] or "none"


# Google Batch exit codes for a task whose spot VM was reclaimed
SPOT_RECLAIM_EXIT_CODES = {50001}


def failure_message(failure: dict | None, msg: str) -> str:
    """Run error text that names the failing task. Real Nextflow's final message is often just the
    task's last stderr line, which on its own doesn't say what failed."""
    msg = (msg or "").strip()
    proc = ((failure or {}).get("process") or "").split(":")[-1]
    if not proc or proc in msg:
        return msg[-4000:]
    who = f"{proc} ({failure['tag']})" if failure.get("tag") else proc
    code = f" with exit code {failure['exit']}" if failure.get("exit") not in (None, "") else ""
    return (f"{who} failed{code}" + (f": {msg}" if msg else ""))[-4000:]


def _groovy(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def render_templates(value, ctx: dict):
    """Expand {date}, {datetime}, {run_id}, {run_name}, {pipeline} in string params."""
    if isinstance(value, str):
        for k, v in ctx.items():
            value = value.replace("{" + k + "}", str(v))
        return value
    if isinstance(value, dict):
        return {k: render_templates(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render_templates(v, ctx) for v in value]
    return value


class Engine:
    def __init__(self, settings, store: Store, executor, credentials=None):
        from .credentials import Credentials
        self.s = settings
        self.store = store
        self.executor = executor
        self.credentials = credentials or Credentials(settings.git_credentials, settings.gcp_project)

    # -- creation --------------------------------------------------------------
    def create_run(self, pipeline: dict, *, revision: str = "", params: dict | None = None,
                   profile: str = "", extra_config: str = "", user: str = "", origin: str = "manual",
                   resume_of: str | None = None, labels: list[str] | None = None,
                   notify_emails: list[str] | None = None, preset: str | None = None,
                   spot: bool | None = None, check_budget: bool = True) -> dict:
        from . import budget
        warning = budget.check_launch(self.store, self.s) if check_budget else None  # may raise BudgetExceeded
        run_id = new_id(10)
        now = time.time()
        stamp = dt.datetime.now(dt.timezone.utc)
        run_name = f"{slug(pipeline['name'])[:24]}-{stamp:%Y%m%d-%H%M}-{run_id[:4]}"
        lineage, session = run_id, None
        if resume_of:
            parent = self.store.get("runs", resume_of)
            if not parent:
                raise ValueError("Run to resume not found")
            if parent["status"] not in TERMINAL:
                raise ValueError("Only finished runs can be resumed")
            if not parent.get("session_id"):
                raise ValueError("That run never started a Nextflow session, so there is nothing to resume")
            active = [r for r in self.store.query("runs", {"lineage": parent["lineage"]})
                      if r["status"] in (*ACTIVE, "queued")]
            if active:
                raise ValueError("A run from this lineage is already active")
            lineage, session = parent["lineage"], parent["session_id"]
        ctx = {"date": f"{stamp:%Y-%m-%d}", "datetime": f"{stamp:%Y%m%d-%H%M%S}", "run_id": run_id,
               "run_name": run_name, "pipeline": slug(pipeline["name"])}
        run = {
            "pipeline_id": pipeline["id"], "pipeline_name": pipeline["name"], "repo": pipeline["repo"],
            "revision": revision or pipeline.get("default_revision", ""),
            "run_name": run_name, "status": "queued", "phase": "queued",
            "params": render_templates(params or {}, ctx),
            "profile": profile, "extra_config": extra_config,
            "resume_of": resume_of, "resume_session": session, "lineage": lineage,
            "created_by": user, "origin": origin, "created_at": now, "updated": now,
            "token": secrets.token_urlsafe(24), "counts": {}, "labels": labels or [],
            "executor": self.executor.name,
            "runs_uri": f"{self.s.runs_uri}/{run_id}",
            "notify_emails": notify_emails or [], "preset": preset,
            # spot VMs for tasks: the deployment's setting unless this run says otherwise
            "spot": (self.s.spot if spot is None else bool(spot)) if self.s.executor == "google-batch" else None,
        }
        if warning:
            run["budget"] = {"state": "month", "message": warning, "at": now}
        self.store.set("runs", run_id, run)
        self.store.audit(user, "run.create", run_id, {"pipeline": pipeline["name"], "origin": origin,
                                                       "resume_of": resume_of})
        run["id"] = run_id
        return run

    def patch_run(self, run_id: str, fields: dict) -> None:
        fields["updated"] = time.time()
        self.store.patch("runs", run_id, fields)

    # -- Nextflow config handed to the head job -----------------------------------
    def build_config(self, run: dict, pipeline: dict | None) -> str:
        s = self.s
        lines = [f"// generated by nf-sluice for run {run['id']}"]
        if s.executor == "google-batch":
            lines += [
                "process.executor = 'google-batch'",
                f"google.project = {_groovy(s.gcp_project)}",
                f"google.location = {_groovy(s.gcp_region)}",
            ]
            spot = s.spot if run.get("spot") is None else run["spot"]
            lines.append(f"google.batch.spot = {'true' if spot else 'false'}")
            if spot and s.spot_attempts > 0:
                # retry tasks whose spot VM was reclaimed (Nextflow's default is no retries since 24.10)
                lines.append(f"google.batch.maxSpotAttempts = {int(s.spot_attempts)}")
            if s.batch_network:
                lines.append(f"google.batch.network = {_groovy(s.batch_network)}")
            if s.batch_subnet:
                lines.append(f"google.batch.subnetwork = {_groovy(s.batch_subnet)}")
            if s.batch_service_account:
                lines.append(f"google.batch.serviceAccountEmail = {_groovy(s.batch_service_account)}")
            if s.batch_private_ip:
                lines.append("google.batch.usePrivateAddress = true")
        elif s.executor:
            lines.append(f"process.executor = {_groovy(s.executor)}")
            if s.hpc_queue:
                lines.append(f"process.queue = {_groovy(s.hpc_queue)}")
            if s.hpc_cluster_options:
                lines.append(f"process.clusterOptions = {_groovy(s.hpc_cluster_options)}")
            if s.hpc_queue_size:
                lines.append(f"executor.queueSize = {int(s.hpc_queue_size)}")
        if s.work_dir:
            lines.append(f"workDir = {_groovy(s.work_dir.rstrip('/'))}")
        labels = {"sluice-run": run["id"], "sluice-pipeline": _label(run["pipeline_name"]),
                  "sluice-user": _label((run.get("created_by") or "").split("@")[0])}
        lines.append("process.resourceLabels = [" +
                     ", ".join(f"{_groovy(k)}: {_groovy(v)}" for k, v in labels.items()) + "]")
        for scope in ("report", "timeline", "trace", "dag"):
            lines.append(f"{scope}.overwrite = true")
        for extra in (s.extra_nextflow_config, (pipeline or {}).get("extra_config", ""), run.get("extra_config", "")):
            if extra and extra.strip():
                lines += ["", extra.strip()]
        return "\n".join(lines) + "\n"

    def bundle(self, run: dict) -> dict:
        pipeline = self.store.get("pipelines", run["pipeline_id"]) if run.get("pipeline_id") else None
        env: dict[str, str] = {}
        if self.s.is_cloud:
            env["NXF_CLOUDCACHE_PATH"] = self.s.cache_uri or f"{self.s.work_dir.rstrip('/')}/.sluice-cache"
            env["NXF_IGNORE_RESUME_HISTORY"] = "true"
        dag_cached = self.store.get("dag_cache", cache_key(run["pipeline_id"], run.get("revision", "")))
        return {
            "repo": run["repo"], "revision": run.get("revision", ""), "run_name": run["run_name"],
            "params": run.get("params", {}), "profile": run.get("profile", ""),
            "config": self.build_config(run, pipeline), "resume_session": run.get("resume_session"),
            "want_dag": not dag_cached, "runs_uri": run["runs_uri"], "env": env,
            # which Git server this run's token is for (None for public repositories). The token
            # itself never travels in the bundle: Batch injects it from Secret Manager, or the
            # local executor hands it to this one head process.
            "scm": self._scm_for(run),
        }

    def _scm_for(self, run: dict) -> dict | None:
        from .pipelines import repo_url
        cred = self.credentials.for_repo(repo_url(run.get("repo", "")))
        return cred.provider() if cred else None

    # -- dispatch / reconcile (called from tick) ------------------------------------
    def dispatch(self) -> list[str]:
        started = []
        active = sum(len(self.store.query("runs", {"status": st})) for st in ACTIVE)
        queued = self.store.query("runs", {"status": "queued"}, order_by="created_at")
        for run in queued:
            if active >= self.s.max_concurrent_runs:
                break
            if run.get("cancel_requested"):
                self.patch_run(run["id"], {"status": "cancelled", "phase": "cancelled", "completed_at": time.time()})
                continue
            try:
                handle = self.executor.submit(run)
            except (ExecutorError, OSError) as exc:
                self.patch_run(run["id"], {"status": "failed", "phase": "submit-failed",
                                           "error_message": str(exc), "completed_at": time.time()})
                continue
            self.patch_run(run["id"], {"status": "starting", "phase": "submitted", "submitted_at": time.time(),
                                       **handle})
            active += 1
            started.append(run["id"])
        return started

    def reconcile(self) -> None:
        """Catch head jobs that died without reporting back."""
        now = time.time()
        for st in ACTIVE:
            for run in self.store.query("runs", {"status": st}):
                if run.get("executor") == "external":
                    continue  # started by hand on the CLI; only its weblog tells us anything
                if now - (run.get("updated") or 0) < 90:
                    continue
                try:
                    info = self.executor.poll(run)
                except Exception:
                    continue
                if not info:
                    continue
                if info.get("state") and info["state"] != run.get("head_state"):
                    self.patch_run(run["id"], {"head_state": info["state"]})
                if not info["alive"]:
                    status = "cancelled" if run.get("cancel_requested") else "failed"
                    self.finish(run["id"], status=status, error=run.get("error_message") or
                                f"Head job ended without reporting back (state: {info.get('state')})")

    def cancel(self, run: dict, user: str) -> None:
        self.store.audit(user, "run.cancel", run["id"])
        if run["status"] == "queued":
            self.patch_run(run["id"], {"status": "cancelled", "phase": "cancelled",
                                       "completed_at": time.time(), "cancel_requested": True})
            return
        if run.get("cancel_requested") and time.time() - run.get("cancel_requested_at", 0) > 60:
            self.executor.force_stop(run)  # second click after a minute: hard stop
            self.finish(run["id"], status="cancelled", error="Force-stopped")
            return
        self.patch_run(run["id"], {"cancel_requested": True, "cancel_requested_at": time.time(),
                                   "phase": "cancelling"})

    def finish(self, run_id: str, *, status: str, error: str | None = None, exit_code: int | None = None) -> None:
        run = self.store.get("runs", run_id)
        if not run:
            return
        fields: dict = {}
        newly_done = run["status"] not in TERMINAL
        if newly_done:
            fields.update({"status": status, "phase": status, "completed_at": time.time()})
        if error and not run.get("error_message"):
            fields["error_message"] = error[-4000:]
        if exit_code is not None:
            fields["exit_code"] = exit_code
        tasks = self.store.tasks(run_id)
        fields["cost"] = costmod.run_cost(tasks, self.s)
        final_status = fields.get("status", run["status"])
        if final_status == "failed" and not run.get("failure"):
            try:
                summary = failure_summary(self.s, {**run, **fields}, tasks)
            except Exception:  # never let a storage hiccup block finishing
                summary = None
            if summary:
                fields["failure"] = summary
                fields["error_message"] = failure_message(summary, fields.get("error_message") or
                                                          run.get("error_message") or "")
        self.patch_run(run_id, fields)
        if newly_done:
            notify.dispatch_async(self.store, self.s, {**run, **fields, "id": run_id})
            if final_status == "failed":
                self._spot_fallback({**run, **fields, "id": run_id})

    def _spot_fallback(self, run: dict) -> None:
        """A run that failed because spot VMs kept being reclaimed is resumed once on standard
        VMs: finished tasks come from the cache, only the rest runs (Nextflow has no such setting)."""
        exit_code = (run.get("failure") or {}).get("exit")
        if not (self.s.spot_fallback and run.get("spot") and run.get("session_id")
                and exit_code in SPOT_RECLAIM_EXIT_CODES and run.get("origin") != "spot-fallback"):
            return
        from .budget import BudgetExceeded
        pipeline = self.store.get("pipelines", run["pipeline_id"]) if run.get("pipeline_id") else None
        if not pipeline:
            return
        try:
            again = self.create_run({**pipeline, "id": run["pipeline_id"]}, revision=run.get("revision", ""),
                                    params=run.get("params", {}), profile=run.get("profile", ""),
                                    extra_config=run.get("extra_config", ""), user="nf-sluice",
                                    origin="spot-fallback", resume_of=run["id"], labels=run.get("labels", []),
                                    notify_emails=run.get("notify_emails", []), spot=False)
        except (ValueError, BudgetExceeded) as exc:
            self.patch_run(run["id"], {"spot_fallback": {"error": str(exc)}})
            return
        self.patch_run(run["id"], {"spot_fallback": {"run_id": again["id"]}})

    # -- head job callbacks ------------------------------------------------------
    def on_events(self, run: dict, events: list[dict]) -> None:
        counts = dict(run.get("counts") or {})
        fields: dict = {}
        for ev in events:
            kind = ev.get("event")
            meta = (ev.get("metadata") or {}).get("workflow") or {}
            if kind == "started":
                fields.update({"session_id": meta.get("sessionId") or ev.get("runId"),
                               "nf_version": (meta.get("nextflow") or {}).get("version"),
                               "work_dir": meta.get("workDir"), "started_at": time.time(),
                               "phase": "running"})
                if run["status"] not in TERMINAL:
                    fields["status"] = "running"
            elif kind and kind.startswith("process_"):
                trace = ev.get("trace") or {}
                if "task_id" not in trace:
                    continue
                task = {dst: trace.get(src) for src, dst in TASK_FIELDS.items() if trace.get(src) is not None}
                prev = self.store.task_get(run["id"], trace["task_id"])
                old = (prev or {}).get("status")
                new = task.get("status") or {"process_submitted": "SUBMITTED",
                                             "process_started": "RUNNING"}.get(kind, old)
                task["status"] = new
                if old != new:
                    if old:
                        counts[old] = max(0, counts.get(old, 0) - 1)
                    counts[new] = counts.get(new, 0) + 1
                self.store.task_patch(run["id"], trace["task_id"], task)
            elif kind == "error":
                trace = ev.get("trace") or {}
                msg = trace.get("error_action") or ev.get("errorMessage") or meta.get("errorMessage")
                if msg:
                    fields["last_error_event"] = str(msg)[:2000]
            elif kind == "completed":
                ok = bool(meta.get("success"))
                status = "succeeded" if ok else ("cancelled" if run.get("cancel_requested") else "failed")
                fields.update({"stats": meta.get("stats"), "duration_ms": meta.get("duration"),
                               "phase": status})
                if meta.get("errorMessage"):
                    # this event can arrive after the run was already finished; keep the failing
                    # task's name in front either way
                    fresh = self.store.get("runs", run["id"]) or run
                    fields["error_message"] = failure_message(fresh.get("failure"), str(meta["errorMessage"]))
                fields["_final"] = status
        final = fields.pop("_final", None)
        fields["counts"] = counts
        self.patch_run(run["id"], fields)
        if final:
            self.finish(run["id"], status=final)

    def on_status(self, run: dict, body: dict) -> None:
        fields = {"phase": body.get("phase", run.get("phase"))}
        if body.get("pid") and run.get("executor") == "local":
            pass  # the head's own pid is tracked by the executor
        if body.get("host"):
            fields["head_host"] = body["host"]
        self.patch_run(run["id"], fields)

    def on_dag(self, run: dict, mermaid: str, final: bool) -> None:
        dag = parse_mermaid(mermaid)
        if not dag["nodes"]:
            return
        self.patch_run(run["id"], {"dag": dag})
        key = cache_key(run["pipeline_id"], run.get("revision", ""))
        self.store.set("dag_cache", key, {"dag": dag, "updated": time.time()})

    def on_exit(self, run: dict, body: dict) -> None:
        code = body.get("exit_code")
        run = self.store.get("runs", run["id"]) or run
        self.patch_run(run["id"], {"head_exited": True, "exit_code": code})
        if run["status"] in TERMINAL:
            return
        if body.get("cancelled") or run.get("cancel_requested"):
            status = "cancelled"
        else:
            status = "succeeded" if code == 0 else "failed"
        self.finish(run["id"], status=status, error=body.get("error"), exit_code=code)

    # -- reading run artefacts -------------------------------------------------------
    def read_artifact(self, run: dict, name: str, offset: int = 0, max_bytes: int = 400_000) -> bytes | None:
        base = run.get("runs_uri") or f"{self.s.runs_uri}/{run['id']}"
        if base.startswith("gs://"):
            try:
                from google.cloud import storage
            except ImportError:
                return None
            bucket, _, prefix = base[5:].partition("/")
            blob = storage.Client().bucket(bucket).blob(f"{prefix}/{name}")
            try:
                return blob.download_as_bytes(start=offset, end=offset + max_bytes - 1)
            except Exception:
                return None
        path = Path(base) / name
        if name == "head.log":
            path = self.s.local_runs_dir / run["id"] / name
        elif not run.get("head_exited"):
            # local mode, run still going: read the live file in the launch dir
            live = self.s.data_dir / "launch" / run["lineage"] / name
            if live.is_file():
                path = live
        if not path.is_file():
            return None
        with open(path, "rb") as fh:
            fh.seek(offset)
            return fh.read(max_bytes)

    def dag_for(self, run: dict) -> dict | None:
        if run.get("dag"):
            return run["dag"]
        cached = self.store.get("dag_cache", cache_key(run.get("pipeline_id", ""), run.get("revision", "")))
        return cached["dag"] if cached else None


def dumps(obj) -> str:
    return json.dumps(obj, default=str)
