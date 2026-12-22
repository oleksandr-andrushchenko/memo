"""Application events contain fixed names, opaque IDs and enumerated values only."""

import json
import logging
import os
import re
import sys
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


def event(name, actor=None, *, source="backend", **fields):
    if actor:
        fields.update(actor_id=actor["id"], actor_kind=actor["kind"])
    logger.info(json.dumps({"source": source, "event": name, **fields}, separators=(",", ":")))


def ui_event(data, actor):
    name = data.get("event")
    if isinstance(name, str) and name in UI_SIMPLE and len(data) == 1:
        return event(name, actor, source="frontend")
    if isinstance(name, str) and name in UI_FIELDS:
        key, choices = UI_FIELDS[name]
        value = data.get(key)
        if len(data) == 2 and isinstance(value, str) and (
                value in choices if choices else re.fullmatch("[a-f0-9]{32}", value)):
            return event(name, actor, source="frontend", **{key: value})
    raise Problem("Invalid UI event")


def rejection(status):
    if status == 429:
        logger.warning("rate_limited")
    elif status >= 500:
        logger.error("request_failed status=%d", status)
    else:
        logger.debug("request_rejected status=%d", status)


class TelegramHandler(logging.Handler):
    def __init__(self, token, chat, level):
        super().__init__(level)
        self.token = token
        self.chat = chat

    def emit(self, record):
        try:
            # Count UTF-16 units without splitting a surrogate pair.
            chunk, size = [], 0
            for char in self.format(record):
                units = 2 if ord(char) > 65535 else 1
                if size + units > 4000:
                    self.send("".join(chunk))
                    chunk, size = [], 0
                chunk.append(char)
                size += units
            if chunk:
                self.send("".join(chunk))
        except Exception:
            print("Telegram delivery failed", file=sys.stderr)

    def send(self, text):
        payload = json.dumps({"chat_id": self.chat, "text": text, "disable_web_page_preview": True}).encode()
        request = urllib.request.Request(f"https://api.telegram.org/bot{self.token}/sendMessage",
                                         data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=2):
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


def configure(settings):
    networks = tuple(ip_network(value.strip(), strict=False) for value in settings.get("IP_BLACKLIST", "").split(",") if value.strip())
    for handler in list(logger.handlers):
        if isinstance(handler, TelegramHandler):
            logger.removeHandler(handler)
    token, chat = settings.get("TELEGRAM_BOT_TOKEN"), settings.get("TELEGRAM_CHAT_ID")
    level = (settings.get("TELEGRAM_LOG_LEVEL") or "WARNING").upper()
    if token and chat and level in ("INFO", "WARNING", "ERROR", "CRITICAL"):
        handler = TelegramHandler(token, chat, level)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        logger.addHandler(handler)
    return networks
