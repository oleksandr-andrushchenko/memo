"""API Gateway HTTP API v2 adapter for the same request handler used locally."""

import base64
import hmac
import io
import json
import os
import time
from email.message import Message
from ipaddress import ip_address
from types import SimpleNamespace

from app_config import config, create_store
from memo import audit
from memo.events import configure, failure, finish_request, rejection, runtime_settings
from memo.server import Handler
from memo.store import Problem
from memo.auth import Auth, SESSION_SECONDS

_store = None
_refresh_at = 0


class LambdaRequest(Handler):
    def __init__(self, event, store, settings):
        self.client_address = (event["requestContext"]["http"].get("sourceIp", ""), 0)
        self.request_id = event["requestContext"].get("requestId", "")
        self.command = event["requestContext"]["http"]["method"]
        self.request_version = event["requestContext"]["http"].get("protocol", "")
        self.path = event.get("rawPath", "/")
        if event.get("rawQueryString"):
            self.path += "?" + event["rawQueryString"]
        self.headers = Message()
        for key, value in event.get("headers", {}).items():
            self.headers[key] = value
        secret = settings.get("edge_secret")
        self.trusted_edge = bool(secret and hmac.compare_digest(
            secret.encode(), self.headers.get("X-Memo-Origin", "").encode()))
        self.source_addresses = [self.client_address[0]]
        # Always enforce the gateway peer too, including on direct requests.
        try:
            if self.trusted_edge or not secret:
                self.source_addresses.append(str(ip_address(self.headers.get("X-Memo-Viewer-IP", ""))))
        except ValueError:
            pass
        if event.get("cookies"):
            self.headers["Cookie"] = "; ".join(event["cookies"])
        raw = event.get("body") or ""
        body = base64.b64decode(raw) if event.get("isBase64Encoded") else raw.encode()
        if "Content-Length" in self.headers:
            del self.headers["Content-Length"]
        self.headers["Content-Length"] = str(len(body))
        self.rfile = io.BytesIO(body)
        host = self.headers.get("Host", "")
        self.server = SimpleNamespace(store=store, config={**settings["site"], "mode": settings["app_stage"]}, allowed_hosts={host}, allowed_origin=settings["allowed_origin"], secure_cookies=True)
        self.server.blocked = settings.get("blocked", ())
        self.server.auth = Auth(store, settings)

    def client_details(self):
        address = self.source_addresses[-1] if self.trusted_edge else self.client_address[0]
        return audit.client_details(self.headers, address, edge=self.trusted_edge)

    def respond(self, status, body, content_type="application/json; charset=utf-8", cookie=None, cookies=None):
        if content_type.startswith("text/html"):
            payload = "" if self.command == "HEAD" else body.decode("utf-8")
        else:
            payload = json.dumps(body)
        self.result = {"statusCode": status, "headers": {"Content-Type": content_type, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "strict-origin-when-cross-origin"}, "body": payload, "isBase64Encoded": False}
        self.result["cookies"] = list(cookies or [])
        if cookie is not None:
            self.result["cookies"].append(self.cookie("memo_session", cookie, SESSION_SECONDS if cookie else 0))
        if status == 429:
            self.result["headers"]["Retry-After"] = "60"
        finish_request(self, status)

    def redirect(self, location, cookies):
        finish_request(self, 303)
        self.result = {"statusCode": 303, "headers": {"Location": location, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}, "cookies": cookies, "body": ""}


def handle_event(event, store, settings, *, web=False):
    request = LambdaRequest(event, store, settings)
    try:
        path = event.get("rawPath", "")
        if web:
            if path != "/api/home" or request.command not in ("GET", "HEAD"):
                raise Problem("Not found", 404)
        elif not path.startswith("/api/") or path == "/api/home":
            raise Problem("Not found", 404)
        request.dispatch()
    except Problem as error:
        rejection(error.status, request.path, request=request)
        request.respond(error.status, {"error": str(error)})
    except Exception as error:
        failure("Homepage request failed" if web else "API request failed", error, request=request)
        request.respond(503, {"error": "The service is temporarily unavailable. Please retry"})
    return request.result


def invoke(event, *, web):
    global _store, _refresh_at
    if _store is None or time.monotonic() >= _refresh_at:
        try:
            settings = runtime_settings(os.getenv("PROD_CONFIG_PREFIX", ""))
            config["blocked"] = configure(settings, stage=config["app_stage"], project=config["site"]["project_name"])
            if _store is None:
                _store = create_store(config)
        except Exception as error:
            # Stop forwarding to a potentially revoked destination. Retain the last IP block list.
            configure({})
            failure("Runtime configuration failed", error)
            if _store is None:
                return {"statusCode": 503, "body": json.dumps({"error": "Service unavailable"})}
        _refresh_at = time.monotonic() + 60
    return handle_event(event, _store, config, web=web)
