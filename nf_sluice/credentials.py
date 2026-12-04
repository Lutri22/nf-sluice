"""Git credentials for private pipeline repositories: one token per repository, group or server.

Configure a list in SLUICE_GIT_CREDENTIALS (JSON) or a JSON file named by SLUICE_GIT_CREDENTIALS_FILE:

    [{"name": "rnaseq",   "prefix": "https://gitlab.example.com/genomics/rnaseq",  "secret": "git-rnaseq"},
     {"name": "genomics", "prefix": "https://gitlab.example.com/genomics/",        "secret": "git-genomics"},
     {"name": "chip",     "prefix": "https://github.com/example-bio/chipseq",       "token_env": "CHIP_TOKEN"}]

Each pipeline uses the credential whose prefix matches its repository URL most specifically
(whole path segments only), so a project token can sit next to a group token. Fields:

    prefix     repository, group or server URL (required)
    secret     Secret Manager secret holding the token (required in cloud mode)
    token_env  environment variable holding the token (local / VM use)
    platform   github | gitlab | bitbucket | bitbucketserver | gitea | azurerepos (guessed from the host)
    user       user name sent with the token (sensible default per platform)
    name       label shown in logs and errors (defaults to the prefix)

Tokens are never stored by nf-sluice, never sent to the browser, and each run's head job only
receives the token for its own repository.
"""
from __future__ import annotations

import base64
import json
import os
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from .scm import ScmConfigError, provider

CACHE_SECONDS = 300


class CredentialError(RuntimeError):
    pass


def normalize_url(url: str) -> str:
    """Comparable form of a repository URL: no trailing slash or .git, lower-case scheme and host."""
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return url.rstrip("/")
    path = parts.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    return f"{parts.scheme.lower()}://{host.lower()}{path}"


@dataclass(frozen=True)
class Credential:
    name: str
    prefix: str
    platform: str
    user: str
    secret: str = ""
    token_env: str = ""

    @property
    def server(self) -> str:
        p = urlsplit(self.prefix)
        return f"{p.scheme}://{p.netloc}"

    def matches(self, url: str) -> bool:
        u, pre = normalize_url(url), self.prefix
        return u == pre or u.startswith(pre + "/")

    def provider(self) -> dict:
        """Nextflow SCM provider for this credential (Nextflow matches providers by server)."""
        return {**provider(self.server, self.platform, self.user), "credential": self.name}


def parse(raw: str, *, legacy: dict, cloud: bool) -> list[Credential]:
    """Credentials from JSON text, plus the single-server settings (SLUICE_GIT_SERVER + token)."""
    entries: list[dict] = []
    if raw.strip():
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise CredentialError(f"SLUICE_GIT_CREDENTIALS is not valid JSON: {exc}") from exc
        if not isinstance(data, list) or not all(isinstance(e, dict) for e in data):
            raise CredentialError("SLUICE_GIT_CREDENTIALS must be a JSON list of objects")
        entries += data
    if legacy.get("secret") or legacy.get("token_env"):
        entries.append({"name": "default", "prefix": legacy["server"] or "https://github.com",
                        "platform": legacy.get("platform", ""), "user": legacy.get("user", ""),
                        "secret": legacy.get("secret", ""), "token_env": legacy.get("token_env", "")})
    creds, seen = [], set()
    for i, e in enumerate(entries, 1):
        unknown = set(e) - {"name", "prefix", "server", "secret", "token_env", "platform", "user"}
        if unknown:
            raise CredentialError(f"Git credential {i}: unknown field(s) {', '.join(sorted(unknown))}"
                                  " (tokens go in Secret Manager or an environment variable, not here)")
        prefix = normalize_url(e.get("prefix") or e.get("server") or "")
        label = e.get("name") or prefix
        if not urlsplit(prefix).hostname:
            raise CredentialError(f"Git credential {label!r}: prefix must be a URL such as "
                                  "https://gitlab.example.com/group/project")
        try:
            prov = provider(f"{urlsplit(prefix).scheme}://{urlsplit(prefix).netloc}",
                            e.get("platform", ""), e.get("user", ""))
        except ScmConfigError as exc:
            raise CredentialError(f"Git credential {label!r}: {exc}") from exc
        secret, token_env = (e.get("secret") or "").strip(), (e.get("token_env") or "").strip()
        if not secret and not token_env:
            raise CredentialError(f"Git credential {label!r} needs a secret (Secret Manager) or token_env")
        if cloud and not secret:
            raise CredentialError(f"Git credential {label!r}: in cloud mode the token must be in Secret Manager "
                                  "(set secret), so it is never written into a Batch job definition")
        if prefix in seen:
            raise CredentialError(f"Two Git credentials have the prefix {prefix}")
        seen.add(prefix)
        creds.append(Credential(label, prefix, prov["platform"], prov["user"], secret, token_env))
    return creds


