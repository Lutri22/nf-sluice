"""Budget limits: a cost limit per run and per calendar month, from the live cost estimates.

Admins set them under Settings → Budget. With action "warn", runs over a limit are flagged and
launches go ahead; with "stop", a run that passes its limit is cancelled, and nothing new is
launched once the month's limit is reached. Limits use nf-sluice's estimates (see cost.py),
so they only apply when costs are shown (SLUICE_COSTS).
"""
from __future__ import annotations

import datetime as dt
import time

from . import cost as costmod

DEFAULTS = {"run_limit": 0.0, "monthly_limit": 0.0, "action": "warn"}   # 0 means no limit
ACTIVE = ("starting", "running")


class BudgetExceeded(ValueError):
    pass


def get(store) -> dict:
    return {**DEFAULTS, **(store.get("settings", "budget") or {})}


def month_start(now: float | None = None) -> float:
    d = dt.datetime.fromtimestamp(now or time.time(), dt.timezone.utc)
    return dt.datetime(d.year, d.month, 1, tzinfo=dt.timezone.utc).timestamp()


def month_spend(store, now: float | None = None) -> float:
    """Estimated spend of every run started this calendar month (UTC), finished or still going."""
    start = month_start(now)
    total = 0.0
    for r in store.query("runs", order_by="created_at", desc=True, limit=5000):
        if (r.get("created_at") or 0) < start:
            break
        total += float(((r.get("cost") or {}).get("estimate")) or 0)
    return round(total, 2)


def check_launch(store, settings) -> str | None:
    """Raise BudgetExceeded if new runs must not start; return a warning if they may but are over."""
    if not settings.costs:
        return None
    b = get(store)
    limit = float(b.get("monthly_limit") or 0)
    if limit <= 0:
        return None
    spend = month_spend(store)
    if spend < limit:
        return None
    msg = (f"This month's estimated spend (${spend:,.2f}) has reached the ${limit:,.2f} limit. "
           "An admin can change it under Settings → Budget.")
    if b.get("action") == "stop":
        raise BudgetExceeded(msg)
    return msg


def enforce(engine) -> list[str]:
    """Update the live cost of active runs, and act on runs that pass the per-run limit."""
    s, store = engine.s, engine.store
    if not s.costs:
        return []
    b = get(store)
    limit = float(b.get("run_limit") or 0)
    acted = []
    for status in ACTIVE:
        for run in store.query("runs", {"status": status}):
            c = costmod.run_cost(store.tasks(run["id"]), s)
            old = float(((run.get("cost") or {}).get("estimate")) or 0)
            if abs(c["estimate"] - old) >= 0.01:
                engine.patch_run(run["id"], {"cost": c})  # also feeds the month's spend
            if limit <= 0 or c["estimate"] < limit or run.get("budget"):
                continue
            info = {"limit": limit, "estimate": round(c["estimate"], 2), "at": time.time()}
            if b.get("action") == "stop":
                engine.patch_run(run["id"], {"budget": {**info, "state": "stopped"},
                                             "error_message": f"Stopped by nf-sluice: the estimated cost "
                                                              f"(${c['estimate']:,.2f}) passed the run limit "
                                                              f"of ${limit:,.2f}."})
                engine.cancel(store.get("runs", run["id"]), "budget")
                store.audit("budget", "run.budget_stop", run["id"], info)
            else:
                engine.patch_run(run["id"], {"budget": {**info, "state": "over"}})
                store.audit("budget", "run.budget_over", run["id"], info)
            acted.append(run["id"])
    return acted
