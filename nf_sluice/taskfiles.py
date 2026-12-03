"""Read Nextflow's per-task files (.command.err, .command.sh, …) from task work
directories in GCS or on disk, and summarise why a run failed."""
from __future__ import annotations

from pathlib import Path

TASK_FILES = {
    ".command.err": "Error output",
    ".command.out": "Standard output",
    ".command.sh": "Script",
    ".command.log": "Combined log",
    ".command.run": "Wrapper script",
    ".exitcode": "Exit code",
}


def _allowed(workdir: str, run: dict, settings) -> bool:
    if not workdir or ".." in workdir:
        return False
    roots = [r.rstrip("/") + "/" for r in (run.get("work_dir"), settings.work_dir) if r]
    if not roots and not settings.is_cloud:
        roots = [str(settings.data_dir) + "/"]
    return any(workdir.rstrip("/") + "/" == r or workdir.startswith(r) for r in roots)


def read_task_file(settings, run: dict, workdir: str, name: str, tail: int = 200_000) -> dict | None:
    """Return {"text", "size", "truncated"} or None if the file is missing/unreadable."""
    if name not in TASK_FILES or not _allowed(workdir, run, settings):
        return None
    if workdir.startswith("gs://"):
        try:
            from google.cloud import storage
        except ImportError:
            return None
        bucket, _, prefix = workdir[5:].partition("/")
        blob = storage.Client().bucket(bucket).blob(f"{prefix.rstrip('/')}/{name}")
        try:
            blob.reload()
            size = blob.size or 0
            data = blob.download_as_bytes(start=max(0, size - tail)) if size else b""
        except Exception:
            return None
    else:
        path = Path(workdir) / name
        if not path.is_file():
            return None
        size = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(max(0, size - tail))
            data = fh.read()
    return {"text": data.decode(errors="replace"), "size": size, "truncated": size > tail}


def _tail_lines(text: str, n: int) -> str:
    lines = [ln for ln in text.rstrip().splitlines()]
    return "\n".join(lines[-n:])


def failure_summary(settings, run: dict, tasks: list[dict]) -> dict | None:
    """Pick the failed task that most likely broke the run and grab its stderr."""
    failed = [t for t in tasks if t.get("status") == "FAILED"]
    if not failed:
        return None
    # Prefer failures that were not retried successfully (last attempt), newest first.
    failed.sort(key=lambda t: (t.get("attempt") or 1, t.get("complete") or 0), reverse=True)
    t = failed[0]
    out: dict = {"task_id": t["task_id"], "process": t.get("process"), "tag": t.get("tag"),
                 "name": t.get("name"), "exit": t.get("exit"), "workdir": t.get("workdir"),
                 "failed_tasks": len(failed)}
    for fname in (".command.err", ".command.out"):
        f = read_task_file(settings, run, t.get("workdir") or "", fname, tail=20_000)
        if f and f["text"].strip():
            out["excerpt"] = _tail_lines(f["text"], 25)[-3000:]
            out["excerpt_file"] = fname
            break
    return out
