"""The homepage is the only dynamic page served by the web Lambda."""

import re
import secrets
from pathlib import Path

from starlette.requests import Request
from starlette.responses import HTMLResponse

from memo.events import event
from memo.presentation import PAGE_SIZE, render_html
from request_middleware import register_request_middleware
from shared_deps import get_opt_cur_user, set_cookie
from web import Application
from web_route_metadata import WEB_URL_ROUTES

app = Application()
register_request_middleware(app)
TEMPLATE = Path(__file__).with_name("index.html")


def record_visit(request):
    token = request.cookies.get("memo_visitor", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,60}", token):
        token = secrets.token_urlsafe(32)
    if request.state.store.visit(token):
        event("visitor_added", request=request)
    return token


@app.get(WEB_URL_ROUTES["home"], name="home")
def homepage(request: Request):
    if request.method == "HEAD":
        return HTMLResponse("")
    actor = get_opt_cur_user(request)
    visitor = record_visit(request)
    snapshot = request.state.store.snapshot(
        actor_id=actor["id"] if actor else None, ranking="all", view="top", limit=PAGE_SIZE, include_chat=False,
    )
    snapshot["auth"] = request.state.auth.public_options()
    page = render_html(TEMPLATE.read_text(), request.state.site, snapshot, actor=actor,
                       gpc=request.headers.get("Sec-GPC") == "1")
    response = HTMLResponse(page)
    set_cookie(response, request, "memo_visitor", visitor, 31536000)
    return response
