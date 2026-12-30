"""Account and audit dependencies common to the web and API applications."""

from starlette.requests import Request

from app_logging import logger
from domain_models import Problem
from memo import audit
from notifications import get_request_log_context


def session_token(request: Request):
    authorization = request.headers.get("Authorization")
    if authorization:
        if not authorization.startswith("Bearer "):
            raise Problem("Use a Bearer token", 401)
        return authorization[7:]
    return request.cookies.get("memo_session")


def get_opt_cur_user(request: Request):
    if not hasattr(request.state, "cur_user"):
        user = request.state.auth.authenticate(session_token(request))
        if request.headers.get("Authorization") and not user:
            raise Problem("Invalid or expired access token", 401)
        request.state.cur_user = user
    return request.state.cur_user


def get_cur_user(request: Request):
    user = get_opt_cur_user(request)
    if not user:
        raise Problem("Sign in to continue", 401)
    return user


def set_cookie(response, request, name, value, age, same_site="Lax"):
    secure = request.scope["scheme"] == "https"
    if age == 0:
        response.delete_cookie(name, httponly=True, secure=secure, samesite=same_site)
    else:
        response.set_cookie(name, value, max_age=age, httponly=True, secure=secure, samesite=same_site)


def security(request, action, actor=None):
    # Telemetry failures must never cause a retry of an already committed write.
    try:
        request.state.store.record_security(audit.security_record(action, request.state.client, actor))
    except Exception as error:
        logger.error("Security event unavailable", extra={"context": {
            **get_request_log_context(request), "error_type": type(error).__name__,
        }})
