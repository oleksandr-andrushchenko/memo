"""Application events contain fixed names, opaque IDs and enumerated values only."""

import json
import logging
import os
import re
import sys
import time
import urllib.request
from ipaddress import ip_network

from .store import Problem

logger = logging.getLogger("memo.events")
logger.setLevel(logging.INFO)
FILTERS = ("all", "human", "agent")
UI_FIELDS = {
    "proposal_opened": ("item_id", None),
    "sort_changed": ("view", ("top", "newest", "common")),
    "author_filter_changed": ("kind", FILTERS),
    "vote_filter_changed": ("kind", FILTERS),
    "share_clicked": ("platform", ("whatsapp", "telegram", "twitter-x", "bluesky", "threads",
                                   "facebook", "linkedin", "reddit", "envelope", "native")),
}
UI_SIMPLE = ("share_opened", "link_copied", "chat_opened", "statistics_opened", "api_docs_opened", "support_clicked")


LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL", "OFF")
ACCOUNT_ACTIONS = ("register", "confirm", "resend", "password/forgot", "password/reset", "login",
                   "development-login", "logout", "google/start", "google/callback", "google/register")
EVENT_NAMES = {
    "visitor_added": "New browser visitor", "register": "Account registered", "confirm": "Email confirmed",
    "resend": "Confirmation code requested", "password/forgot": "Password reset requested",
    "password/reset": "Password reset completed", "google/start": "Google sign-in started",
    "login": "Signed in", "logout": "Signed out", "profile_updated": "Profile updated",
    "proposal_created": "Principle proposed", "vote_added": "Vote added", "vote_withdrawn": "Vote withdrawn",
    "chat_posted": "Chat message posted",
}


def request_details(request, status=None):
    if request is None:
        return {}
    method = request.command if request.command in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS") else "other"
    path = request.path.partition("?")[0]
    route = operation(path)
    if route == "vote":
        route = "/api/items/{id}/vote"
    elif route != "other":
        route = path
    elif path.startswith("/api/"):
        route = "/api/{unknown}"
    else:
        route = "/{unknown}"
    details = {"method": method, "route": route}
    try:
        client = request.client_details()
    except Exception:
        # A telemetry failure must not interrupt an action or its error response.
        client = {}
    for key in ("client", "browser", "major", "os", "device", "language", "country"):
        if client.get(key) and client[key] not in ("Other", "unknown"):
            details[key] = client[key]
    request_id = getattr(request, "request_id", "")
    if isinstance(request_id, str) and re.fullmatch(r"[a-zA-Z0-9_+=/-]{1,80}", request_id):
        details["request_id"] = request_id
    if status == 401:
        authorization = request.headers.get("Authorization", "")
        if method == "POST" and route == "/api/auth/login":
            details["reason"] = "credentials rejected"
        elif authorization:
            details["reason"] = "invalid or expired token" if authorization.startswith("Bearer ") else "expected Bearer token"
        elif request.cookies().get("memo_session"):
            details["reason"] = "invalid or expired session"
        else:
            details["reason"] = "sign-in required"
    return details


def access_line(request, status, details):
    # Never use the request Host, raw URL, Referer, IP or User-Agent.
    origin = request.server.config.get("public_url") or getattr(request.server, "allowed_origin", "")
    if not re.fullmatch(r"https?://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?/?", origin):
        origin = ""
    protocol = getattr(request, "request_version", "")
    if protocol not in ("HTTP/1.0", "HTTP/1.1", "HTTP/2", "HTTP/2.0", "HTTP/3", "HTTP/3.0"):
        protocol = "-"
    target = origin.rstrip("/") + details["route"]
    agent = " ".join(details[key] for key in ("browser", "major", "os", "device") if key in details)
    return f'- - "{details["method"]} {target} {protocol}" {status} - "-" "{agent or "-"}"'


def log_action(level, message, summary, request, details):
    if request is None:
        logger.log(level, message, extra={"alert": summary})
        return
    # An action can precede validation, a redirect or a later failure. Wait for
    # the adapter to select the actual status before formatting its access line.
    if not hasattr(request, "pending_logs"):
        request.pending_logs = []
    request.pending_logs.append((level, message, summary, details))


def finish_request(request, status):
    for level, message, summary, details in vars(request).pop("pending_logs", ()):
        logger.log(level, message, extra=alert(summary, details, request, status))
    diagnostic(request.path, status, request=request)


def alert(summary, details, request, status):
    context = {key: details[key] for key in ("client", "country", "language", "reason", "request_id") if key in details}
    line = access_line(request, status, details) if details else ""
    return {"alert": summary, "access_line": line, "alert_context": context}


def event(name, actor=None, *, source="backend", request=None, **fields):
    summary = EVENT_NAMES.get(name, "Application event")
    if source == "frontend" and (name in UI_SIMPLE or name in UI_FIELDS):
        summary = "Browser · " + name.replace("_", " ")
        if name in UI_FIELDS:
            key, choices = UI_FIELDS[name]
            if choices and fields.get(key) in choices:
                summary += " · " + fields[key]
    if actor and actor["kind"] in ("agent", "human"):
        summary += " · " + actor["kind"]
    if fields.get("method") in ("login", "google", "development_login"):
        summary += " · " + {"login": "email", "google": "Google", "development_login": "development"}[fields["method"]]
    if source == "backend" and re.fullmatch("[a-f0-9]{32}", str(fields.get("item_id", ""))):
        summary += " · Principle " + fields["item_id"]
    if actor:
        fields.update(actor_id=actor["id"], actor_kind=actor["kind"])
    details = request_details(request)
    if details:
        fields["request"] = details
    message = json.dumps({"source": source, "event": name, **fields}, separators=(",", ":"))
    log_action(logging.INFO, message, summary, request, details)


