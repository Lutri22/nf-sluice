"""Machine-to-machine endpoints: head-job callbacks, the scheduler tick and
bucket events. In cloud mode these live on the separate *ingest* Cloud Run
service, protected by Cloud Run IAM (no IAP), so Batch, Cloud Scheduler and
Eventarc can call it with their service-account identities."""
from __future__ import annotations

import asyncio
import datetime as dt
import hmac
import time

from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth import internal_only

router = APIRouter(prefix="/internal")


def C(request: Request):
    return request.app.state.ctx


def _run(request: Request, rid: str, token: str) -> dict:
    run = C(request).store.get("runs", rid)
    if not run or not hmac.compare_digest(run.get("token", ""), token):
        raise HTTPException(404, "unknown run")
    return run


@router.get("/head/{rid}/{token}/bundle")
def head_bundle(rid: str, token: str, request: Request, _=Depends(internal_only)):
    ctx = C(request)
    run = _run(request, rid, token)
    ctx.engine.patch_run(rid, {"phase": "head-started"})
    return ctx.engine.bundle(run)


@router.post("/head/{rid}/{token}/events")
async def head_events(rid: str, token: str, request: Request, _=Depends(internal_only)):
    run = _run(request, rid, token)
    body = await request.json()
    events = body if isinstance(body, list) else [body]
    await asyncio.to_thread(C(request).engine.on_events, run, events)
    return {"ok": True, "n": len(events)}


@router.post("/head/{rid}/{token}/status")
async def head_status(rid: str, token: str, request: Request, _=Depends(internal_only)):
    run = _run(request, rid, token)
    C(request).engine.on_status(run, await request.json())
    return {"ok": True}


@router.get("/head/{rid}/{token}/control")
def head_control(rid: str, token: str, request: Request, _=Depends(internal_only)):
    run = _run(request, rid, token)
    return {"cancel": bool(run.get("cancel_requested"))}


@router.post("/head/{rid}/{token}/dag")
async def head_dag(rid: str, token: str, request: Request, _=Depends(internal_only)):
    run = _run(request, rid, token)
    body = await request.json()
    await asyncio.to_thread(C(request).engine.on_dag, run, body.get("mermaid", ""), bool(body.get("final")))
    return {"ok": True}


@router.post("/head/{rid}/{token}/exit")
async def head_exit(rid: str, token: str, request: Request, _=Depends(internal_only)):
    run = _run(request, rid, token)
    ctx = C(request)
    await asyncio.to_thread(ctx.engine.on_exit, run, await request.json())
    await asyncio.to_thread(ctx.engine.dispatch)  # a slot just freed up
    return {"ok": True}


@router.post("/weblog/{rid}/{token}")
async def plain_weblog(rid: str, token: str, request: Request, _=Depends(internal_only)):
    """Raw Nextflow -with-weblog target, for runs started by hand on the CLI."""
    run = _run(request, rid, token)
    event = await request.json()
    await asyncio.to_thread(C(request).engine.on_events, run, [event])
    return {"ok": True}


@router.post("/tick")
async def tick(request: Request, _=Depends(internal_only)):
    return await asyncio.to_thread(C(request).automation.tick)


@router.post("/gcs-event")
async def gcs_event(request: Request, _=Depends(internal_only)):
    """Eventarc 'google.cloud.storage.object.v1.finalized' (binary CloudEvent mode)."""
    body = await request.json()
    data = body.get("data", body) if isinstance(body, dict) else {}
    bucket, name = data.get("bucket"), data.get("name")
    if not bucket or not name:
        raise HTTPException(400, "not a storage object event")
    updated = None
    if data.get("updated"):
        try:
            updated = dt.datetime.fromisoformat(data["updated"].replace("Z", "+00:00")).timestamp()
        except ValueError:
            updated = time.time()
    hits = await asyncio.to_thread(C(request).automation.on_bucket_event, bucket, name, updated)
    return {"matched_triggers": hits}
