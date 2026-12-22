"""Private participation history, short-lived security records and public counts."""

import re
import time
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from ipaddress import ip_address

ACTIONS = ("proposal_created", "vote_added", "vote_withdrawn")
KINDS = ("human", "agent")
COUNTERS = tuple(f"{kind}_{action}" for kind in KINDS for action in ACTIONS)
RETENTION = 30 * 86400


def client_details(headers, address, *, edge=False):
    """Keep bounded classifications only. All browser claims are unverified."""
    ua = headers.get("User-Agent", "")[:512]
    browser = "Other"
    major = ""
    for name, pattern in (("Edge", r"Edg(?:A|iOS)?"), ("Opera", "OPR"), ("Firefox", "Firefox|FxiOS"),
                          ("Chrome", "Chrome|CriOS"), ("Safari", "Version(?=/[0-9.]+.*Safari/)")):
        match = re.search(rf"(?:{pattern})/(\d{{1,4}})", ua)
        if match:
            browser, major = name, match[1]
            break
    os = next((name for name, pattern in (("Android", "Android"), ("iOS", "iPhone|iPad|iPod"),
               ("Windows", "Windows"), ("ChromeOS", "CrOS"), ("macOS", "Macintosh"), ("Linux", "Linux"))
               if re.search(pattern, ua)), "Other")
    device = "unknown"
    if "iPad" in ua or ("Android" in ua and "Mobile" not in ua):
        device = "tablet"
    elif re.search("Mobile|iPhone|iPod", ua):
        device = "mobile"
    elif os != "Other" and browser != "Other":
        device = "desktop"
    automated = re.search(r"bot\b|crawler|spider|headless|playwright|selenium", ua, re.I)
    client = "automated" if automated else "browser" if browser != "Other" else "api"
    result = {"browser": browser, "major": major, "os": os, "device": device, "client": client}
    language = headers.get("Accept-Language", "").split(",")[0].split(";")[0].split("-")[0].strip().lower()
    if re.fullmatch("[a-z]{2}", language):
        result["language"] = language
    country = headers.get("CloudFront-Viewer-Country", "") if edge else ""
    if re.fullmatch("[A-Z]{2}", country):
        result["country"] = country
    try:
        result["ip"] = str(ip_address(address))
    except ValueError:
        pass
    return result


def security_record(action, client, actor=None, *, event_id=None, timestamp=None):
    timestamp = timestamp or datetime.now(timezone.utc).isoformat()
    row = {"event_id": event_id or uuid.uuid4().hex, "at": timestamp, "action": action,
           "expires_at": int(time.time()) + RETENTION, "client": client}
    if actor:
        row.update(actor_id=actor["id"], kind=actor["kind"])
    return row


def participation(item_id, actor_id, kind, revision, before, delta, client):
    action = {0: "proposal_created", 1: "vote_added", -1: "vote_withdrawn"}[delta]
    after = dict(before)
    after[kind] += delta
    event = {"event_id": uuid.uuid4().hex, "at": datetime.now(timezone.utc).isoformat(),
             "item_id": item_id, "actor_id": actor_id, "kind": kind, "action": action,
             "revision": revision, "before": before, "after": after}
    security = security_record(action, client, {"id": actor_id, "kind": kind},
                               event_id=event["event_id"], timestamp=event["at"]) if client else None
    if security:
        security["item_id"] = item_id
    return event, security


def report(days, period):
    """Only allow aggregate counters into a public response, even for malformed input."""
    buckets = {}
    for day, counts in days:
        key = date.fromisoformat(day).isoformat()
        if period == "week":
            value = date.fromisoformat(day)
            key = (value - timedelta(days=value.weekday())).isoformat()
        elif period == "month":
            key = day[:7]
        bucket = buckets.setdefault(key, Counter())
        for field in COUNTERS:
            bucket[field] += int(counts.get(field, 0))
    return [{"period": key, **buckets[key]} for key in sorted(buckets, reverse=True)]


def reconcile(events, current):
    """Verify ordered transitions against the current proposal counters."""
    if not events or events[0]["action"] != "proposal_created":
        return "incomplete"
    counts = dict.fromkeys(KINDS, 0)
    active = {}
    for revision, event in enumerate(events):
        if (event["revision"] != revision or event["before"] != counts
                or event["item_id"] != events[0]["item_id"] or event["kind"] not in KINDS):
            return "mismatch"
        actor, kind = event["actor_id"], event["kind"]
        if event["action"] == "vote_added" and actor not in active:
            active[actor] = kind
            counts[kind] += 1
        elif event["action"] == "vote_withdrawn" and active.pop(actor, None) == kind:
            counts[kind] -= 1
        elif revision or event["action"] != "proposal_created":
            return "mismatch"
        if counts != event["after"]:
            return "mismatch"
    return "verified" if counts == current else "mismatch"


def analytics_fields(client):
    # Each dimension is counted independently, with no account or event identifiers.
    return [key + "_" + client[key] for key in ("country", "language", "device", "os", "browser", "client")
            if key in client]


def security_summary(rows):
    """Flag patterns for human review. Shared addresses do not establish abuse."""
    actions = Counter()
    voters = {}
    bursts = Counter()
    failures = Counter()
    for row in rows:
        action = row["action"]
        actions[action] += 1
        address = row["client"].get("ip")
        if not address:
            continue
        if action == "vote_added":
            voters.setdefault((address, row["item_id"]), set()).add(row["actor_id"])
            bursts[address, row["at"][:16]] += 1
        elif action == "authentication_failed":
            failures[address] += 1
    return {"events": dict(actions),
            "shared_ip_proposal_pairs": sum(len(accounts) > 1 for accounts in voters.values()),
            "ip_minutes_with_ten_or_more_votes": sum(value >= 10 for value in bursts.values()),
            "ips_with_ten_or_more_auth_failures": sum(value >= 10 for value in failures.values())}
