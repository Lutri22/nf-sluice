"""A *tiny* FastAPI-compatible shim on top of Starlette + Pydantic.

Only for running the test-suite in sandboxes where the real `fastapi` package
cannot be installed. It implements exactly the subset nf-cockpit uses:
routers, Depends, Request, pydantic bodies, path/query params, HTTPException.
Production installs use the real FastAPI from requirements.txt.
"""
from __future__ import annotations

import inspect
import json
import typing

from pydantic import BaseModel, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

__all__ = ["FastAPI", "APIRouter", "Depends", "HTTPException", "Request"]


class HTTPException(Exception):
    def __init__(self, status_code: int, detail=None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail if detail is not None else ""


class _Depends:
    def __init__(self, dependency):
        self.dependency = dependency


def Depends(dependency):  # noqa: N802
    return _Depends(dependency)


def _convert(value: str, ann):
    if ann is bool or ann == "bool":
        return value.lower() in ("1", "true", "yes", "on")
    if ann is int:
        return int(value)
    if ann is float:
        return float(value)
    return value


def _jsonable(obj):
    return json.loads(json.dumps(obj, default=lambda o: o.model_dump() if isinstance(o, BaseModel) else str(o)))


async def _call(func, request: Request):
    sig = inspect.signature(func)
    hints = typing.get_type_hints(func)
    kwargs = {}
    for name, p in sig.parameters.items():
        ann = hints.get(name)
        default = p.default
        if isinstance(default, _Depends):
            kwargs[name] = await _call(default.dependency, request)
        elif ann is Request or name == "request":
            kwargs[name] = request
        elif name in request.path_params:
            kwargs[name] = _convert(request.path_params[name], ann)
        elif isinstance(ann, type) and issubclass(ann, BaseModel):
            try:
                kwargs[name] = ann.model_validate(await request.json())
            except ValidationError as exc:
                raise HTTPException(422, {"message": "Invalid request body",
                                          "errors": json.loads(exc.json())}) from exc
        elif ann is dict or (typing.get_origin(ann) is dict):
            kwargs[name] = await request.json()
        else:
            raw = request.query_params.get(name)
            if raw is None:
                if default is inspect.Parameter.empty:
                    raise HTTPException(422, {"message": f"missing query parameter {name}"})
                kwargs[name] = default
            else:
                kwargs[name] = _convert(raw, ann)
    result = func(**kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def _endpoint(func):
    async def endpoint(request: Request):
        try:
            result = await _call(func, request)
        except HTTPException:
            raise
        if isinstance(result, Response):
            return result
        return JSONResponse(_jsonable(result))
    return endpoint


class APIRouter:
    def __init__(self, prefix: str = ""):
        self.prefix = prefix
        self.routes: list[tuple[str, str, typing.Callable]] = []

    def _add(self, method: str, path: str):
        def deco(func):
            self.routes.append((method, self.prefix + path, func))
            return func
        return deco

    def get(self, path, **_):
        return self._add("GET", path)

    def post(self, path, **_):
        return self._add("POST", path)

    def put(self, path, **_):
        return self._add("PUT", path)

    def delete(self, path, **_):
        return self._add("DELETE", path)


class FastAPI(Starlette):
    def __init__(self, title: str = "", version: str = "", lifespan=None, **_):
        super().__init__(lifespan=lifespan)
        self.title, self.version = title, version

    def _add(self, method: str, path: str, func):
        self.router.routes.append(Route(path, _endpoint(func), methods=[method]))

    def get(self, path, **_):
        def deco(func):
            self._add("GET", path, func)
            return func
        return deco

    def post(self, path, **_):
        def deco(func):
            self._add("POST", path, func)
            return func
        return deco

    def include_router(self, router: APIRouter):
        for method, path, func in router.routes:
            self._add(method, path, func)

    def mount(self, path, app, name=None):
        self.router.routes.append(Mount(path, app=app, name=name))

    def exception_handler(self, cls):
        def deco(func):
            self.exception_handlers[cls] = func
            return func
        return deco
