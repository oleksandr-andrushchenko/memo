"""Submission receipts, ranking cursors and validation shared by both stores."""

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlsplit

SINGLE_VOTE_CONFLICT = "Withdraw your current vote before voting for another proposal"


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Submission:
    """One actor's retryable POST. Persist only a fingerprint and the resulting ID."""

    lifetime = 24 * 60 * 60

    def __init__(self, actor_id, token, path, data):
        self.key = self.storage_key(actor_id, token)
        payload = json.dumps([path, data], sort_keys=True, separators=(",", ":"))
        self.fingerprint = digest(payload)
        self.replayed = False

    @staticmethod
    def storage_key(actor_id, token):
        if not token or not re.fullmatch("[a-f0-9]{32}", token):
            raise Problem("Invalid Idempotency-Key")
        return f"submission:{actor_id}:{token}"

    def replay(self, receipt):
        if receipt["fingerprint"] != self.fingerprint:
            raise Problem("This submission ID was already used for a different request", 409)
        self.replayed = True
        return receipt["id"]

    def receipt(self, identifier):
        return {"id": identifier, "fingerprint": self.fingerprint}


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def account_id(identity):
    return digest(identity)[:32]


def page_key(item, ranking):
    score = "total_votes" if ranking == "all" else ranking + "_votes"
    count = 0 if ranking == "newest" else int(item[score])
    return f"{999999999999 - count:012d}#{item['created_at']}#{item['id']}"


def read_cursor(cursor, ranking, view, author_kind, search, offset):
    if not cursor:
        return offset, None
    prefix = f"{ranking}:{view}:{author_kind}:"
    if offset or search or view == "common" or not isinstance(cursor, str) or not cursor.startswith(prefix):
        raise Problem("Invalid page cursor")
    match = re.fullmatch(r"([0-9]{1,7}):([0-9]{12}#[0-9T:.+-]{19,40}#[a-f0-9]{32})", cursor[len(prefix):])
    if not match or int(match[1]) > 1_000_000:
        raise Problem("Invalid page cursor")
    return int(match[1]), match[2]


def next_cursor(items, ranking, view, author_kind, search, offset, total):
    end = offset + len(items)
    if not items or end >= total or search or view == "common":
        return None
    key = page_key(items[-1], "newest" if view == "newest" else ranking)
    return f"{ranking}:{view}:{author_kind}:{end}:{key}"


def clean_text(value, label, maximum, minimum=1):
    if not isinstance(value, str):
        raise Problem(f"{label} must be text")
    value = value.strip()
    if not minimum <= len(value) <= maximum:
        raise Problem(f"{label} must be {minimum}–{maximum} characters")
    if any(character == "\ufffd" or unicodedata.category(character) == "Cs"
           or (unicodedata.category(character) == "Cc" and character not in "\n\t")
           for character in value):
        raise Problem(f"{label} contains unsupported characters")
    return value


def now():
    return datetime.now(timezone.utc).isoformat()


def clean_website_url(value):
    url = clean_text(value, "Website URL", 2048, minimum=0)
    if not url:
        return ""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme in ("http", "https") and parsed.hostname
                and parsed.username is None and parsed.password is None
                and (parsed.port is None or parsed.port > 0)
                and not any(char in parsed.hostname for char in '%<>"{}|^,')
                and "\\" not in url and not any(char.isspace() for char in url)):
            return url
    except ValueError:
        pass
    raise Problem("Enter one valid HTTP or HTTPS website URL")
