"""API Gateway HTTP API v2 adapter for the same request handler used locally."""

import base64
import hmac
import io
import json
import os
from email.message import Message
from ipaddress import ip_address
from types import SimpleNamespace

from app_config import config, create_store
from memo import audit
from memo.events import configure, logger, rejection, runtime_settings
from memo.server import Handler
from memo.store import Problem
from memo.auth import Auth, SESSION_SECONDS

_store = None


class LambdaRequest(Handler):
    def __init__(self, event, store, settings):
        self.client_address = (event["requestContext"]["http"].get("sourceIp", ""), 0)
        self.command = event["requestContext"]["http"]["method"]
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

    def redirect(self, location, cookies):
        self.result = {"statusCode": 303, "headers": {"Location": location, "Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}, "cookies": cookies, "body": ""}


def handle_event(event, store, settings):
    request = LambdaRequest(event, store, settings)
    try:
        if not event.get("rawPath", "").startswith("/api/"):
            raise Problem("Not found", 404)
        request.dispatch()
    except Problem as error:
        rejection(error.status)
        request.respond(error.status, {"error": str(error)})
    except Exception as error:
        logger.error("API request failed (%s)", type(error).__name__)
        request.respond(503, {"error": "The service is temporarily unavailable. Please retry"})
    return request.result


def handler(event, context):
    global _store
    if _store is None:
        try:
            config["blocked"] = configure(runtime_settings(os.getenv("PROD_CONFIG_PREFIX", "")))
            _store = create_store(config)
        except Exception as error:
            logger.error("Initialization failed (%s)", type(error).__name__)
            return {"statusCode": 503, "body": json.dumps({"error": "Service unavailable"})}
    return handle_event(event, _store, config)
