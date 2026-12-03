"""Cost estimation for Google Batch tasks, plus optional actual cost from the
Cloud Billing export in BigQuery (resources are labelled with cockpit-run)."""
from __future__ import annotations

import time
from collections import defaultdict

from .settings import Settings

GB = 1024 ** 3
# Batch VMs take a while to provision; tasks are billed for that time too.
BOOT_OVERHEAD_S = 60


def task_cost(task: dict, s: Settings, now: float | None = None) -> float:
    start = task.get("start") or task.get("submit")
    if not start:
        return 0.0
    end = task.get("complete") or (now or time.time()) * 1000
    if task.get("status") == "CACHED":
        return 0.0
    hours = max(0.0, (end - start) / 1000 + BOOT_OVERHEAD_S) / 3600
    cpus = task.get("cpus") or 1
    mem_gb = (task.get("memory") or 2 * GB) / GB
    price = cpus * s.price_vcpu_hour + mem_gb * s.price_gb_hour
    if s.spot:
        price *= s.spot_factor
    return price * hours


def run_cost(tasks: list[dict], s: Settings) -> dict:
    now = time.time()
    by_process: dict[str, float] = defaultdict(float)
    cpu_hours = 0.0
    for t in tasks:
        c = task_cost(t, s, now)
        by_process[(t.get("process") or "?").split(":")[-1]] += c
        if t.get("realtime"):
            cpu_hours += (t.get("cpus") or 1) * t["realtime"] / 3_600_000
    total = sum(by_process.values())
    return {
        "estimate": round(total, 4),
        "by_process": sorted(({"process": k, "cost": round(v, 4)} for k, v in by_process.items()),
                             key=lambda x: -x["cost"]),
        "cpu_hours": round(cpu_hours, 2),
        "assumptions": {
            "vcpu_hour": s.price_vcpu_hour, "gb_hour": s.price_gb_hour,
            "spot": s.spot, "spot_factor": s.spot_factor if s.spot else 1.0,
            "boot_overhead_s": BOOT_OVERHEAD_S,
        },
    }


def billed_cost(s: Settings, run_id: str) -> dict | None:
    """Query the BigQuery billing export for resources labelled with this run."""
    if not s.billing_table:
        return None
    try:
        from google.cloud import bigquery
    except ImportError:
        return {"error": "google-cloud-bigquery not installed"}
    client = bigquery.Client(project=s.gcp_project or None)
    sql = f"""
        SELECT service.description AS service, SUM(cost) AS cost, ANY_VALUE(currency) AS currency
        FROM `{s.billing_table}`, UNNEST(labels) AS l
        WHERE l.key = 'cockpit-run' AND l.value = @run
        GROUP BY service ORDER BY cost DESC
    """
    job = client.query(sql, job_config=bigquery.QueryJobConfig(
        query_parameters=[bigquery.ScalarQueryParameter("run", "STRING", run_id.lower())]))
    rows = [dict(r) for r in job.result()]
    return {"total": round(sum(r["cost"] or 0 for r in rows), 4),
            "currency": rows[0]["currency"] if rows else "USD", "by_service": rows}
