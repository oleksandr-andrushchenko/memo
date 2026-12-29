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
from . import audit
from .assets import ASSETS as PUBLIC_ASSETS, brand_assets
from .events import configure, event, failure, finish_request, logger, rejection, runtime_settings, ui_event
from .presentation import PAGE_SIZE, generated_assets, render_html
from .auth import Auth, GOOGLE_SECONDS, SESSION_SECONDS
from .store import Problem, Store, Submission, digest

ROOT = Path(__file__).resolve().parents[2]
ASSETS = {"/": ("web-lambda/index.html", "text/html; charset=utf-8"), **PUBLIC_ASSETS}


class Handler(BaseHTTPRequestHandler):
    server_version = "MemoLocal/1.0"

    def log_message(self, fmt, *args):
        # Never log request paths, cookies, or bearer credentials.
        logger.debug("HTTP %s", args[1] if len(args) > 1 else "request")

    def respond(self, status, body, content_type="application/json; charset=utf-8", cookie=None, cookies=None):
        if content_type.startswith("application/json"):
            body = json.dumps(body).encode()
        finish_request(self, status)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy", (
            "default-src 'self'; script-src 'self'; "
            "style-src 'self'; font-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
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

    # Top-level GETs from shared links and OAuth redirects need the session and visitor cookies.
    def cookie(self, name, value, age, same_site="Lax"):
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
        finish_request(self, 303)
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
                raise Problem("Use a Bearer token", 401)
            return authorization[7:]
        token = self.cookies().get("memo_session")
        return token.value if token else None

    def actor(self):
        actor = self.server.auth.authenticate(self.session_token())
        if self.headers.get("Authorization") and not actor:
            raise Problem("Invalid or expired access token", 401)
        return actor

    def record_visit(self):
        visitor = self.cookies().get("memo_visitor")
        token = visitor.value if visitor and re.fullmatch(r"[A-Za-z0-9_-]{40,60}", visitor.value) else secrets.token_urlsafe(32)
        if self.server.store.visit(token):
            event("visitor_added", request=self)
        return self.cookie("memo_visitor", token, 31536000)

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise Problem("Send application/json", 415)
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise Problem("Invalid request length") from None
        if not 0 < length <= 8192:
            raise Problem("Request body must be 1–8192 bytes", 413)
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            raise Problem("Invalid JSON") from None
        if not isinstance(data, dict):
            raise Problem("Send a JSON object")
        return data

    def client_details(self):
        return audit.client_details(self.headers, self.client_address[0])

    def security(self, action, actor=None):
        # Authentication and chat have already committed. Never turn a telemetry
        # outage into a failed sign-in or cause a client to repeat a message.
        try:
            self.server.store.record_security(audit.security_record(action, self.client_details(), actor))
        except Exception as error:
            failure("Security event unavailable", error, request=self)

    def dispatch(self):
        self.request_actor = None
        try:
            self.dispatch_request()
        except Problem as error:
            path = urlsplit(self.path).path
            if error.status == 429:
                self.security("rate_limited", self.request_actor)
            elif error.status == 403:
                self.security("access_denied", self.request_actor)
            if path in ("/api/auth/login", "/api/auth/confirm", "/api/auth/register", "/api/auth/google/register", "/api/auth/password/reset"):
                self.security("authentication_failed")
            elif error.status == 401 and self.headers.get("Authorization"):
                self.security("invalid_token")
            raise

    def dispatch_request(self):
        addresses = getattr(self, "source_addresses", (self.client_address[0],))
        for address in addresses:
            if address and any(ip_address(address) in network for network in getattr(self.server, "blocked", ())):
                raise Problem("Access denied", 403)
        host = self.headers.get("Host", "")
        if host not in self.server.allowed_hosts:
            raise Problem("Unrecognized host. Use localhost or 127.0.0.1", 403)
        path = urlsplit(self.path).path
        write = self.command in ("POST", "PUT")
        if write:
            # Custom JSON requests cannot be submitted by cross-origin HTML forms.
            if self.headers.get("X-Memo-Request") != "1":
                raise Problem("Missing X-Memo-Request header", 403)
            origin = self.headers.get("Origin")
            expected_origin = getattr(self.server, "allowed_origin", "") or f"http://{host}"
            if origin and origin != expected_origin:
                raise Problem("Cross-origin writes are not allowed", 403)
        homepage = path in ("/", "/api/home")
        asset = ASSETS.get("/" if homepage else path)
        if self.command in ("GET", "HEAD") and not asset and not path.startswith("/api/"):
            generated = generated_assets(self.server.config).get(path)
            if generated:
                return self.respond(200, *generated)
            asset = brand_assets(self.server.config).get(path)
        if self.command in ("GET", "HEAD") and asset:
            filename, content_type = asset
            body = (ROOT / filename).read_bytes()
            cookies = []
            if homepage:
                actor = None
                if self.command == "GET":
                    actor = self.actor()
                    cookies.append(self.record_visit())
                snapshot = self.server.store.snapshot(actor_id=actor["id"] if actor else None, ranking="all",
                                                      view="top", limit=PAGE_SIZE, include_chat=False)
                snapshot["auth"] = self.server.auth.public_options()
                body = render_html(body.decode(), self.server.config, snapshot, actor=actor,
                                   gpc=self.headers.get("Sec-GPC") == "1").encode()
            return self.respond(200, body, content_type, cookies=cookies)
        if self.command == "GET" and path == "/api/health":
            return self.respond(200, {"ok": True, "mode": self.server.config.get("mode", "local")})
        if self.command == "GET" and path == "/api/auth/google/callback":
            params = parse_qs(urlsplit(self.path).query)
            binding = self.cookies().get("memo_oauth")
            clear = self.cookie("memo_oauth", "", 0)
            try:
                code = None if "error" in params else params.get("code", [None])[0]
                result = self.server.auth.google_finish(code, params.get("state", [None])[0], binding.value if binding else None)
                if "signup" in result:
                    return self.redirect("/#auth=signup", [self.cookie("memo_oauth", result["signup"], GOOGLE_SECONDS, "Strict")])
                event("login", result["user"], method="google", request=self)
                self.security("login", result["user"])
                return self.redirect("/#auth=success", [clear, self.cookie("memo_session", result["access_token"], SESSION_SECONDS)])
            except Problem as error:
                self.security("authentication_failed")
                rejection(error.status, path, request=self)
                return self.redirect("/#auth=error", [clear])
        if self.command == "POST" and path.startswith("/api/auth/"):
            data = self.body()
            auth = self.server.auth
            actions = {"register": auth.register, "confirm": auth.confirm, "resend": auth.resend, "password/forgot": lambda value: auth.resend(value, "reset"), "password/reset": auth.reset_password}
            action = path.removeprefix("/api/auth/")
            if action in actions:
                result = actions[action](data)
                event(action, request=self)
                if action in ("register", "confirm"):
                    self.security(action)
                return self.respond(200, result)
            if action == "login":
                result = auth.login(data)
                event("login", result["user"], method="login", request=self)
                self.security("login", result["user"])
                return self.respond(200, result, cookie=result["access_token"])
            if action == "development-login":
                result = auth.development_login()
                event("login", result["user"], method="development_login", request=self)
                self.security("login", result["user"])
                return self.respond(200, result, cookie=result["access_token"])
            if action == "logout":
                actor = auth.authenticate(self.session_token())
                auth.logout(self.session_token())
                if actor:
                    event("logout", actor, request=self)
                    self.security("logout", actor)
                return self.respond(200, {"ok": True}, cookie="")
            if action == "google/start":
                result, binding = auth.google_start(data)
                event("google/start", request=self)
                return self.respond(200, result, cookies=[self.cookie("memo_oauth", binding, GOOGLE_SECONDS)])
            if action == "google/register":
                signup = self.cookies().get("memo_oauth")
                result = auth.google_register(data, signup.value if signup else None)
                event("register", result["user"], method="google", request=self)
                self.security("register", result["user"])
                event("login", result["user"], method="google", request=self)
                self.security("login", result["user"])
                return self.respond(200, {"user": result["user"]}, cookie=result["access_token"],
                                    cookies=[self.cookie("memo_oauth", "", 0)])
            raise Problem("Not found", 404)
        if self.command == "GET" and path == "/api/activity":
            period = parse_qs(urlsplit(self.path).query).get("period", ["day"])[0]
            if period not in ("day", "week", "month"):
                raise Problem("Choose day, week or month")
            return self.respond(200, {"period": period, "rows": self.server.store.activity(period)})
        actor = self.actor()
        self.request_actor = actor
        if self.command == "GET" and path == "/api/auth/me":
            return self.respond(200, {"user": actor})
        if self.command == "GET" and path == "/api/state":
            params = parse_qs(urlsplit(self.path).query)
            try:
                offset = int(params.get("offset", ["0"])[0])
                limit = int(params.get("limit", ["10"])[0])
            except ValueError:
                raise Problem("Invalid page offset or page size") from None
            cursor = params.get("cursor", [None])[0]
            snapshot = self.server.store.snapshot(
                actor_id=actor["id"] if actor else None,
                ranking=params.get("ranking", ["all"])[0],
                view=params.get("view", ["top"])[0], offset=offset,
                author_kind=params.get("author_kind", ["all"])[0],
                item_id=params.get("item", [None])[0],
                search=params.get("q", [""])[0],
                limit=limit, cursor=cursor, include_chat=params.get("chat") != ["0"],
            )
            snapshot.update({"actor": actor, "config": self.server.config})
            groups = snapshot["stats"]
            snapshot["stats"] = {key: sum(group[key] for group in groups.values()) for key in ("votes", "voters", "proposals")}
            snapshot["stats"]["by_kind"] = groups
            snapshot["auth"] = self.server.auth.public_options()
            return self.respond(200, snapshot)
        if write and actor and self.server.store.auth_get("ban:" + actor["id"]):
            raise Problem("Participation is temporarily suspended", 403)
        if self.command == "POST" and path == "/api/ui-events":
            self.server.store.auth_rate("ui:" + digest(addresses[-1]), 120, 60)
            ui_event(self.body(), None, request=self)
            if self.headers.get("X-Memo-Analytics") == "1":
                self.server.store.count_usage(self.client_details())
            return self.respond(200, {"ok": True})
        if not path.startswith("/api/"):
            raise Problem("Not found", 404)
        if not actor:
            raise Problem("Sign in to continue", 401)
        if self.command == "PUT" and path == "/api/profile":
            data = self.body()
            self.server.store.rename(actor["id"], data.get("name"), website_url=data.get("website_url"))
            event("profile_updated", actor, request=self)
            self.security("profile_updated", actor)
            return self.respond(200, {"ok": True})
        token = self.headers.get("Idempotency-Key")
        if self.command == "GET" and path == "/api/submission":
            receipt = self.server.store.auth_get(Submission.storage_key(actor["id"], token))
            if not receipt:
                raise Problem("Submission not found", 404)
            return self.respond(200, {"id": receipt["id"]})
        if self.command == "POST" and path in ("/api/items", "/api/messages"):
            data = self.body()
            submission = Submission(actor["id"], token, path, data) if token is not None else None
            if path == "/api/items":
                identifier = self.server.store.create_item(actor["id"], data.get("title"), data.get("details", ""),
                                                           client=self.client_details(), submission=submission)
                if not submission or not submission.replayed:
                    event("proposal_created", actor, item_id=identifier, request=self)
            else:
                identifier = self.server.store.message(actor["id"], data.get("text"), data.get("reply_to"), submission=submission)
                if not submission or not submission.replayed:
                    event("chat_posted", actor, message_id=identifier, request=self)
                    self.security("chat_posted", actor)
            return self.respond(201, {"id": identifier})
        match = re.fullmatch(r"/api/items/([a-f0-9]{32})/vote", path)
        if self.command == "PUT" and match:
            supported = self.body().get("supported")
            changed = self.server.store.vote(
                actor["id"], match[1], supported,
                client=self.client_details(),
                allow_multiple_votes=self.server.config.get("allow_multiple_votes", True),
            )
            if changed:
                event("vote_added" if supported else "vote_withdrawn", actor, item_id=match[1], request=self)
            return self.respond(200, {"ok": True})
        raise Problem("Not found", 404)

    def handle_request(self):
        self.connection.settimeout(10)
        try:
            self.dispatch()
        except Problem as error:
            rejection(error.status, self.path, request=self)
            self.respond(error.status, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except sqlite3.OperationalError:
            rejection(503, self.path, request=self)
            self.respond(503, {"error": "Storage is busy. Please retry shortly"})
        except Exception as error:
            # Provider errors can contain credentials or raw request bodies.
            failure("Request failed", error, request=self)
            self.respond(500, {"error": "Something went wrong. Please try again"})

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
    server.blocked = configure(runtime_settings(), stage=config["app_stage"], project=config["site"]["project_name"])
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
