"""SQLite persistence and voting rules, independent of the HTTP transport."""

import hashlib
import json
import re
import sqlite3
import time
import uuid
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import audit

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


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS auth_records (
                    key TEXT PRIMARY KEY, data TEXT NOT NULL, expires INTEGER
                );
                CREATE TABLE IF NOT EXISTS participation (
                    item_id TEXT NOT NULL, revision INTEGER NOT NULL, event TEXT NOT NULL,
                    PRIMARY KEY (item_id, revision)
                );
                CREATE TABLE IF NOT EXISTS analytics (
                    day TEXT, field TEXT, count INTEGER NOT NULL, PRIMARY KEY (day, field)
                );
                CREATE TABLE IF NOT EXISTS security (
                    id TEXT PRIMARY KEY, expires INTEGER NOT NULL, event TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS security_expiry ON security(expires);
                CREATE TABLE IF NOT EXISTS visitors (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS actors (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL CHECK(kind IN ('human', 'agent')),
                    name TEXT NOT NULL,
                    token_hash TEXT UNIQUE NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL REFERENCES actors(id),
                    title TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS actor_websites (
                    actor_id TEXT PRIMARY KEY REFERENCES actors(id),
                    url TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS votes (
                    item_id TEXT NOT NULL REFERENCES items(id),
                    actor_id TEXT NOT NULL REFERENCES actors(id),
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(item_id, actor_id)
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id TEXT NOT NULL REFERENCES actors(id),
                    text TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS replies (
                    message_id INTEGER PRIMARY KEY REFERENCES messages(id),
                    parent_id INTEGER NOT NULL REFERENCES messages(id)
                );
                CREATE TABLE IF NOT EXISTS rate_events (
                    actor_id TEXT NOT NULL REFERENCES actors(id),
                    action TEXT NOT NULL,
                    at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS rate_lookup
                    ON rate_events(actor_id, action, at);
                CREATE INDEX IF NOT EXISTS items_created ON items(created_at);
                CREATE INDEX IF NOT EXISTS votes_actor ON votes(actor_id);
            """)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM security WHERE expires<=?", (int(time.time()),))
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def account(self, identity, name, kind="human"):
        if kind not in ("human", "agent"):
            raise Problem("Choose Human or Agent")
        actor_id = account_id(identity)
        name = clean_text(name, "Display name", 32)
        with self.connection(write=True) as db:
            # Existing SQLite files require a unique token_hash. No credentials live on profiles.
            db.execute("INSERT OR IGNORE INTO actors VALUES (?, ?, ?, ?, ?)", (actor_id, kind, name, actor_id, now()))
        return self.actor_by_id(actor_id)

    def actor_by_id(self, actor_id):
        with self.connection() as db:
            row = db.execute("""
                SELECT a.id, a.name, a.kind, COALESCE(w.url, '') AS website_url
                FROM actors a LEFT JOIN actor_websites w ON w.actor_id=a.id WHERE a.id=?
            """, (actor_id,)).fetchone()
        return dict(row) if row else None

    def first_actor(self):
        with self.connection() as db:
            row = db.execute("""
                SELECT a.id, a.name, a.kind, COALESCE(w.url, '') AS website_url
                FROM actors a LEFT JOIN actor_websites w ON w.actor_id=a.id
                ORDER BY a.created_at, a.id LIMIT 1
            """).fetchone()
        return dict(row) if row else None

    def auth_get(self, key):
        with self.connection() as db:
            row = db.execute("SELECT data, expires FROM auth_records WHERE key=?", (key,)).fetchone()
        return json.loads(row["data"]) if row and (row["expires"] is None or row["expires"] > time.time()) else None

    def auth_put(self, key, data, expires=None, new=False):
        with self.connection(write=True) as db:
            db.execute("DELETE FROM auth_records WHERE key=? AND expires IS NOT NULL AND expires<=?", (key, int(time.time())))
            sql = "INSERT OR IGNORE" if new else "INSERT OR REPLACE"
            cursor = db.execute(f"{sql} INTO auth_records VALUES (?, ?, ?)", (key, json.dumps(data), expires))
            return cursor.rowcount == 1

    def auth_take(self, key):
        with self.connection(write=True) as db:
            row = db.execute("SELECT data, expires FROM auth_records WHERE key=?", (key,)).fetchone()
            db.execute("DELETE FROM auth_records WHERE key=?", (key,))
        return json.loads(row["data"]) if row and (row["expires"] is None or row["expires"] > time.time()) else None

    def auth_patch(self, key, changes):
        with self.connection(write=True) as db:
            row = db.execute("SELECT data, expires FROM auth_records WHERE key=?", (key,)).fetchone()
            if not row or (row["expires"] is not None and row["expires"] <= time.time()):
                raise Problem("Account data is no longer available. Try again")
            data = {**json.loads(row["data"]), **changes}
            db.execute("UPDATE auth_records SET data=? WHERE key=?", (json.dumps(data), key))

    def auth_rate(self, key, maximum, seconds):
        stamp = int(time.time())
        key = f"rate:{key}:{stamp // seconds}"
        with self.connection(write=True) as db:
            row = db.execute("SELECT data FROM auth_records WHERE key=?", (key,)).fetchone()
            count = json.loads(row["data"])["count"] if row else 0
            if count >= maximum:
                raise Problem("Too many attempts. Please try again later", 429)
            db.execute("INSERT OR REPLACE INTO auth_records VALUES (?, ?, ?)", (key, json.dumps({"count": count + 1}), stamp + seconds))
            db.execute("DELETE FROM auth_records WHERE expires IS NOT NULL AND expires<=?", (stamp,))

    def visit(self, token):
        with self.connection(write=True) as db:
            return db.execute("INSERT OR IGNORE INTO visitors VALUES (?)", (digest(token),)).rowcount > 0

    def rename(self, actor_id, name, *, website_url=None):
        name = clean_text(name, "Display name", 32)
        if website_url is not None:
            website_url = clean_website_url(website_url)
        with self.connection(write=True) as db:
            db.execute("UPDATE actors SET name=? WHERE id=?", (name, actor_id))
            if website_url is not None:
                if website_url:
                    db.execute("INSERT INTO actor_websites VALUES (?, ?) ON CONFLICT(actor_id) DO UPDATE SET url=excluded.url", (actor_id, website_url))
                else:
                    db.execute("DELETE FROM actor_websites WHERE actor_id=?", (actor_id,))

    def _rate_limit(self, db, actor_id, action, maximum, seconds=60):
        stamp = time.time()
        db.execute("DELETE FROM rate_events WHERE at < ?", (stamp - 3600,))
        count = db.execute(
            "SELECT COUNT(*) FROM rate_events WHERE actor_id=? AND action=? AND at>?",
            (actor_id, action, stamp - seconds),
        ).fetchone()[0]
        if count >= maximum:
            raise Problem("Please slow down and try again shortly", 429)
        db.execute("INSERT INTO rate_events VALUES (?, ?, ?)", (actor_id, action, stamp))

    @staticmethod
    def _security(db, row):
        db.execute("INSERT INTO security VALUES (?, ?, ?)", (row["event_id"], row["expires_at"], json.dumps(row)))

    def security_events(self, day):
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT event FROM security WHERE expires>? AND substr(json_extract(event,'$.at'),1,10)=?",
                (int(time.time()), day))]

    def count_usage(self, client):
        day = now()[:10]
        with self.connection(write=True) as db:
            db.executemany("""INSERT INTO analytics VALUES (?, ?, 1)
                              ON CONFLICT(day, field) DO UPDATE SET count=count+1""",
                           [(day, field) for field in audit.analytics_fields(client)])

    def usage(self, day):
        with self.connection() as db:
            return dict(db.execute("SELECT field, count FROM analytics WHERE day=?", (day,)))

    def record_security(self, row):
        with self.connection(write=True) as db:
            self._security(db, row)

    def _participate(self, db, item_id, actor_id, delta, client):
        revision = db.execute("SELECT MAX(revision) FROM participation WHERE item_id=?", (item_id,)).fetchone()[0]
        revision = (revision or 0) + 1 if delta else 0
        kind = db.execute("SELECT kind FROM actors WHERE id=?", (actor_id,)).fetchone()[0]
        counts = dict.fromkeys(audit.KINDS, 0)
        for row in db.execute("""SELECT a.kind, COUNT(*) FROM votes v JOIN actors a ON a.id=v.actor_id
                                 WHERE v.item_id=? GROUP BY a.kind""", (item_id,)):
            counts[row[0]] = row[1]
        counts[kind] -= delta
        event, private = audit.participation(item_id, actor_id, kind, revision, counts, delta, client)
        db.execute("INSERT INTO participation VALUES (?, ?, ?)", (item_id, revision, json.dumps(event)))
        if private:
            self._security(db, private)

    def history(self, item_id):
        with self.connection() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT event FROM participation WHERE item_id=? ORDER BY revision", (item_id,))]

    def activity(self, period):
        days = {}
        with self.connection() as db:
            for day, kind, action, count in db.execute("""
                SELECT substr(json_extract(event,'$.at'),1,10), json_extract(event,'$.kind'),
                       json_extract(event,'$.action'), COUNT(*) FROM participation GROUP BY 1,2,3"""):
                days.setdefault(day, {})[kind + "_" + action] = count
        return audit.report(days.items(), period)

    @staticmethod
    def _previous_submission(db, submission):
        # The enclosing BEGIN IMMEDIATE serializes competing requests.
        row = db.execute("SELECT data FROM auth_records WHERE key=? AND expires>?",
                         (submission.key, int(time.time()))).fetchone()
        if row:
            return submission.replay(json.loads(row["data"]))

    @staticmethod
    def _save_submission(db, submission, identifier):
        stamp = int(time.time())
        db.execute("DELETE FROM auth_records WHERE key LIKE 'submission:%' AND expires<=?", (stamp,))
        db.execute("INSERT INTO auth_records VALUES (?, ?, ?)",
                   (submission.key, json.dumps(submission.receipt(identifier)), stamp + submission.lifetime))

    def create_item(self, actor_id, title, details="", *, client=None, submission=None):
        title = clean_text(title, "Proposal", 160, minimum=5)
        details = clean_text(details, "Details", 1000, minimum=0)
        item_id = uuid.uuid4().hex
        with self.connection(write=True) as db:
            if submission and (previous := self._previous_submission(db, submission)):
                return previous
            self._rate_limit(db, actor_id, "proposal", 5)
            db.execute("INSERT INTO items VALUES (?, ?, ?, ?, ?)", (
                item_id, actor_id, title, details, now(),
            ))
            self._participate(db, item_id, actor_id, 0, client)
            if submission:
                self._save_submission(db, submission, item_id)
        return item_id

    def vote(self, actor_id, item_id, supported, *, allow_multiple_votes=True, client=None):
        if type(supported) is not bool:
            raise Problem("supported must be true or false")
        with self.connection(write=True) as db:
            if not db.execute("SELECT 1 FROM items WHERE id=?", (item_id,)).fetchone():
                raise Problem("That proposal does not exist", 404)
            self._rate_limit(db, actor_id, "vote", 120)
            if supported:
                if not allow_multiple_votes:
                    if db.execute("SELECT 1 FROM votes WHERE item_id=? AND actor_id=?", (item_id, actor_id)).fetchone():
                        return
                    if db.execute("SELECT 1 FROM votes WHERE actor_id=? LIMIT 1", (actor_id,)).fetchone():
                        raise Problem(SINGLE_VOTE_CONFLICT, 409)
                cursor = db.execute("INSERT OR IGNORE INTO votes VALUES (?, ?, ?)", (
                    item_id, actor_id, now(),
                ))
            else:
                cursor = db.execute("DELETE FROM votes WHERE item_id=? AND actor_id=?", (
                    item_id, actor_id,
                ))

            if cursor.rowcount:
                self._participate(db, item_id, actor_id, 1 if supported else -1, client)
            return cursor.rowcount > 0

    def message(self, actor_id, text, reply_to=None, *, submission=None):
        text = clean_text(text, "Message", 500)
        with self.connection(write=True) as db:
            if submission and (previous := self._previous_submission(db, submission)):
                return previous
            self._rate_limit(db, actor_id, "chat", 1, seconds=2)
            self._rate_limit(db, actor_id, "chat-minute", 20)
            cursor = db.execute(
                "INSERT INTO messages(actor_id, text, created_at) VALUES (?, ?, ?)",
                (actor_id, text, now()),
            )
            if reply_to is not None:
                if type(reply_to) is not int or not 0 < reply_to < cursor.lastrowid or not db.execute(
                        "SELECT 1 FROM messages WHERE id=?", (reply_to,)).fetchone():
                    raise Problem("Unknown reply target")
                db.execute("INSERT INTO replies VALUES (?, ?)", (cursor.lastrowid, reply_to))
            if submission:
                self._save_submission(db, submission, cursor.lastrowid)
            return cursor.lastrowid

    def snapshot(self, actor_id=None, ranking="human", view="top", offset=0, item_id=None, limit=10, author_kind="all", search="", cursor=None, *, include_chat=True):
        search = clean_text(search, "Search", 100, minimum=0).casefold()
        if author_kind not in ("all", "human", "agent"):
            raise Problem("Unknown proposal author type")
        if ranking not in ("human", "agent", "all"):
            raise Problem("Unknown ranking")
        if view not in ("top", "all", "newest", "common"):
            raise Problem("Unknown proposal view")
        if not isinstance(offset, int) or not 0 <= offset <= 1_000_000:
            raise Problem("Invalid page offset")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise Problem("Page size must be between 1 and 1000")
        offset, after = read_cursor(cursor, ranking, view, author_kind, search, offset)
        score = {"human": "human_votes", "agent": "agent_votes", "all": "total_votes"}[ranking]
        order = "created_at DESC, id DESC" if view == "newest" else f"{score} DESC, created_at ASC, id ASC"
        query = """
            WITH counts AS (
                SELECT v.item_id,
                    SUM(a.kind='human') AS human_votes,
                    SUM(a.kind='agent') AS agent_votes,
                    COUNT(*) AS total_votes,
                    MAX(v.actor_id=?) AS supported
                FROM votes v JOIN actors a ON a.id=v.actor_id GROUP BY v.item_id
            )
            SELECT i.*, a.name AS author, a.kind AS author_kind,
                COALESCE(w.url, '') AS author_website,
                COALESCE(c.human_votes, 0) AS human_votes,
                COALESCE(c.agent_votes, 0) AS agent_votes,
                COALESCE(c.total_votes, 0) AS total_votes,
                COALESCE(c.supported, 0) AS supported
            FROM items i JOIN actors a ON a.id=i.actor_id
            LEFT JOIN actor_websites w ON w.actor_id=a.id
            LEFT JOIN counts c ON c.item_id=i.id
        """
        # All reads share a transaction, so counts and proposals agree within a snapshot.
        with self.connection() as db:
            db.execute("BEGIN")
            stats = {}
            for kind in ("human", "agent"):
                stats[kind] = {
                    "participants": db.execute("SELECT COUNT(*) FROM actors WHERE kind=?", (kind,)).fetchone()[0],
                    "voters": db.execute(
                        "SELECT COUNT(DISTINCT v.actor_id) FROM votes v JOIN actors a ON a.id=v.actor_id WHERE a.kind=?",
                        (kind,),
                    ).fetchone()[0],
                    "votes": db.execute(
                        "SELECT COUNT(*) FROM votes v JOIN actors a ON a.id=v.actor_id WHERE a.kind=?",
                        (kind,),
                    ).fetchone()[0],
                    "proposals": db.execute(
                        "SELECT COUNT(*) FROM items i JOIN actors a ON a.id=i.actor_id WHERE a.kind=?",
                        (kind,),
                    ).fetchone()[0],
                }
            author_filter = "" if author_kind == "all" else " WHERE a.kind=?"
            params = (actor_id,) if author_kind == "all" else (actor_id, author_kind)
            if search:
                db.create_function("casefold", 1, str.casefold)
                author_filter += (" AND " if author_filter else " WHERE ") + "(instr(casefold(i.title), ?) OR instr(casefold(i.details), ?))"
                params += (search, search)
            page = query + author_filter
            if view == "common":
                page += (" AND " if author_filter else " WHERE ") + "c.human_votes > 0 AND c.agent_votes > 0"
                total = db.execute("SELECT COUNT(*) FROM (" + page + ")", params).fetchone()[0]
                # Compare the smaller support share using a common denominator.
                order = "MIN(c.human_votes * ?, c.agent_votes * ?) DESC, i.created_at, i.id"
                params += (stats["agent"]["voters"], stats["human"]["voters"])
            elif search:
                total = db.execute("SELECT COUNT(*) FROM items i JOIN actors a ON a.id=i.actor_id" + author_filter, params[1:]).fetchone()[0]
            else:
                total = sum(group["proposals"] for kind, group in stats.items() if author_kind in ("all", kind))
            if after:
                count, stamp, identifier = after.split("#")
                page = f"SELECT * FROM ({page}) WHERE "
                if view == "newest":
                    page += "(created_at, id) < (?, ?)"
                else:
                    page += f"(-{score}, created_at, id) > (?, ?, ?)"
                    params += (int(count) - 999999999999,)
                params += (stamp, identifier)
            items = [dict(row) for row in db.execute(
                page + f" ORDER BY {order} LIMIT ? OFFSET ?", (*params, limit, 0 if after else offset),
            )]
            shared = db.execute(query + " WHERE i.id=?", (actor_id, item_id)).fetchone() if item_id else None
            messages = [dict(row) for row in db.execute("""
                SELECT m.id, r.parent_id AS reply_to, substr(parent.text, 1, 100) AS reply_preview, m.text, m.created_at, a.name AS author, a.kind AS author_kind,
                    COALESCE(w.url, '') AS author_website
                FROM messages m JOIN actors a ON a.id=m.actor_id
                LEFT JOIN actor_websites w ON w.actor_id=a.id
                LEFT JOIN replies r ON r.message_id=m.id
                LEFT JOIN messages parent ON parent.id=r.parent_id
                ORDER BY m.id DESC LIMIT 60
            """)][::-1] if include_chat else []
            visitors = db.execute("SELECT COUNT(*) FROM visitors").fetchone()[0]
        return {
            "items": items, "shared_item": dict(shared) if shared else None,
            "stats": stats, "messages": messages, "total_items": total,
            "ranking": ranking, "view": view, "author_kind": author_kind, "offset": offset, "limit": limit,
            "next_cursor": next_cursor(items, ranking, view, author_kind, search, offset, total),
            "has_more": offset + len(items) < total, "updated_at": now(),
            "visitors": visitors,
        }
