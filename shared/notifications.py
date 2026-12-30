"""Safe HTTP access lines and log formatting for CloudWatch and Telegram."""

import copy
import json
import logging
import re
import sys
import time
import urllib.request

from api_route_metadata import API_URL_ROUTES
from web_route_metadata import WEB_URL_ROUTES

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "OFF")
ROUTES = {"/", "/index.html", *WEB_URL_ROUTES.values(), *API_URL_ROUTES.values()} - {API_URL_ROUTES["vote"]}


def _access_log_url(request):
    # Use only configured origins and known route templates. Searches, OAuth
    # codes, arbitrary path segments and the incoming Host stay out of logs.
    path = request.scope["path"]
    if re.fullmatch(r"/api/items/[a-f0-9]{32}/vote", path):
        path = "/api/items/{id}/vote"
    elif path not in ROUTES:
        path = "/api/{unknown}" if path.startswith("/api/") else "/{unknown}"
    return get_log_origin(request) + path


def get_log_origin(request):
    origin = request.state.site.get("public_url") or request.state.settings["allowed_origin"]
    if not re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", origin):
        return ""
    return origin.rstrip("/")


def get_request_log_context(request, status=None):
    """Allowlist request metadata without copying raw headers or client addresses."""
    method = request.method if request.method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS") else "other"
    context = {"method": method, "url": _access_log_url(request)}
    route_name = request.scope.get("route_name")
    if route_name:
        context["route_name"] = route_name
    client = getattr(request.state, "client", {})
    for key in ("client", "browser", "major", "os", "device", "language", "country"):
        if client.get(key) and client[key] not in ("Other", "unknown"):
            context[key] = client[key]
    for field in ("gateway_request_id", "aws_request_id"):
        value = request.scope.get(field)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_+=/-]{1,80}", value):
            context[field] = value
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
        text = super().format(record)
        if context:
            text += " " + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
        return text


class TelegramFormatter(ContextFormatter):
    def __init__(self, stage):
        super().__init__("%(levelname)s %(name)s: %(message)s")
        self.stage = stage

    def format(self, record):
        record = copy.copy(record)
        context = getattr(record, "context", {})
        if isinstance(context, dict):
            private = {"actor_id", "message_id"}
            if context.get("source") == "frontend":
                private.add("item_id")
            record.context = {k: v for k, v in context.items() if k not in private}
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
