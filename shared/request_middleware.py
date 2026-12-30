"""Common request policy, safe errors and final-response logging."""

import sqlite3

from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from app_config import get_config
from app_logging import logger
from domain_models import Problem
from ip_blacklist import check_client
from memo.auth import Auth
from notifications import get_access_log, get_request_log_context
from shared_deps import security
from storage import get_store
from thread_utils import to_thread

LOCAL_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)


def prepare_request(request):
    settings = request.state.settings = request.app.state.settings
    request.state.site = {**settings["site"], "mode": settings["app_stage"]}
    request.state.store = get_store()
    request.state.auth = Auth(request.state.store, settings)
    gateway = "gateway_request_id" in request.scope
    check_client(request, settings)
    if not gateway and request.headers.get("host") not in settings["allowed_hosts"].split(","):
        raise Problem("Unrecognized host. Use localhost or 127.0.0.1", 403)


def check_write(request):
    if request.headers.get("X-Memo-Request") != "1":
        raise Problem("Missing X-Memo-Request header", 403)
    origin = request.headers.get("Origin")
    expected = request.state.settings["allowed_origin"] or "http://" + request.headers.get("host", "")
    if origin and origin != expected:
        raise Problem("Cross-origin writes are not allowed", 403)


def problem_response(request, error):
    path = request.scope["path"]
    if error.status in (403, 429):
        action = "rate_limited" if error.status == 429 else "access_denied"
        security(request, action, getattr(request.state, "cur_user", None))
    if path in ("/api/auth/login", "/api/auth/confirm", "/api/auth/register",
                "/api/auth/google/register", "/api/auth/password/reset"):
        security(request, "authentication_failed")
    elif error.status == 401 and request.headers.get("Authorization"):
        security(request, "invalid_token")
    return JSONResponse({"error": str(error)}, status_code=error.status)


async def route_error(request, exc):
    return await to_thread(problem_response, request, Problem("Not found", 404))


def log_response(request, status):
    context = get_request_log_context(request, status)
    if hasattr(request.state, "error_type"):
        context["error_type"] = request.state.error_type
    logger.log(*get_access_log(request, status, context=context), extra={"context": context, "http_status": status})


class RequestMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        started = False

        async def send_response(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
                headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                if "gateway_request_id" not in scope:
                    headers["Content-Security-Policy"] = LOCAL_CSP
                if message["status"] == 429:
                    headers["Retry-After"] = "60"
                await to_thread(log_response, request, message["status"])
            await send(message)

        try:
            await to_thread(prepare_request, request)
            return await self.app(scope, receive, send_response)
        except Problem as error:
            response = await to_thread(problem_response, request, error)
        except Exception as error:
            if started:
                raise
            # Never pass provider messages, URLs or request bodies to the ASGI server.
            request.state.error_type = type(error).__name__
            message = ("Storage is busy. Please retry shortly" if isinstance(error, sqlite3.OperationalError)
                       else "The service is temporarily unavailable. Please retry")
            response = JSONResponse({"error": message}, status_code=503)
        await response(scope, receive, send_response)


def register_request_middleware(app):
    app.state.settings = get_config()
    app.add_exception_handler(HTTPException, route_error)
    app.add_middleware(RequestMiddleware)
