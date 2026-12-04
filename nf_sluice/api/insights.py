"""Results browser, run comparison and budget settings."""
from __future__ import annotations

import asyncio
import mimetypes
import statistics
from collections import defaultdict
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from .. import budget
from ..auth import User, current_user, require
from ..models import BudgetIn
from ..storage import StorageError
from .public import C, _run

router = APIRouter(prefix="/api")
viewer, admin = current_user, require("admin")
MAX_FILE = 50_000_000
TEXT = {".txt", ".tsv", ".csv", ".log", ".json", ".yml", ".yaml", ".md", ".mmd", ".nf", ".config", ".bed",
        ".gtf", ".gff", ".vcf", ".sam", ".fasta", ".fa", ".err", ".out", ".sh", ".version", ".versions"}
SANDBOX = "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox allow-downloads"


# -- results browser ---------------------------------------------------------------------
def _outdir(run: dict) -> str:
    out = str((run.get("params") or {}).get("outdir") or "").rstrip("/")
    if not out:
        raise HTTPException(404, "This run has no --outdir, so there are no results to browse")
    return out


def _join(root: str, rel: str) -> str:
    parts = [p for p in (rel or "").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise HTTPException(400, "Paths can't go above the run's output folder")
    return "/".join([root, *parts]) if parts else root


@router.get("/runs/{rid}/results")
async def results(rid: str, request: Request, path: str = "", user: User = Depends(viewer)):
    ctx = C(request)
    run = _run(ctx, rid)
    root = _outdir(run)
    try:
        listing = await asyncio.to_thread(ctx.storage.list, _join(root, path), 2000)
    except StorageError as exc:
        missing = "outside the configured storage roots" in str(exc)
        raise HTTPException(403 if missing else 404,
                            "The output folder isn't in the storage nf-sluice may browse (SLUICE_STORAGE_ROOTS)"
                            if missing else f"No results yet: {exc}") from exc
    base = listing["uri"].rstrip("/")
    here = "/".join(p for p in path.split("/") if p)
    entries = [{**e, "path": f"{here}/{e['name']}".strip("/")} for e in listing["entries"]]
    highlights = []
    if not path:  # point straight at the MultiQC report(s), wherever the pipeline put them
        try:
            norm_root = ctx.storage.check(root).rstrip("/")
            found = await asyncio.to_thread(ctx.storage.walk, f"{root}/multiqc", "multiqc_report.html", 200)
            highlights = [{"name": "MultiQC report", "path": f.uri[len(norm_root):].lstrip("/")}
                          for f in found[:5] if f.uri.startswith(norm_root)]
        except StorageError:
            pass
    return {"root": root, "path": path.strip("/"), "uri": base, "entries": entries, "highlights": highlights}


@router.get("/runs/{rid}/results/file")
async def result_file(rid: str, request: Request, path: str, download: bool = False,
                      user: User = Depends(viewer)):
    ctx = C(request)
    run = _run(ctx, rid)
    uri = _join(_outdir(run), path)
    try:
        data, _size = await asyncio.to_thread(ctx.storage.read_bytes, uri, MAX_FILE)
    except StorageError as exc:
        raise HTTPException(404 if "doesn't exist" in str(exc) else 413, str(exc)) from exc
    name = uri.rsplit("/", 1)[-1]
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    media = "text/plain; charset=utf-8" if ext in TEXT else (mimetypes.guess_type(name)[0] or "application/octet-stream")
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=60"}
    if media.startswith(("text/html", "image/svg")):
        headers["Content-Security-Policy"] = SANDBOX   # pipeline output: no access to the app's session
    if download or media == "application/octet-stream":
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(name)}"
    if download:
        ctx.store.audit(user.email, "results.download", rid, {"path": path})
    return Response(content=data, media_type=media, headers=headers)


# -- run comparison ----------------------------------------------------------------------
def _flat(d, prefix=""):
    out = {}
    for k, v in (d or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def _proc_stats(tasks: list[dict]) -> dict:
    by = defaultdict(list)
    for t in tasks:
        by[(t.get("process") or "?").split(":")[-1]].append(t)
    out = {}
    for proc, ts in by.items():
        done = [t for t in ts if t.get("status") in ("COMPLETED", "CACHED")]
        times = [t["realtime"] for t in done if t.get("realtime")]
        peaks = [t["peak_rss"] for t in done if t.get("peak_rss")]
        out[proc] = {"tasks": len(ts), "failed": sum(t.get("status") == "FAILED" for t in ts),
                     "cached": sum(t.get("status") == "CACHED" for t in ts),
                     "median_realtime": statistics.median(times) if times else None,
                     "max_peak_rss": max(peaks) if peaks else None,
                     "cpus": max((t.get("cpus") or 0) for t in ts) or None,
                     "memory": max((t.get("memory") or 0) for t in ts) or None}
    return out


def _summary(run: dict) -> dict:
    keys = ("id", "run_name", "status", "pipeline_id", "pipeline_name", "revision", "profile", "created_at",
            "started_at", "completed_at", "created_by", "origin", "spot", "error_message")
    out = {k: run.get(k) for k in keys}
    out["cost"] = (run.get("cost") or {}).get("estimate")
    out["duration"] = ((run.get("completed_at") or 0) - (run.get("started_at") or run.get("created_at") or 0)) \
        if run.get("completed_at") else None
    return out


@router.get("/compare")
def compare(a: str, b: str, request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    ra, rb = _run(ctx, a), _run(ctx, b)
    pa, pb = _flat(ra.get("params")), _flat(rb.get("params"))
    params = [{"key": k, "a": pa.get(k), "b": pb.get(k)} for k in sorted(set(pa) | set(pb)) if pa.get(k) != pb.get(k)]
    settings = [{"key": k, "a": ra.get(k) or "", "b": rb.get(k) or ""}
                for k in ("revision", "profile", "extra_config", "spot") if (ra.get(k) or "") != (rb.get(k) or "")]
    sa, sb = _proc_stats(ctx.store.tasks(a)), _proc_stats(ctx.store.tasks(b))
    processes = [{"process": p, "a": sa.get(p), "b": sb.get(p)} for p in sorted(set(sa) | set(sb))]
    return {"a": _summary(ra), "b": _summary(rb), "params": params, "settings": settings,
            "same_pipeline": ra.get("pipeline_id") == rb.get("pipeline_id"), "processes": processes}


# -- budget --------------------------------------------------------------------------------
@router.get("/settings/budget")
def get_budget(request: Request, user: User = Depends(viewer)):
    ctx = C(request)
    return {**budget.get(ctx.store), "month_spend": budget.month_spend(ctx.store), "enabled": ctx.settings.costs}


@router.put("/settings/budget")
def put_budget(body: BudgetIn, request: Request, user: User = Depends(admin)):
    ctx = C(request)
    ctx.store.set("settings", "budget", body.model_dump())
    ctx.store.audit(user.email, "settings.budget", "", body.model_dump())
    return get_budget(request, user)
