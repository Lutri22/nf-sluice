"""Task details, resource tuning, parameter presets and notification settings."""
from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from .. import notify, tuning
from ..auth import User, current_user, require
from ..models import NotificationsIn, PresetIn, TuningApplyIn
from ..store import new_id
from ..taskfiles import TASK_FILES, read_task_file
from .public import C, _pipeline, _run

router = APIRouter(prefix="/api")
viewer, operator, admin = current_user, require("operator"), require("admin")


# -- task details ------------------------------------------------------------------
@router.get("/runs/{rid}/tasks/{tid}")
def task_detail(rid: str, tid: int, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    _run(ctx, rid)
    task = ctx.store.task_get(rid, tid)
    if not task:
        raise HTTPException(404, "Task not found")
    return {"task": task, "files": [{"name": k, "label": v} for k, v in TASK_FILES.items()]}


@router.get("/runs/{rid}/tasks/{tid}/file")
async def task_file(rid: str, tid: int, name: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    run = _run(ctx, rid)
    task = ctx.store.task_get(rid, tid)
    if not task:
        raise HTTPException(404, "Task not found")
    if name not in TASK_FILES:
        raise HTTPException(400, "Unknown task file")
    got = await asyncio.to_thread(read_task_file, ctx.settings, run, task.get("workdir") or "", name)
    if got is None:
        return {"name": name, "missing": True, "text": ""}
    return {"name": name, "missing": False, **got}


# -- resource tuning -----------------------------------------------------------------
@router.get("/runs/{rid}/tuning")
def run_tuning(rid: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    _run(ctx, rid)
    return tuning.analyze(ctx.store.tasks(rid), ctx.settings, runs_used=1)


@router.get("/pipelines/{pid}/tuning")
def pipeline_tuning(pid: str, request: Request, last: int = 10, user: User = Depends(viewer)):
    ctx = C(request)
    p = _pipeline(ctx, pid)
    runs = [r for r in ctx.store.query("runs", {"pipeline_id": pid}, order_by="created_at", desc=True, limit=200)
            if r["status"] == "succeeded"][:max(1, min(last, 50))]
    tasks = [t for r in runs for t in ctx.store.tasks(r["id"])]
    out = tuning.analyze(tasks, ctx.settings, runs_used=len(runs))
    out["applied"] = tuning.START in (p.get("extra_config") or "")
    return out


@router.post("/pipelines/{pid}/tuning/apply")
def apply_tuning(pid: str, body: TuningApplyIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    p = _pipeline(ctx, pid)
    new = tuning.apply_to_config(p.get("extra_config") or "", body.config.strip())
    ctx.store.patch("pipelines", pid, {"extra_config": new})
    ctx.store.audit(user.email, "pipeline.tuning", pid, {"lines": body.config.count("\n") + 1})
    return {"extra_config": new}


# -- presets -------------------------------------------------------------------------
@router.get("/pipelines/{pid}/presets")
def presets(pid: str, request: Request, user: User = Depends(viewer)):
    return C(request).store.query("presets", {"pipeline_id": pid}, order_by="name")


@router.post("/pipelines/{pid}/presets")
def create_preset(pid: str, body: PresetIn, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    _pipeline(ctx, pid)
    if not body.name.strip():
        raise HTTPException(400, "Give the preset a name")
    clash = [x for x in ctx.store.query("presets", {"pipeline_id": pid}) if x["name"].lower() == body.name.strip().lower()]
    pid_ = clash[0]["id"] if clash else new_id(8)
    doc = {**body.model_dump(), "name": body.name.strip(), "pipeline_id": pid, "updated_by": user.email,
           "updated_at": time.time()}
    if not clash:
        doc.update({"created_by": user.email, "created_at": time.time()})
    ctx.store.patch("presets", pid_, doc)
    ctx.store.audit(user.email, "preset.save", pid_, {"pipeline": pid, "name": body.name})
    return ctx.store.get("presets", pid_)


@router.delete("/presets/{preset_id}")
def delete_preset(preset_id: str, request: Request, user: User = Depends(operator)):
    ctx = C(request)
    ctx.store.delete("presets", preset_id)
    ctx.store.audit(user.email, "preset.delete", preset_id)
    return {"ok": True}


# -- notification settings -------------------------------------------------------------
@router.get("/settings/notifications")
def get_notifications(request: Request, user: User = Depends(admin)):
    ctx = C(request)
    cfg = notify.masked(notify.get_settings(ctx.store))
    s = ctx.settings
    cfg["email_configured"] = bool(s.smtp_host)
    cfg["public_url"] = s.public_url
    return cfg


@router.put("/settings/notifications")
def put_notifications(body: NotificationsIn, request: Request, user: User = Depends(admin)):
    ctx = C(request)
    current = notify.get_settings(ctx.store)
    new = body.model_dump()
    for k in ("slack_webhook", "gchat_webhook"):
        if new[k].endswith("…"):   # unchanged masked value sent back by the UI
            new[k] = current.get(k, "")
        elif new[k] and not (new[k].startswith("https://") or new[k].startswith("http://127.0.0.1")):
            raise HTTPException(400, "Webhook URLs must start with https://")
    new["recipients"] = sorted({r.strip().lower() for r in new["recipients"] if "@" in r})
    ctx.store.set("settings", "notifications", new)
    ctx.store.audit(user.email, "settings.notifications", "", {"events": new["events"]})
    return get_notifications(request, user)


@router.post("/settings/notifications/test")
async def test_notifications(request: Request, user: User = Depends(admin)):
    ctx = C(request)
    sample = {"id": "test", "status": "failed", "pipeline_name": "nf-cockpit test", "run_name": "test-notification",
              "revision": "", "created_by": user.email, "created_at": time.time() - 754, "started_at": time.time() - 754,
              "completed_at": time.time(), "origin": "manual", "notify_emails": [user.email],
              "failure": {"process": "DEMO:STAR_ALIGN", "tag": "SAMPLE_1", "exit": 137,
                          "excerpt": "This is a test message from nf-cockpit.\nKilled (out of memory)"}}
    problems = await asyncio.to_thread(notify.dispatch, ctx.store, ctx.settings, sample, force=True)
    cfg = notify.get_settings(ctx.store)
    if not (cfg.get("slack_webhook") or cfg.get("gchat_webhook") or cfg.get("email_enabled")):
        raise HTTPException(400, "No channel is set up yet")
    return {"ok": not problems, "problems": problems}
