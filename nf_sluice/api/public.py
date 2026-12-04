"""User-facing REST API (served by the UI service, behind IAP in cloud mode)."""
from __future__ import annotations

import asyncio
import json
import re
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from .. import cost as costmod
from .. import notify
from ..auth import ROLES, User, current_user, require
from ..cron import Cron, CronError
from ..engine import ACTIVE
from ..executors import TERMINAL
from ..models import (ValidateIn, CronPreviewIn, PipelineIn, ResumeIn, RoleIn, RunIn, SamplesheetPreviewIn,
                      SamplesheetWriteIn, ScheduleIn, TriggerIn)
from ..pipelines import GitError, check_repo, fetch_metadata, list_revisions, repo_url, slug
from ..validation import validate_launch
from ..samplesheet import pair_fastqs, to_csv
from ..storage import StorageError
from ..store import new_id

router = APIRouter(prefix="/api")
viewer = current_user
operator = require("operator")
admin = require("admin")


def C(request: Request):
    return request.app.state.ctx


def public_run(run: dict) -> dict:
    return {k: v for k, v in run.items() if k not in ("token", "resume_session")}


def _pipeline(ctx, pid: str) -> dict:
    p = ctx.store.get("pipelines", pid)
    if not p:
        raise HTTPException(404, "Pipeline not found")
    return p


def _run(ctx, rid: str) -> dict:
    r = ctx.store.get("runs", rid)
    if not r:
        raise HTTPException(404, "Run not found")
    return r


# -- session ---------------------------------------------------------------------
@router.get("/me")
def me(request: Request, user: User = Depends(viewer)):
    s = C(request).settings
    return {
        "email": user.email, "role": user.role,
        "config": {
            "mode": s.mode, "executor": s.executor, "project": s.gcp_project, "region": s.gcp_region,
            "auth": s.auth, "costs": s.costs, "hpc": s.is_hpc,
            "queue": s.hpc_queue if s.is_hpc else "",
            "work_dir": s.work_dir, "spot": s.spot, "storage_roots": s.storage_roots,
            "staging_uri": s.staging_uri, "billing": bool(s.billing_table),
            "max_concurrent_runs": s.max_concurrent_runs,
            "email_notify": bool(s.smtp_host and notify.get_settings(C(request).store).get("email_enabled")),
            "prices": {"vcpu_hour": s.price_vcpu_hour, "gb_hour": s.price_gb_hour,
                       "spot_factor": s.spot_factor},
        },
    }