class Credentials:
    """Looks up the credential for a repository and fetches its token when needed."""

    def __init__(self, creds: list[Credential], project: str = "", fetch=None):
        self.creds = sorted(creds, key=lambda c: len(c.prefix), reverse=True)  # most specific first
        self.project = project
        self._fetch = fetch or self._fetch_secret
        self._cache: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._session = None

    def __repr__(self) -> str:  # names and prefixes only, never tokens
        return f"Credentials({[c.name for c in self.creds]})"

    def for_repo(self, url: str) -> Credential | None:
        return next((c for c in self.creds if c.matches(url)), None)

    def secret_resource(self, cred: Credential) -> str:
        s = cred.secret
        if s.startswith("projects/"):
            return s if "/versions/" in s else f"{s}/versions/latest"
        return f"projects/{self.project}/secrets/{s}/versions/latest"

    def token(self, cred: Credential) -> str:
        if cred.token_env and os.environ.get(cred.token_env):
            return os.environ[cred.token_env].strip()
        if not cred.secret:
            raise CredentialError(f"Git credential {cred.name!r}: ${cred.token_env} is not set")
        with self._lock:
            hit = self._cache.get(cred.name)
            if hit and time.time() - hit[1] < CACHE_SECONDS:
                return hit[0]
        tok = self._fetch(self.secret_resource(cred)).strip()
        with self._lock:
            self._cache[cred.name] = (tok, time.time())
        return tok

    def git_env(self, url: str) -> dict[str, str]:
        """Environment that lets `git` authenticate to exactly this repository, or {} if public."""
        cred = self.for_repo(url)
        if cred is None:
            return {}
        tok = self.token(cred)
        header = "Authorization: Basic " + base64.b64encode(f"{cred.user}:{tok}".encode()).decode()
        # Scoped to this repository's URL (and its .git form, in case the server redirects):
        # git only sends the header for requests below it, never to other repositories or hosts.
        base = url.strip().rstrip("/")
        base = base[:-4] if base.endswith(".git") else base
        scopes = [base, base + ".git"]
        env = {"GIT_CONFIG_COUNT": str(len(scopes))}
        for i, scope in enumerate(scopes):
            env[f"GIT_CONFIG_KEY_{i}"] = f"http.{scope}/.extraHeader"
            env[f"GIT_CONFIG_VALUE_{i}"] = header
        return env

    def _fetch_secret(self, resource: str) -> str:  # pragma: no cover - needs GCP
        try:
            if self._session is None:
                import google.auth
                from google.auth.transport.requests import AuthorizedSession
                creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                self._session = AuthorizedSession(creds)
            r = self._session.get(f"https://secretmanager.googleapis.com/v1/{resource}:access", timeout=20)
        except Exception as exc:
            raise CredentialError(f"Could not read {resource}: {type(exc).__name__}") from exc
        if r.status_code != 200:
            raise CredentialError(f"Could not read {resource}: HTTP {r.status_code} "
                                  "(does the app's service account have Secret Accessor on it?)")
        return base64.b64decode(r.json()["payload"]["data"]).decode()
