"""OpenID Connect sign-in (SLUICE_AUTH=oidc), for Keycloak, Microsoft Entra ID, Okta, Google,
university single sign-on and other OIDC providers.

Flow: /auth/login sends the browser to the provider (authorization code flow with PKCE, state and
nonce); /auth/callback exchanges the code at the provider's token endpoint and sets a signed,
HTTP-only session cookie. No session database is needed.

The ID token is received directly from the token endpoint over TLS, so, as OpenID Connect Core
§3.1.3.7 allows, TLS server validation stands in for the token signature. The issuer, audience,
expiry and nonce are all checked.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from urllib.parse import urlencode

import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

SESSION_COOKIE = "sluice_session"
FLOW_COOKIE = "sluice_signin"
FLOW_SECONDS = 600


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(secret: str, payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    mac = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{mac}"


def unsign(secret: str, token: str) -> dict | None:
    """The payload of a token made by sign(), or None if it was altered or has expired."""
    try:
        body, mac = token.split(".")
        good = _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(mac, good):
            return None
        data = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) and data.get("exp", 0) > time.time() else None


def session_from(request: Request, settings) -> dict | None:
    return unsign(settings.session_secret, request.cookies.get(SESSION_COOKIE, ""))


def _safe_next(target: str) -> str:
    """Only redirect back to a path on this site after sign-in (no open redirects)."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


class Provider:
    """The provider's discovery document, fetched once an hour."""

    def __init__(self, issuer: str):
        self.issuer = issuer.rstrip("/")
        self._conf: dict | None = None
        self._at = 0.0
        self._lock = threading.Lock()

    def config(self) -> dict:
        with self._lock:
            if self._conf and time.time() - self._at < 3600:
                return self._conf
            try:
                r = requests.get(f"{self.issuer}/.well-known/openid-configuration", timeout=10)
                r.raise_for_status()
                conf = r.json()
            except Exception as exc:
                raise HTTPException(502, f"Can't reach the sign-in provider: {type(exc).__name__}") from exc
            if conf.get("issuer", "").rstrip("/") != self.issuer:
                raise HTTPException(502, "The sign-in provider's issuer doesn't match SLUICE_OIDC_ISSUER")
            self._conf, self._at = conf, time.time()
            return conf


def _claims(id_token: str) -> dict:
    try:
        return json.loads(_unb64(id_token.split(".")[1]))
    except (IndexError, ValueError) as exc:
        raise HTTPException(400, "The sign-in provider returned an unreadable ID token") from exc


def make_router(settings) -> APIRouter:
    s = settings
    provider = Provider(s.oidc_issuer)
    router = APIRouter()
    https = s.public_url.startswith("https://")
    redirect_uri = f"{s.public_url}/auth/callback"

    @router.get("/auth/login")
    def login(next: str = "/"):  # noqa: A002 - query parameter name
        conf = provider.config()
        state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        params = {"response_type": "code", "client_id": s.oidc_client_id, "redirect_uri": redirect_uri,
                  "scope": s.oidc_scopes, "state": state, "nonce": nonce,
                  "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
                  "code_challenge_method": "S256"}
        resp = RedirectResponse(f"{conf['authorization_endpoint']}?{urlencode(params)}", status_code=302)
        flow = sign(s.session_secret, {"state": state, "nonce": nonce, "verifier": verifier,
                                       "next": _safe_next(next), "exp": time.time() + FLOW_SECONDS})
        resp.set_cookie(FLOW_COOKIE, flow, max_age=FLOW_SECONDS, httponly=True, secure=https,
                        samesite="lax", path="/auth")
        return resp

    @router.get("/auth/callback")
    def callback(request: Request, code: str = "", state: str = "", error: str = "", error_description: str = ""):
        if error:
            raise HTTPException(403, f"Sign-in was refused: {error_description or error}")
        flow = unsign(s.session_secret, request.cookies.get(FLOW_COOKIE, ""))
        if not flow or not code or not hmac.compare_digest(flow.get("state", ""), state):
            raise HTTPException(400, "This sign-in has expired or was started in another browser. Please try again.")
        conf = provider.config()
        data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                "code_verifier": flow["verifier"]}
        methods = conf.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        auth = None
        if s.oidc_client_secret and "client_secret_basic" in methods:
            auth = (s.oidc_client_id, s.oidc_client_secret)
        else:
            data["client_id"] = s.oidc_client_id
            if s.oidc_client_secret:
                data["client_secret"] = s.oidc_client_secret
        try:
            r = requests.post(conf["token_endpoint"], data=data, auth=auth, timeout=15)
        except requests.RequestException as exc:
            raise HTTPException(502, f"Can't reach the sign-in provider: {type(exc).__name__}") from exc
        if r.status_code != 200 or "id_token" not in r.json():
            raise HTTPException(403, "The sign-in provider didn't accept the sign-in. Please try again.")
        claims = _claims(r.json()["id_token"])
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if (claims.get("iss", "").rstrip("/") != provider.issuer or s.oidc_client_id not in auds
                or (len(auds) > 1 and claims.get("azp") != s.oidc_client_id)
                or claims.get("exp", 0) < time.time() - 60
                or not hmac.compare_digest(str(claims.get("nonce", "")), flow["nonce"])):
            raise HTTPException(403, "The sign-in couldn't be verified. Please try again.")
        email = str(claims.get(s.oidc_email_claim) or "").strip().lower()
        if not email or "@" not in email:
            raise HTTPException(403, f"Your account has no e-mail address in the '{s.oidc_email_claim}' claim")
        if claims.get("email_verified") is False:
            raise HTTPException(403, "Your e-mail address isn't verified with the sign-in provider")
        groups = claims.get(s.oidc_groups_claim) or []
        groups = [g for g in (groups if isinstance(groups, list) else [groups])
                  if g in s.oidc_admin_groups or g in s.oidc_operator_groups]  # keep the cookie small
        session = sign(s.session_secret, {"email": email, "groups": groups[:20],
                                          "exp": time.time() + s.session_hours * 3600})
        resp = RedirectResponse(flow.get("next") or "/", status_code=302)
        resp.set_cookie(SESSION_COOKIE, session, max_age=s.session_hours * 3600, httponly=True, secure=https,
                        samesite="lax", path="/")
        resp.delete_cookie(FLOW_COOKIE, path="/auth")
        return resp

    @router.get("/auth/logout")
    def logout():
        resp = HTMLResponse("""<!doctype html><meta charset="utf-8"><title>Signed out · nf-sluice</title>
<link rel="icon" href="/static/img/mark.svg"><body style="font-family:system-ui;max-width:28rem;margin:18vh auto;text-align:center">
<img src="/static/img/mark.svg" width="56" height="56" alt=""><h1>You're signed out</h1>
<p><a href="/auth/login">Sign in again</a></p></body>""")
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    return router


def login_redirect(request: Request) -> RedirectResponse:
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/auth/login?{urlencode({'next': target})}", status_code=302)