@router.get("/overview")
def overview(request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    runs = ctx.store.query("runs", order_by="created_at", desc=True, limit=300)
    week = time.time() - 7 * 86400
    recent = [r for r in runs if r["created_at"] >= week]
    done = [r for r in recent if r["status"] in ("succeeded", "failed")]
    spend = sum(((r.get("cost") or {}).get("estimate") or 0) for r in recent)
    upcoming = []
    for sch in ctx.store.query("schedules", {"enabled": True}):
        if sch.get("next_fire"):
            upcoming.append({"id": sch["id"], "name": sch["name"], "next_fire": sch["next_fire"],
                             "pipeline_id": sch["pipeline_id"]})
    upcoming.sort(key=lambda x: x["next_fire"])
    return {
        "active": [public_run(r) for r in runs if r["status"] in (*ACTIVE, "queued")],
        "recent": [public_run(r) for r in runs[:12]],
        "week": {"runs": len(recent), "succeeded": sum(r["status"] == "succeeded" for r in recent),
                 "failed": sum(r["status"] == "failed" for r in recent),
                 "success_rate": (sum(r["status"] == "succeeded" for r in done) / len(done)) if done else None,
                 "spend_estimate": round(spend, 2)},
        "upcoming": upcoming[:5],
        "triggers": len(ctx.store.query("triggers", {"enabled": True})),
    }


# -- pipelines -------------------------------------------------------------------
@router.get("/pipelines")
def pipelines(request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    items = ctx.store.query("pipelines", order_by="name")
    runs = ctx.store.query("runs", order_by="created_at", desc=True, limit=500)
    for p in items:
        mine = [r for r in runs if r.get("pipeline_id") == p["id"]]
        p["last_run"] = public_run(mine[0]) if mine else None
        p["run_count"] = len(mine)
        cred = ctx.credentials.for_repo(repo_url(p.get("repo", "")))
        p["credential"] = cred.name if cred else None  # which token it uses: a label, never the token
    return items


@router.post("/pipelines")
async def add_pipeline(body: PipelineIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    repo = body.repo.strip().removesuffix(".git").rstrip("/")
    if not repo:
        raise HTTPException(400, "Repository is required")
    try:
        check_repo(repo)
        revs = await list_revisions(repo)
    except GitError as exc:
        raise HTTPException(400, f"Could not reach repository: {exc}") from exc
    default_rev = body.default_revision or (revs["tags"][0]["name"] if revs["tags"] else
                                            (revs["branches"][0]["name"] if revs["branches"] else ""))
    name = body.name or repo.rstrip("/").split("/")[-1]
    pid = slug(name) + "-" + new_id(4)
    doc = {"name": name, "repo": repo, "description": body.description, "default_revision": default_rev,
           "default_profile": body.default_profile, "default_params": body.default_params,
           "extra_config": body.extra_config, "created_by": user.email, "created_at": time.time()}
    ctx.store.set("pipelines", pid, doc)
    ctx.store.audit(user.email, "pipeline.add", pid, {"repo": repo})
    try:
        meta = await fetch_metadata(ctx.store, ctx.settings.repos_dir, {**doc, "id": pid}, default_rev)
        if not body.description and meta.get("manifest", {}).get("description"):
            ctx.store.patch("pipelines", pid, {"description": meta["manifest"]["description"]})
    except GitError:
        pass
    return ctx.store.get("pipelines", pid)


@router.put("/pipelines/{pid}")
def update_pipeline(pid: str, body: PipelineIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    _pipeline(ctx, pid)
    fields = body.model_dump()
    fields["repo"] = fields["repo"].strip()
    try:
        check_repo(fields["repo"])
    except GitError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not fields["name"]:
        fields.pop("name")
    ctx.store.patch("pipelines", pid, fields)
    ctx.store.audit(user.email, "pipeline.update", pid)
    return ctx.store.get("pipelines", pid)


@router.delete("/pipelines/{pid}")
def delete_pipeline(pid: str, request: Request, user: User = Depends(admin)):
    ctx = C(request)
    _pipeline(ctx, pid)
    ctx.store.delete("pipelines", pid)
    ctx.store.audit(user.email, "pipeline.delete", pid)
    return {"ok": True}


@router.get("/pipelines/{pid}/revisions")
async def revisions(pid: str, request: Request, user: User = Depends(viewer)):
    p = _pipeline(C(request), pid)
    try:
        return await list_revisions(p["repo"])
    except GitError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/pipelines/{pid}/meta")
async def pipeline_meta(pid: str, request: Request, revision: str = "", refresh: bool = False,
                        user: User = Depends(viewer)):
    ctx = C(request)
    p = _pipeline(ctx, pid)
    try:
        return await fetch_metadata(ctx.store, ctx.settings.repos_dir, p, revision, refresh=refresh)
    except GitError as exc:
        raise HTTPException(502, f"Could not read pipeline: {exc}") from exc


# -- runs ------------------------------------------------------------------------
@router.get("/runs")
def runs(request: Request, status: str = "", pipeline_id: str = "", origin: str = "", q: str = "",
         limit: int = 100, user: User = Depends(viewer)):
    rows = C(request).store.query("runs", order_by="created_at", desc=True, limit=max(limit, 500))
    if status:
        wanted = set(status.split(","))
        rows = [r for r in rows if r["status"] in wanted]
    if pipeline_id:
        rows = [r for r in rows if r.get("pipeline_id") == pipeline_id]
    if origin:
        rows = [r for r in rows if (r.get("origin") or "").startswith(origin)]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in json.dumps([r.get("run_name"), r.get("pipeline_name"), r.get("created_by"),
                                                     r.get("labels"), r.get("params")]).lower()]
    return [public_run(r) for r in rows[:limit]]


@router.post("/runs")
async def launch(body: RunIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    p = _pipeline(ctx, body.pipeline_id)
    if not body.skip_validation:
        report = await precheck(ctx, p, body.revision, body.params, body.profile)
        if not report["ok"]:
            raise HTTPException(422, {"message": "The pre-run check found problems",
                                      "errors": [f"--{e['param']}: {e['message']}" if e["param"] else e["message"]
                                                 for e in report["errors"]], "report": report})
    else:
        ctx.store.audit(user.email, "run.skip_check", p["id"])
    try:
        run = ctx.engine.create_run(p, revision=body.revision, params=body.params, profile=body.profile,
                                    extra_config=body.extra_config, user=user.email, labels=body.labels,
                                    notify_emails=[user.email] if body.notify_me else [], preset=body.preset)
    except ValueError as exc:  # e.g. the monthly budget is used up
        raise HTTPException(409, str(exc)) from exc
    await asyncio.to_thread(ctx.engine.dispatch)
    return public_run(ctx.store.get("runs", run["id"]))


async def precheck(ctx, pipeline: dict, revision: str, params: dict, profile: str,
                   skip: set[str] | None = None) -> dict:
    try:
        meta = await fetch_metadata(ctx.store, ctx.settings.repos_dir, pipeline, revision)
    except GitError as exc:
        return {"ok": True, "errors": [], "checked": {},
                "warnings": [{"param": "", "message": f"Couldn't read the pipeline schema: {exc}"}]}
    return await asyncio.to_thread(validate_launch, meta=meta, params=params, profile=profile,
                                   storage=ctx.storage, settings=ctx.settings, skip=skip)


@router.post("/runs/validate")
async def validate(body: ValidateIn, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    return await precheck(ctx, _pipeline(ctx, body.pipeline_id), body.revision, body.params, body.profile,
                          set(body.skip))


@router.post("/runs/track")
def track_cli_run(body: dict, request: Request, user: User = Depends(operator)):
    """Register a run you start yourself on the command line (local/VM mode).
    Returns a config snippet that sends the run's events here: save it and pass it with -c."""
    ctx = C(request)
    if ctx.settings.is_cloud:
        raise HTTPException(400, "In cloud mode launch runs from nf-sluice so they get a head job")
    p = _pipeline(ctx, body.get("pipeline_id", ""))
    run = ctx.engine.create_run(p, user=user.email, origin="cli", revision=body.get("revision", ""))
    ctx.engine.patch_run(run["id"], {"status": "starting", "phase": "waiting for nextflow",
                                     "executor": "external", "submitted_at": time.time()})
    url = f"{ctx.settings.ingest_url}/internal/weblog/{run['id']}/{run['token']}"
    return {"run": public_run(ctx.store.get("runs", run["id"])), "weblog_url": url,
            # same snippet as headjob.weblog_config (not imported: importing headjob reads the head job's env)
            "config": f"plugins {{ id 'nf-weblog' }}\nweblog {{ enabled = true; url = '{url}' }}\n",
            "command": f"nextflow run {p['repo']} -c sluice-weblog.config ..."}


@router.get("/runs/{rid}")
def run_detail(rid: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    run = _run(ctx, rid)
    tasks = ctx.store.tasks(rid)
    out = public_run(run)
    out["tasks"] = tasks
    out["dag"] = ctx.engine.dag_for(run)
    out["cost_live"] = costmod.run_cost(tasks, ctx.settings)
    out["console_url"] = ctx.executor.console_url(run) if run.get("submitted_at") else None
    out["lineage_runs"] = [public_run(r) for r in sorted(ctx.store.query("runs", {"lineage": run["lineage"]}),
                                                         key=lambda r: r["created_at"])]
    out["batch_console"] = {"project": ctx.settings.gcp_project, "region": ctx.settings.gcp_region}
    return out


@router.get("/runs/{rid}/stream")
async def run_stream(rid: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    _run(ctx, rid)
    interval = 2.5 if ctx.settings.is_cloud else 1.0

    async def gen():
        last_run, last_task = 0.0, time.time() - 1
        done_at = None
        yield "retry: 3000\n\n"
        while True:
            if await request.is_disconnected():
                break
            run = await asyncio.to_thread(ctx.store.get, "runs", rid)
            if run and run.get("updated", 0) != last_run:
                last_run = run.get("updated", 0)
                payload = public_run(run)
                payload.pop("dag", None)
                payload["has_dag"] = bool(run.get("dag"))
                yield f"event: run\ndata: {json.dumps(payload, default=str)}\n\n"
            since = last_task - 2  # overlap guards against clock skew between writers
            tasks = await asyncio.to_thread(ctx.store.tasks, rid, since)
            if tasks:
                last_task = max(t.get("updated", 0) for t in tasks)
                yield f"event: tasks\ndata: {json.dumps(tasks, default=str)}\n\n"
            if run and run["status"] in TERMINAL:
                done_at = done_at or time.time()
                if time.time() - done_at > 8:
                    yield "event: end\ndata: {}\n\n"
                    break
            else:
                yield ": ping\n\n"
            await asyncio.sleep(interval)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/runs/{rid}/log")
def run_log(rid: str, request: Request, file: str = "console.log", offset: int = 0,
            user: User = Depends(viewer)):
    ctx = C(request)
    run = _run(ctx, rid)
    if file not in ("console.log", "nextflow.log", "head.log"):
        raise HTTPException(400, "Unknown log")
    data = ctx.engine.read_artifact(run, file, offset=offset)
    if data is None:
        return {"text": "", "offset": offset, "missing": True}
    return {"text": data.decode(errors="replace"), "offset": offset + len(data), "missing": False}


@router.get("/runs/{rid}/files/{name}")
def run_file(rid: str, name: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    if name not in ("report.html", "timeline.html", "trace.txt", "dag.mmd"):
        raise HTTPException(404)
    data = ctx.engine.read_artifact(_run(ctx, rid), name, max_bytes=50_000_000)
    if data is None:
        raise HTTPException(404, f"{name} is not available yet; it is uploaded when the run finishes")
    media = "text/html" if name.endswith(".html") else "text/plain"
    # Reports are written by the pipeline run, so treat them as untrusted: a sandboxed
    # page gets a unique origin and cannot use the app's session or call its API.
    headers = {"X-Content-Type-Options": "nosniff"}
    if media == "text/html":
        headers["Content-Security-Policy"] = "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-downloads"
    return Response(content=data, media_type=media, headers=headers)


@router.post("/runs/{rid}/cancel")
def cancel(rid: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    run = _run(ctx, rid)
    if run["status"] in TERMINAL:
        raise HTTPException(409, "Run has already finished")
    ctx.engine.cancel(run, user.email)
    return public_run(ctx.store.get("runs", rid))


@router.post("/runs/{rid}/resume")
async def resume(rid: str, body: ResumeIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    parent = _run(ctx, rid)
    p = _pipeline(ctx, parent["pipeline_id"])
    try:
        run = ctx.engine.create_run(p, revision=parent.get("revision", ""),
                                    params=body.params if body.params is not None else parent.get("params", {}),
                                    profile=body.profile if body.profile is not None else parent.get("profile", ""),
                                    extra_config=parent.get("extra_config", ""), user=user.email,
                                    origin="resume", resume_of=rid, labels=parent.get("labels", []),
                                    spot=body.spot if body.spot is not None else parent.get("spot"))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await asyncio.to_thread(ctx.engine.dispatch)
    return public_run(ctx.store.get("runs", run["id"]))


@router.post("/runs/{rid}/relaunch")
async def relaunch(rid: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    parent = _run(ctx, rid)
    p = _pipeline(ctx, parent["pipeline_id"])
    try:
        run = ctx.engine.create_run(p, revision=parent.get("revision", ""), params=parent.get("params", {}),
                                    profile=parent.get("profile", ""), extra_config=parent.get("extra_config", ""),
                                    user=user.email, origin="relaunch", labels=parent.get("labels", []))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await asyncio.to_thread(ctx.engine.dispatch)
    return public_run(ctx.store.get("runs", run["id"]))


@router.get("/runs/{rid}/billing")
async def billing(rid: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    _run(ctx, rid)
    result = await asyncio.to_thread(costmod.billed_cost, ctx.settings, rid)
    return result or {"configured": False}


# -- storage ---------------------------------------------------------------------
@router.get("/storage/list")
async def storage_list(request: Request, uri: str = "", user: User = Depends(viewer)):
    ctx = C(request)
    if not uri:
        return {"uri": "", "parent": None,
                "entries": [{"name": r, "uri": r, "type": "dir"} for r in ctx.storage.roots]}
    try:
        return await asyncio.to_thread(ctx.storage.list, uri)
    except StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Could not list {uri}: {exc}") from exc


@router.get("/storage/peek")
async def storage_peek(request: Request, uri: str, user: User = Depends(viewer)):
    try:
        text = await asyncio.to_thread(C(request).storage.read_text, uri, 100_000)
    except StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"uri": uri, "text": text}


@router.post("/storage/samplesheet/preview")
async def samplesheet_preview(body: SamplesheetPreviewIn, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    try:
        entries = await asyncio.to_thread(ctx.storage.walk, body.uri, body.pattern)
    except StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    result = pair_fastqs([e.uri for e in entries])
    result["files"] = len(entries)
    result["total_bytes"] = sum(e.size or 0 for e in entries)
    return result


@router.post("/storage/samplesheet")
async def samplesheet_write(body: SamplesheetWriteIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    if not ctx.settings.staging_uri:
        raise HTTPException(400, "Set SLUICE_STAGING_URI to save samplesheets")
    name = re.sub(r"[^A-Za-z0-9_.-]", "_", body.name or "samplesheet")[:60]
    dest = f"{ctx.settings.staging_uri}/samplesheets/{time.strftime('%Y%m%d-%H%M%S')}-{name}.csv"
    text = to_csv(body.rows, body.extra, body.columns)
    await asyncio.to_thread(ctx.storage.write_text, dest, text)
    ctx.store.audit(user.email, "samplesheet.write", dest, {"rows": len(body.rows)})
    return {"uri": dest, "rows": len(body.rows)}


# -- schedules -------------------------------------------------------------------
@router.get("/schedules")
def schedules(request: Request, user: User = Depends(viewer)):
    return C(request).store.query("schedules", order_by="name")


@router.post("/schedules/preview")
def cron_preview(body: CronPreviewIn, user: User = Depends(viewer)):
    try:
        return {"next": Cron(body.cron, body.timezone).upcoming(time.time(), 5)}
    except CronError as exc:
        raise HTTPException(400, str(exc)) from exc


def _save_schedule(ctx, sid: str, body: ScheduleIn, user: User, create: bool):
    _pipeline(ctx, body.pipeline_id)
    try:
        nxt = Cron(body.cron, body.timezone).next_after(time.time())
    except CronError as exc:
        raise HTTPException(400, str(exc)) from exc
    doc = {**body.model_dump(), "next_fire": nxt}
    if create:
        doc.update({"created_by": user.email, "created_at": time.time()})
    ctx.store.patch("schedules", sid, doc)
    ctx.store.audit(user.email, "schedule.create" if create else "schedule.update", sid, {"cron": body.cron})
    return ctx.store.get("schedules", sid)


@router.post("/schedules")
def create_schedule(body: ScheduleIn, request: Request, user: User = Depends(operator)):
    return _save_schedule(C(request), new_id(8), body, user, True)


@router.put("/schedules/{sid}")
def update_schedule(sid: str, body: ScheduleIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    if not ctx.store.get("schedules", sid):
        raise HTTPException(404)
    return _save_schedule(ctx, sid, body, user, False)


@router.delete("/schedules/{sid}")
def delete_schedule(sid: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    ctx.store.delete("schedules", sid)
    ctx.store.audit(user.email, "schedule.delete", sid)
    return {"ok": True}


@router.post("/schedules/{sid}/run-now")
async def schedule_run_now(sid: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    sch = ctx.store.get("schedules", sid)
    if not sch:
        raise HTTPException(404)
    run = ctx.engine.create_run(_pipeline(ctx, sch["pipeline_id"]), revision=sch.get("revision", ""),
                                params=sch.get("params", {}), profile=sch.get("profile", ""),
                                user=user.email, origin=f"schedule:{sch['name']}")
    ctx.store.patch("schedules", sid, {"last_run_id": run["id"]})
    await asyncio.to_thread(ctx.engine.dispatch)
    return public_run(ctx.store.get("runs", run["id"]))


# -- triggers --------------------------------------------------------------------
@router.get("/triggers")
def triggers(request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    items = ctx.store.query("triggers", order_by="name")
    for t in items:
        files = ctx.store.query("trigger_files", {"trigger_id": t["id"]})
        t["pending"] = sum(1 for f in files if not f.get("consumed_by") and f["kind"] == "data")
    return items


async def _save_trigger(ctx, tid: str, body: TriggerIn, user: User, create: bool):
    _pipeline(ctx, body.pipeline_id)
    if body.mode not in ("batch", "per_folder"):
        raise HTTPException(400, "mode must be batch or per_folder")
    try:
        ctx.storage.check(body.watch_uri)
    except StorageError as exc:
        raise HTTPException(400, str(exc)) from exc
    doc = body.model_dump()
    ignore = doc.pop("ignore_existing")
    if create:
        doc.update({"created_by": user.email, "created_at": time.time()})
    ctx.store.patch("triggers", tid, doc)
    trig = ctx.store.get("triggers", tid)
    if create and ignore:
        try:
            await asyncio.to_thread(ctx.automation.scan, trig, mark_consumed="preexisting")
        except Exception as exc:
            ctx.store.patch("triggers", tid, {"last_error": f"initial scan failed: {exc}"})
    ctx.store.audit(user.email, "trigger.create" if create else "trigger.update", tid, {"watch": body.watch_uri})
    return ctx.store.get("triggers", tid)


@router.post("/triggers")
async def create_trigger(body: TriggerIn, request: Request, user: User = Depends(operator)):
    return await _save_trigger(C(request), new_id(8), body, user, True)


@router.put("/triggers/{tid}")
async def update_trigger(tid: str, body: TriggerIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    if not ctx.store.get("triggers", tid):
        raise HTTPException(404)
    return await _save_trigger(ctx, tid, body, user, False)


@router.delete("/triggers/{tid}")
def delete_trigger(tid: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    ctx.store.delete("triggers", tid)
    ctx.store.audit(user.email, "trigger.delete", tid)
    return {"ok": True}


@router.get("/triggers/{tid}/files")
def trigger_files(tid: str, request: Request, user: User = Depends(viewer)):
    files = C(request).store.query("trigger_files", {"trigger_id": tid}, order_by="first_seen", desc=True)
    return files[:500]


@router.post("/triggers/{tid}/scan")
async def trigger_scan(tid: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    trig = ctx.store.get("triggers", tid)
    if not trig:
        raise HTTPException(404)
    new = await asyncio.to_thread(ctx.automation.scan, trig)
    return {"new_files": new}


# -- admin -----------------------------------------------------------------------
@router.get("/users")
def users(request: Request, user: User = Depends(admin)):
    return C(request).store.query("users", order_by="email")


@router.put("/users/{email}")
def set_role(email: str, body: RoleIn, request: Request, user: User = Depends(admin)):
    if body.role not in ROLES:
        raise HTTPException(400, f"role must be one of {', '.join(ROLES)}")
    ctx = C(request)
    ctx.store.patch("users", email.lower(), {"email": email.lower(), "role": body.role,
                                             "created_at": time.time()} if not ctx.store.get("users", email.lower())
                    else {"role": body.role})
    ctx.store.audit(user.email, "user.role", email, {"role": body.role})
    return ctx.store.get("users", email.lower())


@router.get("/audit")
def audit(request: Request, limit: int = 200, user: User = Depends(admin)):
    return C(request).store.query("audit", order_by="ts", desc=True, limit=limit)
