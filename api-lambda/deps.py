"""API request policy and query parameters."""

from urllib.parse import parse_qs

from domain_models import Problem, Submission
from memo.presentation import PAGE_SIZE
from request_middleware import check_write
from shared_deps import get_cur_user, get_opt_cur_user


def request_policy(request, route_name):
    # Starlette registers HEAD alongside GET. A callback must never consume OAuth state on HEAD.
    if request.method == "HEAD":
        raise Problem("Not found", 404)
    if request.method in ("POST", "PUT"):
        check_write(request)
    if route_name in ("items", "messages", "profile", "vote", "submission"):
        actor = get_cur_user(request)
    elif route_name == "ui-events":
        actor = get_opt_cur_user(request)
    elif route_name in ("activity", "auth/register", "auth/confirm", "auth/resend", "auth/password/forgot",
                        "auth/password/reset", "auth/google/start"):
        get_opt_cur_user(request)
        return
    else:
        return
    if actor and request.method in ("POST", "PUT") and request.state.store.auth_get("ban:" + actor["id"]):
        raise Problem("Participation is temporarily suspended", 403)


def state_query(request):
    params = parse_qs(request.scope["query_string"].decode("utf-8"))
    try:
        offset = int(params.get("offset", ["0"])[0])
        limit = int(params.get("limit", [PAGE_SIZE])[0])
    except ValueError:
        raise Problem("Invalid page offset or page size") from None
    return {
        "ranking": params.get("ranking", ["all"])[0], "view": params.get("view", ["top"])[0],
        "offset": offset, "limit": limit, "item_id": params.get("item", [None])[0],
        "author_kind": params.get("author_kind", ["all"])[0], "search": params.get("q", [""])[0],
        "cursor": params.get("cursor", [None])[0], "include_chat": params.get("chat") != ["0"],
    }


def submission_for(request, data):
    token = request.headers.get("Idempotency-Key")
    if token is not None:
        return Submission(get_cur_user(request)["id"], token, request.scope["path"], data)
