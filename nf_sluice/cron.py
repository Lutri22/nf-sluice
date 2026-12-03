"""Minimal 5-field cron (minute hour day-of-month month day-of-week) with
timezone support. Supports *, lists, ranges, steps, names and @aliases."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ALIASES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DAYS = {d: i for i, d in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}
BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]


class CronError(ValueError):
    pass


def _field(spec: str, lo: int, hi: int, names: dict[str, int] | None) -> set[int]:
    values: set[int] = set()
    for part in spec.split(","):
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            if not step_s.isdigit() or int(step_s) == 0:
                raise CronError(f"bad step in {spec!r}")
            step = int(step_s)

        def num(tok: str) -> int:
            tok = tok.lower()
            if names and tok in names:
                return names[tok]
            if not tok.isdigit():
                raise CronError(f"bad value {tok!r}")
            return int(tok)

        if part == "*":
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = num(a), num(b)
        else:
            start = num(part)
            end = hi if step > 1 else start
        if hi == 6 and end == 7:  # allow 7 = Sunday
            end = 6
            values.add(0)
        if start == 7 and hi == 6:
            start = 0
        if not (lo <= start <= hi and lo <= end <= hi and start <= end):
            raise CronError(f"{part!r} out of range {lo}-{hi}")
        values.update(range(start, end + 1, step))
    return values


class Cron:
    def __init__(self, expr: str, tz: str = "UTC"):
        self.expr = expr.strip()
        fields = ALIASES.get(self.expr.lower(), self.expr).split()
        if len(fields) != 5:
            raise CronError("cron needs 5 fields: minute hour day month weekday")
        try:
            self.tz = ZoneInfo(tz or "UTC")
        except Exception as exc:
            raise CronError(f"unknown timezone {tz!r}") from exc
        self.minute, self.hour, self.dom, self.month, self.dow = (
            _field(f, lo, hi, MONTHS if i == 3 else DAYS if i == 4 else None)
            for i, (f, (lo, hi)) in enumerate(zip(fields, BOUNDS))
        )
        self._dom_any = fields[2] == "*"
        self._dow_any = fields[4] == "*"

    def _day_ok(self, d: datetime) -> bool:
        dom_ok = d.day in self.dom
        dow_ok = (d.weekday() + 1) % 7 in self.dow
        if self._dom_any and self._dow_any:
            return True
        if self._dom_any:
            return dow_ok
        if self._dow_any:
            return dom_ok
        return dom_ok or dow_ok  # classic cron semantics

    def next_after(self, ts: float) -> float:
        t = datetime.fromtimestamp(ts, self.tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit = t + timedelta(days=366 * 5)
        while t < limit:
            if t.month not in self.month:
                t = (t.replace(day=1, hour=0, minute=0) + timedelta(days=32)).replace(day=1)
                continue
            if not self._day_ok(t):
                t = (t + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if t.hour not in self.hour:
                t = (t + timedelta(hours=1)).replace(minute=0)
                continue
            if t.minute not in self.minute:
                t += timedelta(minutes=1)
                continue
            return t.timestamp()
        raise CronError("cron expression never fires")

    def upcoming(self, ts: float, n: int = 3) -> list[float]:
        out = []
        for _ in range(n):
            ts = self.next_after(ts)
            out.append(ts)
        return out
