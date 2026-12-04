"""nf-sluice application factory.

    uvicorn nf_sluice.main:app --host 127.0.0.1 --port 8080
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .automation import Automation
from .credentials import Credentials
from .engine import Engine
from .executors import make_executor
from .pipelines import configure_git_auth
from .security import LOCAL_HOSTS, RequestGuard
from .settings import Settings, load_settings
from .storage import Storage
from .store import Store, make_store

log = logging.getLogger("nf_sluice")
STATIC = Path(__file__).with_name("static")


@dataclass
class Context:
    settings: Settings
    store: Store
    executor: object
    engine: Engine
    storage: Storage
    automation: Automation
    credentials: Credentials


def build_context(settings: Settings | None = None, store: Store | None = None,
                  credentials: Credentials | None = None) -> Context:
    s = settings or load_settings()
    st = store or make_store(s)
    creds = credentials or Credentials(s.git_credentials, s.gcp_project)
    ex = make_executor(s, creds)
    eng = Engine(s, st, ex, creds)
    configure_git_auth(creds.git_env)  # private pipeline repositories (see credentials.py)
    storage = Storage(s.storage_roots + ([s.staging_uri] if s.staging_uri else []))
    return Context(s, st, ex, eng, storage, Automation(eng, storage), creds)


async def _heartbeat(ctx: Context) -> None:
    """Local mode: run schedules, triggers, dispatch and reconcile in-process.
    (Cloud mode uses Cloud Scheduler → POST /internal/tick instead.)"""
    while True:
        try:
            await asyncio.to_thread(ctx.automation.tick)
        except Exception:  # never let the loop die
            log.exception("tick failed")
        await asyncio.sleep(ctx.settings.tick_seconds)


def create_app(ctx: Context | None = None, *, heartbeat: bool | None = None) -> FastAPI:
    ctx = ctx or build_context()
    s = ctx.settings

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = None
        if heartbeat if heartbeat is not None else not s.is_cloud:
            task = asyncio.create_task(_heartbeat(ctx))
        yield
        if task:
            task.cancel()

    app = FastAPI(title="nf-sluice", version=__version__, lifespan=lifespan)
    app.state.ctx = ctx
    # Without sign-in, only answer requests addressed to localhost (DNS rebinding);
    # in every mode, refuse cross-origin writes (CSRF). See security.py.
    app.add_middleware(RequestGuard, allowed_hosts=[*LOCAL_HOSTS, *s.allowed_hosts] if s.auth == "none" else None)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        detail = exc.detail
        body = detail if isinstance(detail, dict) else {"message": str(detail)}
        return JSONResponse(body, status_code=exc.status_code)

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "mode": s.mode, "role": s.role}

    if s.role in ("all", "ingest"):
        from .api.internal import router as internal_router
        app.include_router(internal_router)

    if s.role in ("all", "ui"):
        from .api.extras import router as extras_router
        from .api.public import router as public_router
        from .api.insights import router as insights_router
        app.include_router(public_router)
        app.include_router(extras_router)
        app.include_router(insights_router)
        app.mount("/static", StaticFiles(directory=STATIC), name="static")
        if s.auth == "oidc":
            from .oidc import make_router
            app.include_router(make_router(s))

        @app.get("/")
        def index(request: Request):
            if s.auth == "oidc":
                from .oidc import login_redirect, session_from
                if not session_from(request, s):
                    return login_redirect(request)
            return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _lazy_app():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()


def __getattr__(name):  # `uvicorn nf_sluice.main:app` builds the app on first access
    if name == "app":
        globals()["app"] = _lazy_app()
        return globals()["app"]
    raise AttributeError(name)
