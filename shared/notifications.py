"""Safe HTTP access lines and log formatting for CloudWatch and Telegram."""

import copy
import json
import logging
import re
import sys
import time
import urllib.request
from urllib.parse import urlencode

from api_route_metadata import API_URL_ROUTES
from web_route_metadata import WEB_URL_ROUTES

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "OFF")
ROUTES = {"/", "/index.html", *WEB_URL_ROUTES.values(), *API_URL_ROUTES.values()} - {API_URL_ROUTES["vote"]}
PUBLIC_PARAMS = {
    API_URL_ROUTES["activity"]: {"period": "day|week|month"},
    API_URL_ROUTES["state"]: {
        "view": "top|newest|common|all", "ranking": "human|agent|all", "author_kind": "human|agent|all",
        "chat": "[01]", "limit": "[0-9]{1,4}", "offset": "[0-9]{1,7}", "item": "[a-f0-9]{32}",
    },
}


def _access_log_url(request):
    # Rebuild the URL from trusted settings and public route values. Never
    # copy the incoming Host, raw query, cursors, searches or callback codes.
    path = request.scope["path"]
    if path not in ROUTES and not re.fullmatch(r"/api/items/[a-f0-9]{32}/vote", path):
        path = "/api/{unknown}" if path.startswith("/api/") else "/{unknown}"
    if path in PUBLIC_PARAMS and request.scope.get("query_string"):
        allowed = PUBLIC_PARAMS[path]
        query = urlencode([(key, value) for key, value in request.query_params.items()
                           if key in allowed and re.fullmatch(allowed[key], value)])
        if query:
            path += "?" + query
    return get_log_origin(request) + path


def get_log_origin(request):
    for origin in (request.state.site.get("public_url"), getattr(request.state, "settings", {}).get("allowed_origin")):
        if origin and re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", origin):
            return origin.rstrip("/")
    return ""


def get_request_ids(request):
    ids = {}
    for field in ("gateway_request_id", "aws_request_id"):
        value = request.scope.get(field)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_+=/-]{1,80}", value):
            ids[field] = value
    return ids


def get_request_log_context(request, status=None):
    """Allowlist request metadata without copying raw headers or client addresses."""
    method = request.method if request.method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS") else "other"
    context = {"method": method, "url": _access_log_url(request)}
    actor = getattr(request.state, "cur_user", None)
    if actor:
        context.update(actor_id=actor["id"], actor_kind=actor["kind"])
    route_name = request.scope.get("route_name")
    if route_name:
        context["route_name"] = route_name
    client = getattr(request.state, "client", {})
    for key in ("client", "browser", "major", "os", "device", "language", "country"):
        if client.get(key) and client[key] not in ("Other", "unknown"):
            context[key] = client[key]
    context.update(get_request_ids(request))
    if status == 401:
        authorization = request.headers.get("Authorization", "")
        if method == "POST" and request.scope["path"] == API_URL_ROUTES["auth/login"]:
            context["reason"] = "credentials rejected"
        elif authorization:
            context["reason"] = "invalid or expired token" if authorization.startswith("Bearer ") else "expected Bearer token"
        elif request.cookies.get("memo_session"):
            context["reason"] = "invalid or expired session"
        else:
            context["reason"] = "sign-in required"
    return context


def get_access_log(request, status: int, *, context=None) -> tuple[int, str]:
    if status >= 500:
        level = logging.ERROR
    elif status >= 400 and status not in (404, 405):
        level = logging.WARNING
    else:
        level = logging.DEBUG

    protocol = request.scope.get("gateway_protocol", "HTTP/" + request.scope["http_version"])
    if protocol not in ("HTTP/1.0", "HTTP/1.1", "HTTP/2", "HTTP/2.0", "HTTP/3", "HTTP/3.0"):
        protocol = "-"
    context = context or get_request_log_context(request)
    target = f'{context["method"]} {context["url"]} {protocol}'
    agent = " ".join(context[key] for key in ("browser", "major", "os", "device") if key in context)
    return level, f'- - {json.dumps(target)} {status} - "-" {json.dumps(agent or "-")}'


