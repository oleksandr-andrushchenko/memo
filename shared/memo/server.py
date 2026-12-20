"""Dependency-free local HTTP adapter. Bind to loopback by default."""

import argparse
import json
import logging
import re
import secrets
import sqlite3
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app_config import config, create_store
from .events import configure, event, logger, rejection, runtime_settings, ui_event
from .presentation import render_html
from .auth import Auth, SESSION_SECONDS
from .store import Problem, Store

ROOT = Path(__file__).resolve().parents[2]
ASSETS = {
    "/": ("web-lambda/index.html", "text/html; charset=utf-8"),
    "/styles.css": ("static/styles.css", "text/css; charset=utf-8"),
    "/scripts.js": ("static/scripts.js", "text/javascript; charset=utf-8"),
    "/share.mjs": ("static/share.mjs", "text/javascript; charset=utf-8"),
    "/feed.mjs": ("static/feed.mjs", "text/javascript; charset=utf-8"),
    "/auth.mjs": ("static/auth.mjs", "text/javascript; charset=utf-8"),
    "/forms.mjs": ("static/forms.mjs", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("static/favicon.svg", "image/svg+xml"),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "MemoLocal/1.0"

    def log_message(self, fmt, *args):
        # Never log request paths, cookies, or bearer credentials.
        logger.debug("HTTP %s", args[1] if len(args) > 1 else "request")

    def respond(self, status, body, content_type="application/json; charset=utf-8", cookie=None, cookies=None):
        if content_type.startswith("application/json"):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy", (
            "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net; "
            "style-src 'self' https://cdn.jsdelivr.net https://fonts.googleapis.com; font-src 'self' https://cdn.jsdelivr.net https://fonts.gstatic.com; "
            "img-src 'self' data:; connect-src 'self' https://cdn.jsdelivr.net; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        ))
        for value in cookies or []:
            self.send_header("Set-Cookie", value)
        if cookie is not None:
            self.send_header("Set-Cookie", self.cookie("memo_session", cookie, SESSION_SECONDS if cookie else 0))
        if status == 429:
            self.send_header("Retry-After", "60")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def cookie(self, name, value, age, same_site="Strict"):
        secure = "; Secure" if getattr(self.server, "secure_cookies", False) else ""
        return f"{name}={value}; HttpOnly; SameSite={same_site}; Path=/; Max-Age={age}{secure}"

    def cookies(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except Exception:
            pass
        return cookies

    def redirect(self, location, cookies):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        for value in cookies:
            self.send_header("Set-Cookie", value)
        self.end_headers()

    def session_token(self):
        authorization = self.headers.get("Authorization", "")
        if authorization:
            if not authorization.startswith("Bearer "):
                raise Problem("Use a Bearer token.", 401)
            return authorization[7:]
        token = self.cookies().get("memo_session")
        return token.value if token else None

    def actor(self):
        actor = self.server.auth.authenticate(self.session_token())
        if self.headers.get("Authorization") and not actor:
            raise Problem("Invalid or expired access token.", 401)
        return actor

    def record_visit(self):
        visitor = self.cookies().get("memo_visitor")
        token = visitor.value if visitor and re.fullmatch(r"[A-Za-z0-9_-]{40,60}", visitor.value) else secrets.token_urlsafe(32)
        self.server.store.visit(token)
        return self.cookie("memo_visitor", token, 31536000)

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise Problem("Send application/json.", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise Problem("Invalid request length.") from None
        if not 0 < length <= 8192:
            raise Problem("Request body must be 1–8192 bytes.", 413)
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            raise Problem("Invalid JSON.") from None
        if not isinstance(data, dict):
            raise Problem("Send a JSON object.")
        return data

    def dispatch(self):
        addresses = getattr(self, "source_addresses", (self.client_address[0],))
        for address in addresses:
            if address and any(ip_address(address) in network for network in getattr(self.server, "blocked", ())):
                raise Problem("Access denied.", 403)
        host = self.headers.get("Host", "")
        if host not in self.server.allowed_hosts:
            raise Problem("Unrecognized host. Use localhost or 127.0.0.1.", 403)
        path = urlsplit(self.path).path
        write = self.command in ("POST", "PUT")
        if write:
            # Custom JSON requests cannot be submitted by cross-origin HTML forms.
            if self.headers.get("X-Memo-Request") != "1":
                raise Problem("Missing X-Memo-Request header.", 403)
            origin = self.headers.get("Origin")
            expected_origin = getattr(self.server, "allowed_origin", "") or f"http://{host}"
            if origin and origin != expected_origin:
                raise Problem("Cross-origin writes are not allowed.", 403)
        if self.command in ("GET", "HEAD") and path in ASSETS:
            filename, content_type = ASSETS[path]
            body = (ROOT / filename).read_bytes()
            cookies = []
            if path == "/":
                actor = self.actor() if self.command == "GET" else None
                if self.command == "GET":
                    cookies.append(self.record_visit())
                snapshot = self.server.store.snapshot(actor_id=actor["id"] if actor else None, ranking="all", view="top", limit=10)
                snapshot["auth"] = {"google_enabled": self.server.auth.mode == "cognito" and self.server.auth.settings.get("google_enabled", False), "local_email": self.server.auth.mode == "local", "development_login": self.server.auth.development_login_enabled}
                body = render_html(body.decode(), self.server.config, snapshot, actor=actor, visit_recorded=bool(cookies)).encode()
            return self.respond(200, body, content_type, cookies=cookies)
        if self.command == "GET" and path == "/api/health":
            return self.respond(200, {"ok": True, "mode": self.server.config.get("mode", "local")})
        if self.command == "GET" and path == "/api/auth/google/callback":
            params = parse_qs(urlsplit(self.path).query)
            binding = self.cookies().get("memo_oauth")
            clear = self.cookie("memo_oauth", "", 0, "Lax")
            try:
                result = self.server.auth.google_finish(params.get("code", [None])[0], params.get("state", [None])[0], binding.value if binding else None)
                event("login", result["user"], method="google")
                return self.redirect("/#auth=success", [clear, self.cookie("memo_session", result["access_token"], SESSION_SECONDS)])
            except Problem as error:
                rejection(error.status)
                return self.redirect("/#auth=error", [clear])
        if self.command == "POST" and path.startswith("/api/auth/"):
            data = self.body()
            auth = self.server.auth
            actions = {"register": auth.register, "confirm": auth.confirm, "resend": auth.resend, "password/forgot": lambda value: auth.resend(value, "reset"), "password/reset": auth.reset_password}
            action = path.removeprefix("/api/auth/")
            if action in actions:
                result = actions[action](data)
                if action in ("register", "confirm"):
                    event(action)
                return self.respond(200, result)
            if action == "login":
                result = auth.login(data)
                event("login", result["user"], method="login")
                return self.respond(200, result, cookie=result["access_token"])
            if action == "development-login":
                result = auth.development_login()
                event("login", result["user"], method="development_login")
                return self.respond(200, result, cookie=result["access_token"])
            if action == "logout":
                actor = auth.authenticate(self.session_token())
                auth.logout(self.session_token())
                if actor:
                    event("logout", actor)
                return self.respond(200, {"ok": True}, cookie="")
            if action == "google/start":
                result, binding = auth.google_start(data)
                return self.respond(200, result, cookies=[self.cookie("memo_oauth", binding, 600, "Lax")])
            raise Problem("Not found.", 404)
        actor = self.actor()
        if self.command == "POST" and path == "/api/session":
            self.body()
            return self.respond(200, {"actor": actor}, cookies=[self.record_visit()])
        if self.command == "GET" and path == "/api/auth/me":
            return self.respond(200, {"user": actor})
        if self.command == "GET" and path == "/api/state":
            params = parse_qs(urlsplit(self.path).query)
            try:
                offset = int(params.get("offset", ["0"])[0])
                limit = int(params.get("limit", ["10"])[0])
            except ValueError:
                raise Problem("Invalid page offset or page size.") from None
            cookies = [self.record_visit()] if params.get("visit") == ["1"] and offset == 0 else []
            snapshot = self.server.store.snapshot(
                actor_id=actor["id"] if actor else None,
                ranking=params.get("ranking", ["all"])[0],
                view=params.get("view", ["top"])[0], offset=offset,
                author_kind=params.get("author_kind", ["all"])[0],
                item_id=params.get("item", [None])[0],
                search=params.get("q", [""])[0],
                limit=limit,
            )
            snapshot.update({"actor": actor, "config": self.server.config})
            groups = snapshot["stats"]
            snapshot["stats"] = {key: sum(group[key] for group in groups.values()) for key in ("votes", "voters", "proposals")}
            snapshot["stats"]["by_kind"] = groups
            snapshot["auth"] = {"google_enabled": self.server.auth.mode == "cognito" and self.server.auth.settings.get("google_enabled", False), "local_email": self.server.auth.mode == "local", "development_login": self.server.auth.development_login_enabled}
            return self.respond(200, snapshot, cookies=cookies)
        if write and actor and self.server.store.auth_get("ban:" + actor["id"]):
            raise Problem("Participation is temporarily suspended.", 403)
        if self.command == "POST" and path == "/api/ui-events":
            self.server.store.auth_rate("ui:" + Store.token_hash(addresses[-1]), 120, 60)
            ui_event(self.body(), actor)
            return self.respond(200, {"ok": True})
        if not path.startswith("/api/"):
            raise Problem("Not found.", 404)
        if not actor:
            raise Problem("Sign in to continue.", 401)
        if self.command == "PUT" and path == "/api/profile":
            data = self.body()
            self.server.store.rename(actor["id"], data.get("name"), website_url=data.get("website_url"))
            event("profile_updated", actor)
            return self.respond(200, {"ok": True})
        if self.command == "POST" and path == "/api/items":
            data = self.body()
            item_id = self.server.store.create_item(actor["id"], data.get("title"), data.get("details", ""))
            event("proposal_created", actor, item_id=item_id)
            return self.respond(201, {"id": item_id})
        match = re.fullmatch(r"/api/items/([a-f0-9]{32})/vote", path)
        if self.command == "PUT" and match:
            supported = self.body().get("supported")
            changed = self.server.store.vote(
                actor["id"], match[1], supported,
                allow_multiple_votes=self.server.config.get("allow_multiple_votes", True),
            )
            if changed:
                event("vote_added" if supported else "vote_withdrawn", actor, item_id=match[1])
            return self.respond(200, {"ok": True})
        if self.command == "POST" and path == "/api/messages":
            data = self.body()
            message_id = self.server.store.message(actor["id"], data.get("text"), data.get("reply_to"))
            event("chat_posted", actor, message_id=message_id)
            return self.respond(201, {"id": message_id})
        raise Problem("Not found.", 404)

    def handle_request(self):
        self.connection.settimeout(10)
        try:
            self.dispatch()
        except Problem as error:
            rejection(error.status)
            self.respond(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except sqlite3.OperationalError:
            rejection(503)
            self.respond(503, {"error": "Storage is busy. Please retry shortly."})
        except Exception as error:
            # Provider errors can contain credentials or raw request bodies.
            logger.error("Request failed (%s)", type(error).__name__)
            self.respond(500, {"error": "Something went wrong. Please try again."})

    do_GET = handle_request
    do_HEAD = handle_request
    do_POST = handle_request
    do_PUT = handle_request


def create_server(store, host="127.0.0.1", port=8000, config=None):
    server = ThreadingHTTPServer((host, port), Handler)
    server.store = store
    actual_port = server.server_address[1]
    server.allowed_hosts = {f"localhost:{actual_port}", f"127.0.0.1:{actual_port}"}
    server.allowed_origin = ""
    server.secure_cookies = False
    from app_config import config as settings
    server.config = {**settings["site"], "mode": settings["app_stage"]}
    server.auth = Auth(store, settings)
    if config:
        server.config.update(config)
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=config["port"])
    parser.add_argument("--host", default=config["host"])
    parser.add_argument("--db", default=None, help="Use SQLite at this path instead of the configured backend")
    args = parser.parse_args()
    server = create_server(Store(args.db) if args.db else create_store(), host=args.host, port=args.port)
    logging.basicConfig(level=logging.WARNING)
    server.blocked = configure(runtime_settings())
    server.allowed_hosts.update(filter(None, config["allowed_hosts"].split(",")))
    server.allowed_origin = config["allowed_origin"]
    print(f"Memo is running at http://localhost:{server.server_address[1]} ({config['storage_backend']})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
