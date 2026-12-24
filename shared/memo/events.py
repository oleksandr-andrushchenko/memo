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
                   "development-login", "logout", "google/start", "google/callback")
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


def alert(summary, details):
    if details:
        summary += f"\n{details['method']} {details['route']}"
        if "reason" in details:
            summary += " · " + details["reason"]
        browser = " ".join(details[key] for key in ("browser", "major") if key in details)
        client = [details.get("client"), browser, details.get("os"), details.get("device")]
        if "country" in details:
            client.append("Country " + details["country"])
        if "language" in details:
            client.append("Language " + details["language"])
        if any(client):
            summary += "\n" + " · ".join(filter(None, client))
        if "request_id" in details:
            summary += "\nRequest ID " + details["request_id"]
    return {"alert": summary}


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
        summary += "\nPrinciple " + fields["item_id"]
    if actor:
        fields.update(actor_id=actor["id"], actor_kind=actor["kind"])
    details = request_details(request)
    if details:
        fields["request"] = details
    logger.info(json.dumps({"source": source, "event": name, **fields}, separators=(",", ":")),
                extra=alert(summary, details))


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
    if path in ("/api/items", "/api/messages", "/api/ui-events", "/api/profile", "/api/session",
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
    summary += f" · HTTP {status}"
    logger.log(level, "%s status=%d operation=%s request=%s", label, status, route, json.dumps(details),
               extra=alert(summary, details))


def diagnostic(path, status, *, request=None):
    # Send request diagnostics only to an explicitly enabled DEBUG destination.
    if status >= 400:
        return
    for handler in logger.handlers:
        if isinstance(handler, TelegramHandler) and handler.level == logging.DEBUG:
            summary = f"Request · {operation(path)} · HTTP {status}"
            handler.handle(logger.makeRecord(logger.name, logging.DEBUG, "", 0, "", (), None,
                                             extra=alert(summary, request_details(request))))


def failure(label, error, *, request=None):
    kind = type(error).__name__
    details = request_details(request)
    logger.error("%s (%s) request=%s", label, kind, json.dumps(details), extra=alert(f"{label} · {kind}", details))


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
        self.label = f"{project} [{stage}]"

    def emit(self, record):
        try:
            icon = "🔴" if record.levelno >= logging.ERROR else "🟠" if record.levelno >= logging.WARNING else "🔵" if record.levelno >= logging.INFO else "⚪"
            stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(record.created))
            summary = getattr(record, "alert", "Application log · check server logs")
            text = f"{icon} {self.label} · {record.levelname}\n{summary}\n{stamp}"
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
