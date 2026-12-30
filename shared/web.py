"""The subset of PromptCatalog's Starlette application used by Memo."""

import json
from functools import partialmethod

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from domain_models import Problem
from thread_utils import to_thread


async def read_json_body(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise Problem("Send application/json", 415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise Problem("Request body must be 1–8192 bytes", 413)
        body.extend(chunk)
    if not body:
        raise Problem("Request body must be 1–8192 bytes", 413)
    try:
        data = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise Problem("Invalid JSON") from None
    if not isinstance(data, dict):
        raise Problem("Send a JSON object")
    return data


class Application(Starlette):
    def __init__(self, *, request_policy=None, routes=()):
        super().__init__(routes=routes)
        self.router.redirect_slashes = False
        self.request_policy = request_policy

    def _route(self, method, path, *, name, status_code=200):
        def register(endpoint):
            async def dispatch(request):
                request.scope["route_name"] = name
                if self.request_policy:
                    await to_thread(self.request_policy, request, name)
                params = dict(request.path_params)
                if method in ("POST", "PUT"):
                    params["data"] = await read_json_body(request)
                result = await to_thread(endpoint, request, **params)
                if isinstance(result, Response):
                    return result
                return JSONResponse(result, status_code=status_code)

            self.router.routes.append(Route(path, dispatch, methods=[method], name=name))
            return endpoint

        return register

    get = partialmethod(_route, "GET")
    post = partialmethod(_route, "POST")
    put = partialmethod(_route, "PUT")
