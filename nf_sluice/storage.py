"""Browse inputs in GCS buckets or on the local disk, behind an allow-list of roots."""
from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass
from pathlib import Path


class StorageError(RuntimeError):
    pass


@dataclass
class Entry:
    name: str
    uri: str
    type: str  # "dir" | "file"
    size: int | None = None
    updated: float | None = None

    def as_dict(self) -> dict:
        return self.__dict__.copy()


def _split_gs(uri: str) -> tuple[str, str]:
    rest = uri[5:]
    bucket, _, prefix = rest.partition("/")
    return bucket, prefix


class Storage:
    def __init__(self, roots: list[str]):
        self.roots = [r.rstrip("/") + ("/" if r.startswith("gs://") else "") for r in roots]
        self._gcs = None

    # -- access control ------------------------------------------------------
    def check(self, uri: str) -> str:
        if not uri:
            raise StorageError("No path given")
        if uri.startswith("gs://"):
            norm = uri
            ok = any(norm.startswith(r) or norm.rstrip("/") + "/" == r for r in self.roots
                     if r.startswith("gs://"))
        else:
            norm = str(Path(uri).expanduser().resolve())
            ok = any(norm == r or norm.startswith(r.rstrip("/") + "/") for r in self.roots
                     if not r.startswith("gs://"))
        if not ok:
            raise StorageError(f"{uri} is outside the configured storage roots")
        return norm

    @property
    def gcs(self):
        if self._gcs is None:
            try:
                from google.cloud import storage
            except ImportError as exc:
                raise StorageError("google-cloud-storage is not installed") from exc
            self._gcs = storage.Client()
        return self._gcs

    # -- listing -------------------------------------------------------------
    def list(self, uri: str, limit: int = 1000) -> dict:
        uri = self.check(uri)
        if uri.startswith("gs://"):
            if not uri.endswith("/") and "/" in uri[5:]:
                uri += "/"
            bucket, prefix = _split_gs(uri)
            it = self.gcs.list_blobs(bucket, prefix=prefix, delimiter="/", max_results=limit)
            files = []
            for blob in it:
                if blob.name == prefix:
                    continue
                files.append(Entry(blob.name[len(prefix):], f"gs://{bucket}/{blob.name}", "file",
                                   blob.size, blob.updated.timestamp() if blob.updated else None))
            dirs = [Entry(p[len(prefix):].rstrip("/"), f"gs://{bucket}/{p}", "dir")
                    for p in sorted(it.prefixes)]
            parent = None
            if prefix:
                up = "/".join(prefix.rstrip("/").split("/")[:-1])
                parent = f"gs://{bucket}/{up + '/' if up else ''}"
        else:
            p = Path(uri)
            if not p.is_dir():
                raise StorageError(f"{uri} is not a directory")
            dirs, files = [], []
            for child in sorted(p.iterdir(), key=lambda c: c.name.lower())[:limit]:
                if child.name.startswith("."):
                    continue
                if child.is_dir():
                    dirs.append(Entry(child.name, str(child), "dir"))
                else:
                    st = child.stat()
                    files.append(Entry(child.name, str(child), "file", st.st_size, st.st_mtime))
            parent = str(p.parent) if p.parent != p else None
        if parent:
            try:
                self.check(parent)
            except StorageError:
                parent = None
        return {"uri": uri, "parent": parent,
                "entries": [e.as_dict() for e in dirs + files]}

    def walk(self, uri: str, pattern: str = "*", limit: int = 20000) -> list[Entry]:
        """All files below uri whose basename matches pattern."""
        uri = self.check(uri)
        out: list[Entry] = []
        if uri.startswith("gs://"):
            bucket, prefix = _split_gs(uri if uri.endswith("/") else uri + "/")
            for blob in self.gcs.list_blobs(bucket, prefix=prefix, max_results=limit):
                base = blob.name.rsplit("/", 1)[-1]
                if base and fnmatch.fnmatch(base, pattern):
                    out.append(Entry(base, f"gs://{bucket}/{blob.name}", "file", blob.size,
                                     blob.updated.timestamp() if blob.updated else None))
        else:
            for root, _dirs, names in os.walk(uri):
                for n in sorted(names):
                    if fnmatch.fnmatch(n, pattern):
                        fp = Path(root) / n
                        st = fp.stat()
                        out.append(Entry(n, str(fp), "file", st.st_size, st.st_mtime))
                        if len(out) >= limit:
                            return out
        return out

    def write_text(self, uri: str, text: str) -> str:
        if uri.startswith("gs://"):
            bucket, name = _split_gs(uri)
            self.gcs.bucket(bucket).blob(name).upload_from_string(text, content_type="text/csv")
        else:
            Path(uri).parent.mkdir(parents=True, exist_ok=True)
            Path(uri).write_text(text)
        return uri

    def read_text(self, uri: str, max_bytes: int = 200_000) -> str:
        uri = self.check(uri)
        if uri.startswith("gs://"):
            bucket, name = _split_gs(uri)
            data = self.gcs.bucket(bucket).blob(name).download_as_bytes(start=0, end=max_bytes - 1)
            return data.decode(errors="replace")
        with open(uri, "rb") as fh:
            return fh.read(max_bytes).decode(errors="replace")

    def read_bytes(self, uri: str, max_bytes: int) -> tuple[bytes, int]:
        """A whole file (for previews and downloads), refused if it's larger than max_bytes."""
        uri = self.check(uri)
        if uri.startswith("gs://"):
            bucket, name = _split_gs(uri)
            blob = self.gcs.bucket(bucket).get_blob(name)
            if blob is None:
                raise StorageError(f"{uri} doesn't exist")
            if (blob.size or 0) > max_bytes:
                raise StorageError(f"File is {blob.size / 1e6:.0f} MB; files over {max_bytes / 1e6:.0f} MB "
                                   "can't be opened here")
            return blob.download_as_bytes(), blob.size or 0
        p = Path(uri)
        if not p.is_file():
            raise StorageError(f"{uri} doesn't exist")
        size = p.stat().st_size
        if size > max_bytes:
            raise StorageError(f"File is {size / 1e6:.0f} MB; files over {max_bytes / 1e6:.0f} MB can't be opened here")
        return p.read_bytes(), size

    # -- existence checks (used by pre-run validation) -------------------------------
    def exists(self, uri: str) -> bool | None:
        """True/False if we can tell, None if the path is outside the storage roots
        or the backend is unavailable."""
        try:
            uri = self.check(uri)
        except StorageError:
            return None
        if uri.startswith("gs://"):
            bucket, name = _split_gs(uri)
            try:
                b = self.gcs.bucket(bucket)
                if name and not name.endswith("/") and b.blob(name).exists():
                    return True
                prefix = name.rstrip("/") + "/" if name else ""
                return any(True for _ in self.gcs.list_blobs(bucket, prefix=prefix, max_results=1))
            except StorageError:
                return None
            except Exception:
                return False
        return Path(uri).exists()

    def is_nonempty_dir(self, uri: str) -> bool | None:
        try:
            uri = self.check(uri)
        except StorageError:
            return None
        if uri.startswith("gs://"):
            bucket, name = _split_gs(uri)
            prefix = name.rstrip("/") + "/" if name else ""
            try:
                return any(True for _ in self.gcs.list_blobs(bucket, prefix=prefix, max_results=1))
            except Exception:
                return None
        p = Path(uri)
        return p.is_dir() and any(p.iterdir())
