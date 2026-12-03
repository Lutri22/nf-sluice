"""Credentials for private pipeline repositories (GitHub, GitLab, Bitbucket, Gitea, Azure Repos).

One Git server per deployment carries a token:

    SLUICE_GIT_SERVER     https://gitlab.acme.org   (default https://github.com)
    SLUICE_GIT_PLATFORM   gitlab | github | bitbucket | bitbucketserver | gitea | azurerepos
                          (guessed from the server name when it contains github/gitlab/bitbucket)
    SLUICE_GIT_USER       user name sent with the token (a sensible default per platform)
    SLUICE_SCM_TOKEN      the token itself, for the app (from Secret Manager on Cloud Run)
    SLUICE_SCM_SECRET     Secret Manager secret the head jobs read the same token from

The app uses the token to list revisions and read nextflow_schema.json; head jobs use it
for `nextflow pull/run`. Public repositories on any server keep working without it.
"""
from __future__ import annotations

import base64
from urllib.parse import urlsplit

PLATFORMS = ("github", "gitlab", "bitbucket", "bitbucketserver", "gitea", "azurerepos")
# what each platform expects as the user name next to a token over HTTPS
DEFAULT_USERS = {"github": "x-access-token", "gitlab": "oauth2", "bitbucket": "x-token-auth"}
# Nextflow's built-in provider names for the public SaaS hosts
SAAS = {"https://github.com": "github", "https://gitlab.com": "gitlab", "https://bitbucket.org": "bitbucket"}


class ScmConfigError(ValueError):
    pass


def provider(server: str, platform: str = "", user: str = "") -> dict:
    """Normalise the Git server settings into {server, platform, user, name}."""
    server = (server or "https://github.com").strip().rstrip("/")
    parts = urlsplit(server)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ScmConfigError(f"SLUICE_GIT_SERVER must be a URL such as https://gitlab.acme.org, not {server!r}")
    platform = (platform or "").strip().lower()
    if not platform:
        host = parts.hostname
        platform = next((p for p in ("github", "gitlab", "bitbucket") if p in host), "")
        if not platform:
            raise ScmConfigError(f"Set SLUICE_GIT_PLATFORM for {server} (one of {', '.join(PLATFORMS)})")
    if platform not in PLATFORMS:
        raise ScmConfigError(f"SLUICE_GIT_PLATFORM must be one of {', '.join(PLATFORMS)}, not {platform!r}")
    user = (user or DEFAULT_USERS.get(platform, "")).strip()
    if not user:
        raise ScmConfigError(f"Set SLUICE_GIT_USER: {platform} needs a user name to go with the token")
    return {"server": server, "platform": platform, "user": user, "name": SAAS.get(server, "sluicegit")}


def git_env(prov: dict, token: str) -> dict[str, str]:
    """Environment that makes `git` send the token to this server only.

    Uses GIT_CONFIG_COUNT (git >= 2.31) so the token never appears on a command line,
    and scopes the header to the server URL so other hosts (e.g. public GitHub) never see it.
    """
    if not token:
        return {}
    basic = base64.b64encode(f"{prov['user']}:{token}".encode()).decode()
    return {"GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.{prov['server']}/.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}"}


def _groovy(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def nextflow_scm_file(prov: dict, token: str) -> str:
    """Contents of ~/.nextflow/scm for the head job (see Nextflow's Git documentation)."""
    lines = ["providers {", f"  {prov['name']} {{"]
    if prov["name"] == "sluicegit":  # private server: Nextflow needs to know where and what it is
        lines += [f"    server = {_groovy(prov['server'])}", f"    platform = {_groovy(prov['platform'])}"]
    lines += [f"    user = {_groovy(prov['user'])}", f"    password = {_groovy(token)}"]
    if prov["platform"] in ("gitlab", "bitbucket", "bitbucketserver"):
        lines.append(f"    token = {_groovy(token)}")  # GitLab servers' API and Bitbucket use `token`
    lines += ["  }", "}", ""]
    return "\n".join(lines)
