"""Memo JSON endpoints and account redirects."""

import re
from urllib.parse import parse_qs

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from api_route_metadata import API_URL_ROUTES
from app_logging import logger
from deps import request_policy, state_query, submission_for
from domain_models import Problem, Submission, digest
from memo.auth import GOOGLE_SECONDS, SESSION_SECONDS
from memo.events import event, ui_event
from notifications import get_request_log_context
from request_middleware import register_request_middleware, route_error
from shared_deps import get_cur_user, get_opt_cur_user, security, session_token, set_cookie
from thread_utils import to_thread
from web import Application
from web_route_metadata import WEB_URL_ROUTES

app = Application(request_policy=request_policy)
register_request_middleware(app)


def route(method, name, **kwargs):
    return getattr(app, method)(API_URL_ROUTES[name], name=name, **kwargs)


async def unknown_endpoint(request, exc):
    # The API historically requires a session before disclosing other private routes.
    path = request.scope["path"]
    if path.startswith("/api/") and path != WEB_URL_ROUTES["home"] and not path.startswith("/api/auth/"):
        await to_thread(get_cur_user, request)
    return await route_error(request, exc)


app.add_exception_handler(404, unknown_endpoint)


@route("get", "health")
def health(request: Request):
    return {"ok": True, "mode": request.state.settings["app_stage"]}


@route("get", "state")
def state(request: Request):
    actor = get_opt_cur_user(request)
    snapshot = request.state.store.snapshot(actor_id=actor["id"] if actor else None, **state_query(request))
    groups = snapshot["stats"]
    totals = {key: sum(group[key] for group in groups.values()) for key in ("votes", "voters", "proposals")}
    return {**snapshot, "actor": actor, "config": request.state.site, "stats": {**totals, "by_kind": groups},
            "auth": request.state.auth.public_options()}


@route("get", "activity")
def activity(request: Request):
    period = request.query_params.get("period") or "day"
    if period not in ("day", "week", "month"):
        raise Problem("Choose day, week or month")
    return {"period": period, "rows": request.state.store.activity(period)}


@route("post", "ui-events")
def record_ui_event(request: Request, data):
    request.state.store.auth_rate("ui:" + digest(request.state.address), 120, 60)
    ui_event(data, get_opt_cur_user(request), request=request)
    if request.headers.get("X-Memo-Analytics") == "1":
        request.state.store.count_usage(request.state.client)
    return {"ok": True}


@route("put", "profile")
def update_profile(request: Request, data):
    actor = get_cur_user(request)
    request.state.store.rename(actor["id"], data.get("name"), website_url=data.get("website_url"))
    event("profile_updated", actor, request=request)
    security(request, "profile_updated", actor)
    return {"ok": True}


@route("get", "submission")
def submission(request: Request):
    key = Submission.storage_key(get_cur_user(request)["id"], request.headers.get("Idempotency-Key"))
    receipt = request.state.store.auth_get(key)
    if not receipt:
        raise Problem("Submission not found", 404)
    return {"id": receipt["id"]}


@route("post", "items", status_code=201)
def create_item(request: Request, data):
    actor = get_cur_user(request)
    receipt = submission_for(request, data)
    item_id = request.state.store.create_item(actor["id"], data.get("title"), data.get("details", ""),
                                              client=request.state.client, submission=receipt)
    if not receipt or not receipt.replayed:
        event("proposal_created", actor, item_id=item_id, request=request)
    return {"id": item_id}


@route("put", "vote")
def vote(request: Request, item_id: str, data):
    if not re.fullmatch("[a-f0-9]{32}", item_id):
        raise Problem("Not found", 404)
    actor = get_cur_user(request)
    supported = data.get("supported")
    changed = request.state.store.vote(actor["id"], item_id, supported, client=request.state.client,
                                       allow_multiple_votes=request.state.site["allow_multiple_votes"])
    if changed:
        event("vote_added" if supported else "vote_withdrawn", actor, item_id=item_id, request=request)
    return {"ok": True}


