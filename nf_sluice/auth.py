"""Authentication and role checks.

Modes
-----
none : single-user local mode, everyone is an admin (bind to 127.0.0.1!).
iap  : the app sits behind Google Identity-Aware Proxy. Every request carries a
       signed JWT in ``x-goog-iap-jwt-assertion`` which we verify against
       Google's public keys and the configured audience.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from fastapi import HTTPException, Request

ROLES = ("viewer", "operator", "admin")
IAP_CERTS = "https://www.gstatic.com/iap/verify/public_key"


@dataclass
class User:
    email: str
    role: str

    def can(self, needed: str) -> bool:
        return ROLES.index(self.role) >= ROLES.index(needed)


def _verify_iap(token: str, audience: str) -> str:
    try:
        from google.auth.transport import requests as g_requests
        from google.oauth2 import id_token
    except ImportError as exc:  # pragma: no cover - deployment problem
        raise HTTPException(500, "google-auth is required for IAP mode") from exc
    try:
        claims = id_token.verify_token(token, g_requests.Request(), audience=audience,
                                       certs_url=IAP_CERTS)
    except Exception as exc:
        raise HTTPException(401, f"Invalid IAP token: {exc}") from exc
    email = claims.get("email")
    if not email:
        raise HTTPException(401, "IAP token has no email claim")
    return email.lower()


def resolve_user(request: Request) -> User:
    ctx = request.app.state.ctx
    s = ctx.settings
    if s.auth == "none":
        return User("local@localhost", "admin")
    groups: list[str] = []
    if s.auth == "iap":
        token = request.headers.get("x-goog-iap-jwt-assertion")
        if not token:
            raise HTTPException(401, "Missing IAP assertion; is the app behind IAP?")
        if not s.iap_audience:  # load_settings refuses to start without one; never verify without it
            raise HTTPException(500, "SLUICE_IAP_AUDIENCE is not set")
        email = _verify_iap(token, s.iap_audience)
    elif s.auth == "oidc":
        from .oidc import session_from
        session = session_from(request, s)
        if not session:
            raise HTTPException(401, "Please sign in")
        email, groups = session["email"], session.get("groups") or []
    else:
        raise HTTPException(500, f"Unknown auth mode {s.auth!r}")
    if s.allowed_domains and email.split("@")[-1] not in s.allowed_domains:
        raise HTTPException(403, "Your domain is not allowed")
    return _user_record(ctx, email, groups)


def _user_record(ctx, email: str, groups: list[str]) -> User:
    """Create or refresh the user's record and work out their role.

    Admins listed in SLUICE_ADMINS, or members of an admin group, are always admins. Members of an
    operator group are at least operators. Otherwise the role an admin set (or the default) applies.
    """
    s, store = ctx.settings, ctx.store
    row = store.get("users", email)
    now = time.time()
    floor = "admin" if (email in s.admins or set(groups) & set(s.oidc_admin_groups)) else \
        "operator" if set(groups) & set(s.oidc_operator_groups) else None
    if row is None:
        role = floor or s.default_role
        store.set("users", email, {"email": email, "role": role, "created_at": now, "last_seen": now})
        store.audit(email, "user.first_login", email, {"role": role})
    else:
        role = row.get("role", s.default_role)
        if not row.get("last_seen") or now - row["last_seen"] > 300:
            store.patch("users", email, {"last_seen": now})
    if floor and ROLES.index(floor) > ROLES.index(role):
        role = floor
    return User(email, role)


def current_user(request: Request) -> User:
    return resolve_user(request)


def require(role: str):
    def dependency(request: Request) -> User:
        user = resolve_user(request)
        if not user.can(role):
            raise HTTPException(403, f"This action needs the {role} role")
        return user
    return dependency


def internal_only(request: Request) -> None:
    """Guard for machine-to-machine endpoints (weblog, tick, bucket events).

    Cloud mode: these routes only exist on the *ingest* Cloud Run service, which
    is deployed with --no-allow-unauthenticated, so Cloud Run IAM has already
    checked the caller's Google identity. Local mode: loopback callers only.
    """
    s = request.app.state.ctx.settings
    if s.is_cloud:
        if s.role not in ("ingest", "all"):
            raise HTTPException(404)
        return
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        raise HTTPException(403, "internal endpoint")
