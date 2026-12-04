"""Git hosting platforms and Nextflow's SCM file (GitHub, GitLab, Bitbucket, Gitea, Azure Repos).

Which token goes with which repository is decided in credentials.py. This module only knows
how each platform expects a token to be presented, and writes the ~/.nextflow/scm file a head
job hands to Nextflow. It uses the standard library only, because the head-job image ships it
next to headjob.py.
"""
from __future__ import annotations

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
        raise ScmConfigError(f"SLUICE_GIT_SERVER must be a URL such as https://gitlab.example.org, not {server!r}")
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
