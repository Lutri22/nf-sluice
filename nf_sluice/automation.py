"""Schedules (cron) and bucket triggers (new data → new run)."""
from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import time
from collections import defaultdict

from .cron import Cron
from .engine import ACTIVE, Engine
from .samplesheet import pair_fastqs, schema_columns, to_csv
from .pipelines import fetch_metadata
from .storage import Storage
from .validation import validate_launch


def _fid(trigger_id: str, uri: str) -> str:
    return hashlib.sha1(f"{trigger_id}|{uri}".encode()).hexdigest()[:20]


def _folder(uri: str) -> str:
    return uri.rsplit("/", 1)[0] + "/"


class Automation:
    def __init__(self, engine: Engine, storage: Storage):
        self.engine = engine
        self.store = engine.store
        self.s = engine.s
        self.storage = storage
        self._last_poll: dict[str, float] = {}

    # -- every automated run goes through the same pre-run check as the UI --------
    def _create(self, pipeline: dict, **kw) -> dict:
        from .budget import BudgetExceeded
        try:
            run = self.engine.create_run(pipeline, **kw)
        except BudgetExceeded as exc:  # record it, so people see why nothing ran
            run = self.engine.create_run(pipeline, check_budget=False, **kw)
            self.engine.finish(run["id"], status="failed", error=f"Not launched: {exc}")
            self.engine.patch_run(run["id"], {"phase": "over-budget"})
            return run
        try:
            meta = asyncio.run(fetch_metadata(self.store, self.s.repos_dir, pipeline, run.get("revision", "")))
            report = validate_launch(meta=meta, params=run.get("params", {}), profile=run.get("profile", ""),
                                     storage=self.storage, settings=self.s)
        except Exception:
            return run  # can't check (e.g. Git unreachable): let Nextflow be the judge
        self.engine.patch_run(run["id"], {"precheck": report})
        if not report["ok"]:
            lines = [f"--{e['param']}: {e['message']}" if e["param"] else e["message"] for e in report["errors"][:20]]
            self.engine.finish(run["id"], status="failed",
                               error="The pre-run check found problems, so nothing was launched:\n" + "\n".join(lines))
            self.engine.patch_run(run["id"], {"phase": "check-failed"})
        return run

    # -- schedules ---------------------------------------------------------------
    def next_fire(self, sched: dict, after: float | None = None) -> float:
        return Cron(sched["cron"], sched.get("timezone") or "UTC").next_after(after or time.time())

    def run_schedules(self, now: float) -> list[str]:
        fired = []
        for sch in self.store.query("schedules", {"enabled": True}):
            nf = sch.get("next_fire")
            if nf is None:
                self.store.patch("schedules", sch["id"], {"next_fire": self.next_fire(sch, now)})
                continue
            if nf > now:
                continue
            patch = {"next_fire": self.next_fire(sch, now), "last_fired": now}
            last = self.store.get("runs", sch["last_run_id"]) if sch.get("last_run_id") else None
            if sch.get("skip_if_running", True) and last and last["status"] in (*ACTIVE, "queued"):
                patch["last_skipped"] = now
                self.store.patch("schedules", sch["id"], patch)
                continue
            pipeline = self.store.get("pipelines", sch["pipeline_id"])
            if not pipeline:
                patch.update({"enabled": False, "last_error": "pipeline was deleted"})
                self.store.patch("schedules", sch["id"], patch)
                continue
            run = self._create(pipeline, revision=sch.get("revision", ""), params=sch.get("params", {}),
                                         profile=sch.get("profile", ""), user=sch.get("created_by", ""),
                                         origin=f"schedule:{sch['name']}")
            patch["last_run_id"] = run["id"]
            self.store.patch("schedules", sch["id"], patch)
            fired.append(run["id"])
        return fired

    # -- triggers: observing files ---------------------------------------------------
    def observe(self, trig: dict, uri: str, updated: float | None = None) -> bool:
        base = uri.rsplit("/", 1)[-1]
        watch = trig["watch_uri"].rstrip("/") + "/"
        if not uri.startswith(watch):
            return False
        kind = None
        if trig.get("sentinel") and base == trig["sentinel"]:
            kind = "sentinel"
        elif fnmatch.fnmatch(base, trig.get("pattern") or "*"):
            kind = "data"
        if not kind:
            return False
        fid = _fid(trig["id"], uri)
        if self.store.get("trigger_files", fid):
            return False
        self.store.set("trigger_files", fid, {"trigger_id": trig["id"], "uri": uri, "kind": kind,
                                              "folder": _folder(uri), "first_seen": time.time(),
                                              "updated": updated, "consumed_by": None})
        return True

    def scan(self, trig: dict, *, mark_consumed: str | None = None) -> int:
        new = 0
        patterns = [trig.get("pattern") or "*"] + ([trig["sentinel"]] if trig.get("sentinel") else [])
        for pat in patterns:
            for e in self.storage.walk(trig["watch_uri"], pat):
                if self.observe(trig, e.uri, e.updated):
                    new += 1
                    if mark_consumed:
                        self.store.patch("trigger_files", _fid(trig["id"], e.uri), {"consumed_by": mark_consumed})
        return new

    def on_bucket_event(self, bucket: str, name: str, updated: float | None = None) -> list[str]:
        uri = f"gs://{bucket}/{name}"
        hit = []
        for trig in self.store.query("triggers", {"enabled": True}):
            if self.observe(trig, uri, updated):
                hit.append(trig["id"])
        return hit

    # -- triggers: deciding to fire ----------------------------------------------------
    def run_triggers(self, now: float) -> list[str]:
        fired = []
        for trig in self.store.query("triggers", {"enabled": True}):
            try:
                if not self.s.is_cloud or trig.get("poll", False):
                    if now - self._last_poll.get(trig["id"], 0) >= self.s.trigger_poll_seconds:
                        self._last_poll[trig["id"]] = now
                        self.scan(trig)
                fired += self._evaluate(trig, now)
                self.store.patch("triggers", trig["id"], {"last_checked": now, "last_error": None})
            except Exception as exc:  # keep other triggers going
                self.store.patch("triggers", trig["id"], {"last_checked": now, "last_error": str(exc)[:500]})
        return fired

    def _pending(self, trig: dict) -> list[dict]:
        return [f for f in self.store.query("trigger_files", {"trigger_id": trig["id"]}) if not f.get("consumed_by")]

    def _evaluate(self, trig: dict, now: float) -> list[str]:
        pending = self._pending(trig)
        data = [f for f in pending if f["kind"] == "data"]
        if not data:
            return []
        settle = int(trig.get("settle_seconds") or 0)
        groups: list[tuple[str | None, list[dict], list[dict]]] = []
        if trig.get("mode") == "per_folder":
            by_folder: dict[str, list[dict]] = defaultdict(list)
            for f in data:
                by_folder[f["folder"]].append(f)
            sentinels = {f["folder"]: f for f in pending if f["kind"] == "sentinel"}
            for folder, files in by_folder.items():
                if trig.get("sentinel"):
                    if folder in sentinels:
                        groups.append((folder, files, [sentinels[folder]]))
                elif now - max(f["first_seen"] for f in files) >= settle:
                    groups.append((folder, files, []))
        elif now - max(f["first_seen"] for f in data) >= settle:
            groups.append((None, data, [f for f in pending if f["kind"] == "sentinel"]))
        return [self._fire(trig, folder, files, extra) for folder, files, extra in groups]

    def _fire(self, trig: dict, folder: str | None, files: list[dict], extra: list[dict]) -> str:
        pipeline = self.store.get("pipelines", trig["pipeline_id"])
        if not pipeline:
            raise RuntimeError("pipeline was deleted")
        params = dict(trig.get("params") or {})
        uris = [f["uri"] for f in files]
        if trig.get("build_samplesheet", True):
            sheet = pair_fastqs(uris)
            columns, sheet_extra = None, {}
            try:  # follow the pipeline's own samplesheet schema: column order + defaults
                meta = asyncio.run(fetch_metadata(self.store, self.s.repos_dir, pipeline, trig.get("revision", "")))
                sheet_schema = (meta.get("input_schemas") or {}).get(trig.get("input_param") or "input")
                cols, sheet_extra = schema_columns(sheet_schema)
                columns = [c for c in cols if c in ("sample", "fastq_1", "fastq_2") or c in sheet_extra
                           or c in (trig.get("samplesheet_extra") or {})] or None
            except Exception:
                pass
            sheet_extra.update(trig.get("samplesheet_extra") or {})
            csv_text = to_csv(sheet["rows"], sheet_extra, columns)
            if not self.s.staging_uri:
                raise RuntimeError("SLUICE_STAGING_URI must be set to write samplesheets")
            dest = f"{self.s.staging_uri}/samplesheets/trigger-{trig['id']}-{int(time.time())}.csv"
            self.storage.write_text(dest, csv_text)
            params[trig.get("input_param") or "input"] = dest
        else:
            params[trig.get("input_param") or "input"] = folder or trig["watch_uri"]
        run = self._create(pipeline, revision=trig.get("revision", ""), params=params,
                                     profile=trig.get("profile", ""), user=trig.get("created_by", ""),
                                     origin=f"trigger:{trig['name']}")
        for f in files + extra:
            self.store.patch("trigger_files", _fid(trig["id"], f["uri"]), {"consumed_by": run["id"]})
        self.store.patch("triggers", trig["id"], {"last_fired": time.time(), "last_run_id": run["id"]})
        return run["id"]

    # -- the heartbeat -------------------------------------------------------------
    def tick(self) -> dict:
        now = time.time()
        out = {"schedules": self.run_schedules(now), "triggers": self.run_triggers(now)}
        self.engine.reconcile()
        from .budget import enforce
        out["budget"] = enforce(self.engine)
        out["dispatched"] = self.engine.dispatch()
        return out