class ContextFormatter(logging.Formatter):
    """Append the action context to a UTC console or CloudWatch message."""

    converter = time.gmtime

    def format(self, record):
        record = copy.copy(record)
        # Provider tracebacks and stack snippets can contain secrets.
        record.exc_info = record.exc_text = record.stack_info = None
        context = getattr(record, "context", {})
        if not isinstance(context, dict):
            record.msg, record.args, context = "Application log", (), {}
        return super().format(record) + self.format_context(record, context)

    def format_context(self, record, context):
        return " " + json.dumps(context, ensure_ascii=False, separators=(",", ":")) if context else ""


class TelegramFormatter(ContextFormatter):
    """Match PromptCatalog's event message followed by a JSON object."""

    def __init__(self, stage):
        super().__init__("%(levelname)s %(name)s: %(message)s")
        self.stage = stage

    def format_context(self, record, context):
        # Keep identifiers in CloudWatch. The event title and public URL
        # already identify the action and its destination.
        omit = {"source", "event", "route_name", "actor_id", "message_id", "item_id",
                "gateway_request_id", "aws_request_id", "ip"}
        if context.get("client") == "browser" and context.get("browser"):
            omit.add("client")
        if hasattr(record, "http_status"):
            # The HTTP access line already includes these fields.
            omit.update(("method", "url", "browser", "major", "os", "device"))
        fields = {key: value for key, value in context.items() if key not in omit}
        # The prefix lets an operator find the full account in CloudWatch
        # without forwarding the account ID, email or user-supplied name.
        if re.fullmatch("[a-f0-9]{32}", context.get("actor_id", "")):
            fields["by"] = context["actor_id"][:12]
        return " " + json.dumps(fields, ensure_ascii=False)

    def format(self, record):
        if record.levelno >= logging.ERROR:
            bullet = "🔴"
        elif record.levelno >= logging.WARNING:
            bullet = "🟠"
        elif record.levelno >= logging.INFO:
            bullet = "🔵"
        else:
            bullet = "⚪"
        return f"{bullet} [{self.stage}] {super().format(record)}"


def telegram_api(token, method, payload, timeout=2):
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}",
                                     data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = json.load(response)
    if body.get("ok") is not True:
        raise ValueError("Telegram request failed")
    return body["result"]


def send_message(token, chat, text):
    telegram_api(token, "sendMessage", {"chat_id": chat, "text": text, "link_preview_options": {"is_disabled": True}})


def message_parts(text):
    chunk, size = [], 0
    for char in text:
        units = 2 if ord(char) > 65535 else 1
        if size + units > 4000:
            yield "".join(chunk)
            chunk, size = [], 0
        chunk.append(char)
        size += units
    if chunk:
        yield "".join(chunk)


class TelegramHandler(logging.Handler):
    """Synchronous delivery finishes before the Lambda invocation returns."""

    def __init__(self, token, chat_id, level, stage):
        super().__init__(level)
        self._token = token
        self._chat_id = chat_id
        self.setFormatter(TelegramFormatter(stage))

    def emit(self, record):
        try:
            text = self.format(record).replace(self._token, "[REDACTED]")
            for part in message_parts(text):
                send_message(self._token, self._chat_id, part)
        except Exception:
            self.handleError(record)

    def handleError(self, record):
        # Never log recursively or print a failed Telegram request URL.
        try:
            sys.stderr.write("Telegram delivery failed\n")
        except Exception:
            pass


def configure_telegram_logging(logger, settings, stage):
    for handler in list(logger.handlers):
        if isinstance(handler, TelegramHandler):
            logger.removeHandler(handler)
            handler.close()
    token, chat = settings.get("TELEGRAM_BOT_TOKEN"), settings.get("TELEGRAM_CHAT_ID")
    level = (settings.get("TELEGRAM_LOG_LEVEL") or "INFO").strip().upper()
    if not token or not chat or level == "OFF":
        return
    if level not in LEVELS:
        sys.stderr.write("Invalid TELEGRAM_LOG_LEVEL, Telegram logging disabled\n")
        return
    handler = TelegramHandler(token, chat, level, stage)
    logger.addHandler(handler)
    logger.setLevel(min(logger.getEffectiveLevel(), handler.level))