@route("post", "messages", status_code=201)
def post_message(request: Request, data):
    actor = get_cur_user(request)
    receipt = submission_for(request, data)
    message_id = request.state.store.message(actor["id"], data.get("text"), data.get("reply_to"), submission=receipt)
    if not receipt or not receipt.replayed:
        event("chat_posted", actor, message_id=message_id, request=request)
        security(request, "chat_posted", actor)
    return {"id": message_id}


@route("get", "auth/me")
def me(request: Request):
    return {"user": get_opt_cur_user(request)}


@route("post", "auth/register")
def register(request: Request, data):
    result = request.state.auth.register(data)
    event("register", request=request)
    security(request, "register")
    return result


@route("post", "auth/confirm")
def confirm(request: Request, data):
    result = request.state.auth.confirm(data)
    event("confirm", request=request)
    security(request, "confirm")
    return result


@route("post", "auth/resend")
def resend(request: Request, data):
    result = request.state.auth.resend(data)
    event("resend", request=request)
    return result


@route("post", "auth/password/forgot")
def forgot_password(request: Request, data):
    result = request.state.auth.resend(data, "reset")
    event("password/forgot", request=request)
    return result


@route("post", "auth/password/reset")
def reset_password(request: Request, data):
    result = request.state.auth.reset_password(data)
    event("password/reset", request=request)
    return result


def signed_in(request, result, method, response):
    event("login", result["user"], method=method, request=request)
    security(request, "login", result["user"])
    set_cookie(response, request, "memo_session", result["access_token"], SESSION_SECONDS)
    return response


@route("post", "auth/login")
def login(request: Request, data):
    result = request.state.auth.login(data)
    return signed_in(request, result, "email", JSONResponse(result))


@route("post", "auth/development-login")
def development_login(request: Request, data):
    result = request.state.auth.development_login()
    return signed_in(request, result, "development", JSONResponse(result))


@route("post", "auth/logout")
def logout(request: Request, data):
    token = session_token(request)
    actor = request.state.auth.authenticate(token)
    request.state.auth.logout(token)
    if actor:
        event("logout", actor, request=request)
        security(request, "logout", actor)
    response = JSONResponse({"ok": True})
    set_cookie(response, request, "memo_session", "", 0)
    return response


@route("post", "auth/google/start")
def google_start(request: Request, data):
    result, binding = request.state.auth.google_start(data)
    event("google/start", request=request)
    response = JSONResponse(result)
    set_cookie(response, request, "memo_oauth", binding, GOOGLE_SECONDS)
    return response


@route("get", "auth/google/callback")
def google_callback(request: Request):
    params = parse_qs(request.scope["query_string"].decode("utf-8"))
    code = None if "error" in params else params.get("code", [None])[0]
    try:
        result = request.state.auth.google_finish(code, params.get("state", [None])[0], request.cookies.get("memo_oauth"))
    except Problem as error:
        security(request, "authentication_failed")
        logger.warning("Google sign-in failed", extra={"context": {
            **get_request_log_context(request, error.status), "status": error.status,
        }})
        response = RedirectResponse("/#auth=error", 303)
    else:
        if "signup" in result:
            response = RedirectResponse("/#auth=signup", 303)
            set_cookie(response, request, "memo_oauth", result["signup"], GOOGLE_SECONDS, "Strict")
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
        response = signed_in(request, result, "google", RedirectResponse("/#auth=success", 303))
    response.headers["Referrer-Policy"] = "no-referrer"
    set_cookie(response, request, "memo_oauth", "", 0)
    return response


@route("post", "auth/google/register")
def google_register(request: Request, data):
    result = request.state.auth.google_register(data, request.cookies.get("memo_oauth"))
    event("register", result["user"], method="google", request=request)
    security(request, "register", result["user"])
    response = JSONResponse({"user": result["user"]})
    set_cookie(response, request, "memo_oauth", "", 0)
    return signed_in(request, result, "google", response)
