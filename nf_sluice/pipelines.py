"""Pipeline registry helpers: talk to Git to list revisions and read
``nextflow_schema.json`` / ``nextflow.config`` for a given revision."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path

from .store import Store


class GitError(RuntimeError):
    pass


# Set once at start-up (credentials.Credentials.git_env): returns the environment that lets
# git authenticate to one repository URL, or {} for public repositories.
_git_auth = None


def configure_git_auth(resolver) -> None:
    global _git_auth
    _git_auth = resolver


def _auth_env(url: str | None) -> dict[str, str]:
    if not url or _git_auth is None:
        return {}
    try:
        return _git_auth(url)
    except Exception as exc:  # e.g. the secret can't be read: say so, without any token
        raise GitError(f"Could not get Git credentials for {url}: {exc}") from exc


def check_repo(repo: str) -> None:
    """Refuse repository URLs that carry credentials: they would be stored, logged and shown to
    everyone who can see the pipeline. Tokens belong in a Git credential instead."""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(repo.strip())
    except ValueError as exc:
        raise GitError(f"Not a valid repository: {exc}") from exc
    if parts.username or parts.password or "@" in parts.netloc:
        raise GitError("Don't put a user name or token in the repository URL. Use the plain URL and "
                       "configure a Git credential for it (SLUICE_GIT_CREDENTIALS).")


def repo_url(repo: str) -> str:
    """'nf-core/rnaseq' -> 'https://github.com/nf-core/rnaseq'; URLs/paths pass through."""
    repo = repo.strip()
    if re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return f"https://github.com/{repo}"
    return repo


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "pipeline"


async def _git(*args: str, cwd: Path | None = None, timeout: float = 90, auth_url: str | None = None) -> str:
    auth = await asyncio.to_thread(_auth_env, auth_url)  # may read Secret Manager
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/local/bin:/usr/bin:/bin",
             "HOME": str(Path.home()), **auth},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise GitError(f"git {' '.join(args[:2])} timed out") from exc
    if proc.returncode != 0:
        raise GitError(err.decode(errors="replace").strip() or f"git {args[0]} failed")
    return out.decode(errors="replace")


async def list_revisions(repo: str) -> dict:
    """Return tags (newest first, semver-aware) and branches for a repo."""
    url = repo_url(repo)
    out = await _git("ls-remote", "--tags", "--heads", url, auth_url=url)
    tags, branches = [], []
    for line in out.splitlines():
        try:
            sha, ref = line.split("\t", 1)
        except ValueError:
            continue
        if ref.endswith("^{}"):
            continue
        if ref.startswith("refs/tags/"):
            tags.append({"name": ref[10:], "sha": sha[:12]})
        elif ref.startswith("refs/heads/"):
            branches.append({"name": ref[11:], "sha": sha[:12]})

    def version_key(t: dict):
        parts = re.findall(r"\d+", t["name"])
        return [int(p) for p in parts] or [-1]

    tags.sort(key=version_key, reverse=True)
    branches.sort(key=lambda b: (b["name"] not in ("main", "master", "dev"), b["name"]))
    return {"tags": tags, "branches": branches}


async def _checkout(repos_dir: Path, repo: str, revision: str) -> Path:
    dest = repos_dir / slug(repo) / slug(revision or "default")
    if (dest / ".git").exists() and revision and not re.fullmatch(r"(main|master|dev|develop)", revision):
        return dest  # tags are immutable enough to cache
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    args = ["clone", "--depth", "1", "--quiet"]
    if revision:
        args += ["--branch", revision]
    url = repo_url(repo)
    try:
        await _git(*args, url, str(dest), timeout=180, auth_url=url)
    except GitError:
        if not revision:
            raise
        # revision may be a commit SHA: full clone then checkout
        if dest.exists():
            shutil.rmtree(dest)
        await _git("clone", "--quiet", url, str(dest), timeout=600, auth_url=url)
        await _git("checkout", "--quiet", revision, cwd=dest)
    return dest


def parse_profiles(config_text: str) -> list[str]:
    """Pull the top-level profile names out of a nextflow.config."""
    text = re.sub(r"/\*.*?\*/", "", config_text, flags=re.S)
    text = re.sub(r"(?m)//.*$", "", text)
    m = re.search(r"(?m)^\s*profiles\s*\{", text)
    if not m:
        return []
    i, depth, names, token_start = m.end(), 1, [], m.end()
    while i < len(text) and depth:
        c = text[i]
        if c == "{":
            if depth == 1:
                head = text[token_start:i].strip().split()
                if head:
                    names.append(head[-1].strip("'\""))
            depth += 1
        elif c == "}":
            depth -= 1
            token_start = i + 1
        elif c == "\n" and depth == 1:
            token_start = i + 1
        i += 1
    return [n for n in names if re.fullmatch(r"[\w.-]+", n)]


def cache_key(pipeline_id: str, revision: str) -> str:
    return f"{pipeline_id}@{slug(revision or 'default')}"


async def fetch_metadata(store: Store, repos_dir: Path, pipeline: dict, revision: str,
                         *, refresh: bool = False) -> dict:
    """Schema + profiles for a pipeline revision, cached in the store."""
    rev = revision or pipeline.get("default_revision") or ""
    key = cache_key(pipeline["id"], rev)
    cached = store.get("meta_cache", key)
    if cached and cached.get("meta_json") and not refresh and time.time() - cached["fetched_at"] < 3600 * 24:
        return json.loads(cached["meta_json"])
    checkout = await _checkout(repos_dir, pipeline["repo"], rev)
    meta: dict = {"schema": None, "profiles": [], "manifest": {}, "revision": rev}
    schema_file = checkout / "nextflow_schema.json"
    if schema_file.is_file():
        try:
            meta["schema"] = json.loads(schema_file.read_text())
        except json.JSONDecodeError as exc:
            meta["schema_error"] = f"nextflow_schema.json is not valid JSON: {exc}"
    # samplesheet schemas referenced by input params ("schema": "assets/schema_input.json")
    meta["input_schemas"] = {}
    if meta.get("schema"):
        groups = list((meta["schema"].get("$defs") or meta["schema"].get("definitions") or {}).values())
        groups.append(meta["schema"])
        for group in groups:
            for pname, spec in (group.get("properties") or {}).items():
                ref = spec.get("schema") if isinstance(spec, dict) else None
                if not isinstance(ref, str):
                    continue
                target = (checkout / ref).resolve()
                if checkout.resolve() in target.parents and target.is_file():
                    try:
                        meta["input_schemas"][pname] = json.loads(target.read_text())
                    except json.JSONDecodeError:
                        pass
    config_file = checkout / "nextflow.config"
    if config_file.is_file():
        cfg = config_file.read_text(errors="replace")
        meta["profiles"] = parse_profiles(cfg)
        for key in ("name", "description", "version", "nextflowVersion", "homePage"):
            mm = re.search(rf"(?m)^\s*{key}\s*=\s*['\"]([^'\"]*)['\"]", cfg)
            if mm:
                meta["manifest"][key] = mm.group(1)
    for name in ("README.md", "readme.md"):
        if (checkout / name).is_file():
            meta["readme"] = (checkout / name).read_text(errors="replace")[:20000]
            break
    # Firestore caps documents at 1 MiB; schemas are far smaller, READMEs can be big.
    # Stored as a JSON string: schema keys like "$defs" are awkward as Firestore field names.
    if len(json.dumps(meta)) > 900_000:
        meta.pop("readme", None)
    store.patch("meta_cache", key, {"meta_json": json.dumps(meta), "fetched_at": time.time()})
    return meta


def validate_params(schema: dict | None, params: dict) -> list[str]:
    """Light server-side validation: required fields, types, enums, patterns."""
    if not schema:
        return []
    errors: list[str] = []
    groups = list((schema.get("$defs") or schema.get("definitions") or {}).values())
    groups.append(schema)
    for group in groups:
        props = group.get("properties") or {}
        for name in group.get("required") or []:
            if params.get(name) in (None, ""):
                errors.append(f"--{name} is required")
        for name, spec in props.items():
            if name not in params or params[name] in (None, ""):
                continue
            value = params[name]
            t = spec.get("type")
            if t == "integer" and not (isinstance(value, int) and not isinstance(value, bool)):
                errors.append(f"--{name} must be an integer")
            elif t == "number" and not isinstance(value, (int, float)):
                errors.append(f"--{name} must be a number")
            elif t == "boolean" and not isinstance(value, bool):
                errors.append(f"--{name} must be true/false")
            if "enum" in spec and value not in spec["enum"]:
                errors.append(f"--{name} must be one of {', '.join(map(str, spec['enum']))}")
            if t == "string" and spec.get("pattern") and isinstance(value, str):
                if not re.search(spec["pattern"], value):
                    errors.append(f"--{name} does not match {spec['pattern']}")
    return errors