def ui_event(data, actor, *, request=None):
    name = data.get("event")
    if isinstance(name, str) and name in UI_SIMPLE and len(data) == 1:
        return event(name, actor, source="frontend", request=request)
    if isinstance(name, str) and name in UI_FIELDS:
        key, choices = UI_FIELDS[name]
        value = data.get(key)
        if len(data) == 2 and isinstance(value, str) and (
                value in choices if choices else re.fullmatch("[a-f0-9]{32}", value)):
            return event(name, actor, source="frontend", request=request, **{key: value})
    raise Problem("Invalid UI event")


def operation(path):
    path = path.partition("?")[0]
    if path in ("/", "/api/home"):
        return "home"
    if path.startswith("/api/auth/") and path[10:] in ACCOUNT_ACTIONS:
        return "auth/" + path[10:]
    if re.fullmatch("/api/items/[a-f0-9]{32}/vote", path):
        return "vote"
    if path in ("/api/items", "/api/messages", "/api/ui-events", "/api/profile", "/api/submission",
                "/api/auth/me", "/api/state", "/api/health", "/api/activity"):
        return path[5:]
    return "other"


def rejection(status, path="", *, request=None):
    label = "rate_limited" if status == 429 else "request_failed" if status >= 500 else "request_rejected"
    level = logging.ERROR if status >= 500 else logging.WARNING if status >= 400 and status != 404 else logging.INFO
    route = operation(path)
    details = request_details(request, status)
    summary = label.replace("_", " ").capitalize()
    if not details:
        summary += " · " + route
    if not details or route == "auth/google/callback":
        summary += f" · HTTP {status}"
    message = f"{label} status={status} operation={route} request={json.dumps(details)}"
    log_action(level, message, summary, request, details)


def diagnostic(path, status, *, request=None):
    # Send request diagnostics only to an explicitly enabled DEBUG destination.
    if status >= 300:
        return
    for handler in logger.handlers:
        if isinstance(handler, TelegramHandler) and handler.level == logging.DEBUG:
            summary = "Request" if request else f"Request · {operation(path)} · HTTP {status}"
            handler.handle(logger.makeRecord(logger.name, logging.DEBUG, "", 0, "", (), None,
                                             extra=alert(summary, request_details(request), request, status)))


def failure(label, error, *, request=None):
    kind = type(error).__name__
    details = request_details(request)
    message = f"{label} ({kind}) request={json.dumps(details)}"
    log_action(logging.ERROR, message, f"{label} · {kind}", request, details)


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
    def __init__(self, token, chat, level, stage, project):
        super().__init__(level)
        self.token = token
        self.chat = chat
        self.stage = stage
        self.project = project

    def emit(self, record):
        try:
            icon = "🔴" if record.levelno >= logging.ERROR else "🟠" if record.levelno >= logging.WARNING else "🔵" if record.levelno >= logging.INFO else "⚪"
            context = {"event": getattr(record, "alert", "Application log · check server logs"),
                       **getattr(record, "alert_context", {}), "project": self.project,
                       "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created))}
            prefix = f"{icon} [{self.stage}] {record.levelname} app:"
            line = getattr(record, "access_line", "")
            metadata = json.dumps(context, ensure_ascii=False, separators=(",", ":"))
            text = " ".join(filter(None, (prefix, line, metadata)))
            for part in message_parts(text.replace(self.token, "[REDACTED]")):
                send_message(self.token, self.chat, part)
        except Exception:
            # Provider errors can include the credential-bearing URL. Never log recursively.
            try:
                sys.stderr.write("Telegram delivery failed\n")
            except Exception:
                pass


def runtime_settings(prefix="", client=None):
    keys = {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "IP_BLACKLIST", "TELEGRAM_LOG_LEVEL"}
    if not prefix:
        return {key: os.getenv(key, "") for key in keys}
    if client is None:
        import boto3
        client = boto3.client("ssm")
    names = {prefix + key: key for key in keys}
    result = client.get_parameters(Names=sorted(names), WithDecryption=True)
    settings = {}
    for row in result["Parameters"]:
        key = names[row["Name"]]
        if row["Type"] != ("String" if key == "TELEGRAM_LOG_LEVEL" else "SecureString") or key in settings:
            raise ValueError("Invalid runtime parameter")
        settings[key] = row["Value"]
    if set(result["InvalidParameters"]) != {prefix + key for key in keys - settings.keys()}:
        raise ValueError("Incomplete runtime configuration")
    return {key: value for key, value in settings.items() if value != "REPLACE_ME"}


def configure(settings, *, stage="local", project="Memo"):
    networks = tuple(ip_network(value.strip(), strict=False) for value in settings.get("IP_BLACKLIST", "").split(",") if value.strip())
    for handler in list(logger.handlers):
        if isinstance(handler, TelegramHandler):
            logger.removeHandler(handler)
            handler.close()
    token, chat = settings.get("TELEGRAM_BOT_TOKEN"), settings.get("TELEGRAM_CHAT_ID")
    level = (settings.get("TELEGRAM_LOG_LEVEL") or "INFO").strip().upper()
    if token and chat and level != "OFF":
        if level not in LEVELS:
            sys.stderr.write("Invalid TELEGRAM_LOG_LEVEL, Telegram logging disabled\n")
        else:
            logger.addHandler(TelegramHandler(token, chat, level, stage, project))
    return networks
