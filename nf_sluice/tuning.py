"""Right-sizing: compare what each process asked for with what it used, and
suggest Nextflow `withName` settings that would cost less while keeping headroom against running out of memory."""
from __future__ import annotations

import math
import re
from collections import defaultdict

from .cost import BOOT_OVERHEAD_S

GB = 1024 ** 3
NICE_GB = [1, 2, 3, 4, 6, 8, 12, 16, 20, 24, 32, 40, 48, 64, 80, 96, 128, 160, 192, 256, 320, 384, 512, 768]
MEM_HEADROOM = 1.25      # suggested memory = peak RSS × this, rounded up to a nice size
CPU_HEADROOM = 1.15
MIN_TASKS = 2            # need at least this many finished tasks to suggest anything
START, END = "// >>> nf-sluice tuning", "// <<< nf-sluice tuning"


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    k = (len(v) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def _nice_gb(gb: float) -> int:
    for n in NICE_GB:
        if n >= gb:
            return n
    return int(math.ceil(gb))


def _price(cpus: float, mem_bytes: float, s) -> float:
    p = cpus * s.price_vcpu_hour + (mem_bytes / GB) * s.price_gb_hour
    return p * (s.spot_factor if s.spot else 1.0)


def analyze(tasks: list[dict], settings, runs_used: int = 1) -> dict:
    by_proc: dict[str, list[dict]] = defaultdict(list)
    for t in tasks:
        if t.get("status") != "COMPLETED" or not t.get("realtime"):
            continue
        by_proc[(t.get("process") or "?").split(":")[-1]].append(t)
    rows = []
    for proc, ts in sorted(by_proc.items()):
        req_cpus = max(t.get("cpus") or 1 for t in ts)
        req_mem = max(t.get("memory") or 0 for t in ts)
        peaks = [t["peak_rss"] for t in ts if t.get("peak_rss")]
        cores = [(t.get("pct_cpu") or 0) / 100 for t in ts if t.get("pct_cpu") is not None]
        hours = [((t.get("realtime") or 0) / 1000 + BOOT_OVERHEAD_S) / 3600 for t in ts]
        row = {
            "process": proc, "tasks": len(ts),
            "requested": {"cpus": req_cpus, "memory": req_mem},
            "used": {"cpu_p95": round(_pct(cores, 0.95), 2), "cpu_mean": round(sum(cores) / len(cores), 2) if cores else None,
                     "mem_peak": max(peaks) if peaks else None, "mem_p95": _pct(peaks, 0.95) if peaks else None},
            "realtime_median_ms": _pct([t["realtime"] for t in ts], 0.5),
            "suggested": None, "verdict": "ok", "notes": [], "saving": 0.0, "current_cost": 0.0,
        }
        row["current_cost"] = round(sum(h * _price(req_cpus, req_mem or 2 * GB, settings) for h in hours), 4)
        if len(ts) < MIN_TASKS or not peaks or not cores:
            row["verdict"] = "not-enough-data"
            row["notes"].append("Needs at least two finished tasks with resource metrics.")
            rows.append(row)
            continue
        sug_mem = _nice_gb(max(peaks) * MEM_HEADROOM / GB) * GB
        sug_cpus = max(1, min(req_cpus, math.ceil(_pct(cores, 0.95) * CPU_HEADROOM)))
        if req_mem and max(peaks) > 0.9 * req_mem:
            row["verdict"] = "at-risk"
            row["notes"].append(f"Peak memory reached {max(peaks) / req_mem:.0%} of the request; tasks may be killed for running out of memory.")
            sug_mem = _nice_gb(req_mem * 1.5 / GB) * GB
            sug_cpus = req_cpus
        if _pct(cores, 0.95) > req_cpus * 0.95:
            row["notes"].append("CPU-bound: tasks use every core they get; more CPUs may make them faster.")
        if row["verdict"] != "at-risk":
            mem_cut = req_mem and sug_mem <= req_mem - 2 * GB and sug_mem <= req_mem * 0.8
            cpu_cut = sug_cpus <= req_cpus - 1 and sug_cpus <= req_cpus * 0.8
            if not (mem_cut or cpu_cut):
                rows.append(row)
                continue
            if not mem_cut:
                sug_mem = req_mem
            if not cpu_cut:
                sug_cpus = req_cpus
            row["verdict"] = "oversized"
        new_cost = sum(h * _price(sug_cpus, sug_mem, settings) for h in hours)
        row["suggested"] = {"cpus": sug_cpus, "memory": sug_mem}
        row["saving"] = round(row["current_cost"] - new_cost, 4)
        rows.append(row)
    rows.sort(key=lambda r: (r["verdict"] != "at-risk", -(r["saving"] or 0)))
    total_now = sum(r["current_cost"] for r in rows)
    total_saving = sum(max(0, r["saving"]) for r in rows if r["verdict"] == "oversized")
    return {
        "processes": rows, "runs": runs_used,
        "current_cost": round(total_now, 4), "saving": round(total_saving, 4),
        "saving_pct": round(total_saving / total_now * 100, 1) if total_now else 0,
        "config": config_snippet(rows),
    }


def config_snippet(rows: list[dict]) -> str:
    picks = [r for r in rows if r.get("suggested")]
    if not picks:
        return ""
    out = ["process {"]
    for r in picks:
        sug = r["suggested"]
        mem_gb = int(round(sug["memory"] / GB))
        out.append(f"    withName: '{r['process']}' {{")
        if sug["cpus"] != r["requested"]["cpus"]:
            out.append(f"        cpus   = {sug['cpus']}")
        if sug["memory"] != r["requested"]["memory"]:
            out.append(f"        memory = {mem_gb}.GB")
        out.append("    }")
    out.append("}")
    return "\n".join(out)


def apply_to_config(existing: str, snippet: str) -> str:
    """Replace (or add) the managed tuning block in a pipeline's extra config."""
    block = f"{START}\n{snippet}\n{END}" if snippet else ""
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if pattern.search(existing or ""):
        return pattern.sub(block, existing).strip() + "\n"
    return ((existing or "").rstrip() + "\n\n" + block).strip() + "\n"
