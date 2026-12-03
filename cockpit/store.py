"""Document store with two interchangeable backends.

* ``SqliteStore``    – local / single-VM mode, zero setup.
* ``FirestoreStore`` – Cloud Run mode, serverless and shared between instances.

Collections: users, pipelines, meta_cache, runs, schedules, triggers,
trigger_files, audit. Tasks are stored per run (a sub-collection in Firestore).
Queries deliberately stay simple (equality filters + one sort field) so
Firestore needs no composite indexes.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


def new_id(n: int = 10) -> str:
    return uuid.uuid4().hex[:n]


class Store(ABC):
    @abstractmethod
    def get(self, coll: str, doc_id: str) -> dict | None: ...

    @abstractmethod
    def set(self, coll: str, doc_id: str, doc: dict) -> None: ...

    @abstractmethod
    def patch(self, coll: str, doc_id: str, fields: dict) -> None: ...

    @abstractmethod
    def delete(self, coll: str, doc_id: str) -> None: ...

    @abstractmethod
    def query(self, coll: str, where: dict | None = None, order_by: str | None = None,
              desc: bool = False, limit: int | None = None) -> list[dict]: ...

    @abstractmethod
    def task_patch(self, run_id: str, task_id: int, fields: dict) -> None: ...

    @abstractmethod
    def tasks(self, run_id: str, updated_since: float | None = None) -> list[dict]: ...

    @abstractmethod
    def task_get(self, run_id: str, task_id: int) -> dict | None: ...

    def add(self, coll: str, doc: dict) -> str:
        doc_id = f"{int(time.time() * 1000):013d}-{new_id(6)}"
        self.set(coll, doc_id, doc)
        return doc_id

    def audit(self, user: str | None, action: str, target: str = "", detail: Any = None) -> None:
        self.add("audit", {"ts": time.time(), "user": user, "action": action,
                           "target": target, "detail": detail or {}})


class SqliteStore(Store):
    def __init__(self, path: Path | str):
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._tables: set[str] = set()
        self._table("tasks")
        self.conn.execute("CREATE INDEX IF NOT EXISTS tasks_run ON c_tasks "
                          "(json_extract(doc, '$.run_id'), json_extract(doc, '$.updated'))")

    def _table(self, coll: str) -> str:
        name = "c_" + "".join(ch for ch in coll if ch.isalnum() or ch == "_")
        if name not in self._tables:
            with self._lock:
                self.conn.execute(f"CREATE TABLE IF NOT EXISTS {name} (id TEXT PRIMARY KEY, doc TEXT NOT NULL)")
            self._tables.add(name)
        return name

    def get(self, coll, doc_id):
        with self._lock:
            row = self.conn.execute(f"SELECT doc FROM {self._table(coll)} WHERE id = ?", (doc_id,)).fetchone()
        return {**json.loads(row[0]), "id": doc_id} if row else None

    def set(self, coll, doc_id, doc):
        doc = {k: v for k, v in doc.items() if k != "id"}
        with self._lock:
            self.conn.execute(f"INSERT OR REPLACE INTO {self._table(coll)} (id, doc) VALUES (?, ?)",
                              (doc_id, json.dumps(doc, default=str)))

    def patch(self, coll, doc_id, fields):
        with self._lock:
            current = self.get(coll, doc_id) or {}
            current.update(fields)
            self.set(coll, doc_id, current)

    def delete(self, coll, doc_id):
        with self._lock:
            self.conn.execute(f"DELETE FROM {self._table(coll)} WHERE id = ?", (doc_id,))

    def query(self, coll, where=None, order_by=None, desc=False, limit=None):
        sql = f"SELECT id, doc FROM {self._table(coll)}"
        args: list[Any] = []
        if where:
            sql += " WHERE " + " AND ".join(f"json_extract(doc, '$.{k}') = ?" for k in where)
            args += [int(v) if isinstance(v, bool) else v for v in where.values()]
        if order_by:
            sql += f" ORDER BY json_extract(doc, '$.{order_by}') {'DESC' if desc else 'ASC'}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self._lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [{**json.loads(d), "id": i} for i, d in rows]

    def task_patch(self, run_id, task_id, fields):
        key = f"{run_id}:{int(task_id):07d}"
        with self._lock:
            current = self.get("tasks", key) or {"run_id": run_id, "task_id": int(task_id)}
            current.update({k: v for k, v in fields.items() if v is not None})
            current["updated"] = time.time()
            self.set("tasks", key, current)

    def task_get(self, run_id, task_id):
        doc = self.get("tasks", f"{run_id}:{int(task_id):07d}")
        if doc:
            doc.pop("id", None)
        return doc

    def tasks(self, run_id, updated_since=None):
        sql = "SELECT doc FROM c_tasks WHERE json_extract(doc, '$.run_id') = ?"
        args: list[Any] = [run_id]
        if updated_since:
            sql += " AND json_extract(doc, '$.updated') > ?"
            args.append(updated_since)
        with self._lock:
            rows = self.conn.execute(sql + " ORDER BY json_extract(doc, '$.task_id')", args).fetchall()
        return [json.loads(r[0]) for r in rows]


class FirestoreStore(Store):  # pragma: no cover - needs GCP
    def __init__(self, project: str | None, database: str = "(default)"):
        from google.cloud import firestore
        from google.cloud.firestore_v1.base_query import FieldFilter
        self._fs = firestore
        self._filter = FieldFilter
        self.client = firestore.Client(project=project or None, database=database)

    def _c(self, coll):
        return self.client.collection(coll)

    def get(self, coll, doc_id):
        snap = self._c(coll).document(doc_id).get()
        return {**snap.to_dict(), "id": doc_id} if snap.exists else None

    def set(self, coll, doc_id, doc):
        self._c(coll).document(doc_id).set({k: v for k, v in doc.items() if k != "id"})

    def patch(self, coll, doc_id, fields):
        self._c(coll).document(doc_id).set(fields, merge=True)

    def delete(self, coll, doc_id):
        self._c(coll).document(doc_id).delete()

    def query(self, coll, where=None, order_by=None, desc=False, limit=None):
        q = self._c(coll)
        for k, v in (where or {}).items():
            q = q.where(filter=self._filter(k, "==", v))
        if order_by and not where:  # avoid composite indexes; sort in memory otherwise
            q = q.order_by(order_by, direction=self._fs.Query.DESCENDING if desc else self._fs.Query.ASCENDING)
            if limit:
                q = q.limit(limit)
        rows = [{**s.to_dict(), "id": s.id} for s in q.stream()]
        if order_by and where:
            rows.sort(key=lambda r: (r.get(order_by) is None, r.get(order_by)), reverse=desc)
            if limit:
                rows = rows[:limit]
        return rows

    def task_patch(self, run_id, task_id, fields):
        doc = {k: v for k, v in fields.items() if v is not None}
        doc.update({"run_id": run_id, "task_id": int(task_id), "updated": time.time()})
        self._c("runs").document(run_id).collection("tasks").document(f"{int(task_id):07d}").set(doc, merge=True)

    def task_get(self, run_id, task_id):
        snap = self._c("runs").document(run_id).collection("tasks").document(f"{int(task_id):07d}").get()
        return snap.to_dict() if snap.exists else None

    def tasks(self, run_id, updated_since=None):
        q = self._c("runs").document(run_id).collection("tasks")
        if updated_since:
            q = q.where(filter=self._filter("updated", ">", updated_since))
        rows = [s.to_dict() for s in q.stream()]
        rows.sort(key=lambda r: r.get("task_id", 0))
        return rows


def make_store(settings) -> Store:
    if settings.store == "firestore":
        return FirestoreStore(settings.gcp_project, settings.firestore_db)
    return SqliteStore(settings.data_dir / "cockpit.db")
