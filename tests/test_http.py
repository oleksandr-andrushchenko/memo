import http.client
import html
import io
import json
import re
import tempfile
import unittest
import uuid
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from app_config import load_config

from memo.server import Handler
from memo.store import Store, digest
from memo.auth import Auth
from auth_helpers import email_code


class MemorySocket:
    """Exercise the actual HTTP parser/handler without requiring network access."""

    def __init__(self, incoming):
        self.incoming = io.BytesIO(incoming)
        self.outgoing = bytearray()

    def makefile(self, *args, **kwargs):
        return self.incoming

    def sendall(self, data):
        self.outgoing.extend(data)

    def settimeout(self, timeout):
        pass


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.directory.name) / "http.sqlite3")
        cls.auth = Auth(cls.store, {"auth_provider": "local", "app_stage": "local", "email_files_dir": str(Path(cls.directory.name) / "emails")})
        cls.server = SimpleNamespace(
            store=cls.store, allowed_hosts={"localhost:8000"},
            config={**load_config({}, Path(__file__).with_name("site-config.json"))["site"], "mode": "local", "public_url": "", "support_url": ""},
            auth=cls.auth,
        )

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def request(self, method, path, data=None, headers=None):
        request_headers = {"Host": "localhost:8000", "Content-Type": "application/json", "X-Memo-Request": "1"}
        request_headers.update(headers or {})
        body = json.dumps(data).encode() if data is not None else b""
        request_headers["Content-Length"] = str(len(body))
        head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{key}: {value}\r\n" for key, value in request_headers.items()) + "\r\n"
        transport = MemorySocket(head.encode() + body)
        Handler(transport, ("127.0.0.1", 12345), self.server)
        response = http.client.HTTPResponse(MemorySocket(bytes(transport.outgoing)), method=method)
        response.begin()
        raw = response.read()
        parsed = json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw
        return response, parsed

    def session(self, kind="human"):
        email = f"{uuid.uuid4().hex}@example.test"
        password = "test password with spaces"
        response, _ = self.request("POST", "/api/auth/register", {"email": email, "password": password, "kind": kind})
        self.assertEqual(response.status, 200)
        self.request("POST", "/api/auth/confirm", {"email": email, "code": email_code(self.auth.settings["email_files_dir"], email)})
        response, data = self.request("POST", "/api/auth/login", {"email": email, "password": password})
        self.assertEqual(response.status, 200)
        cookie = response.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        return {"Cookie": cookie.split(";")[0]}, data["user"]

    def test_declared_agent_contributions_and_votes_are_publicly_labeled(self):
        headers, actor = self.session("agent")
        self.assertEqual(actor["kind"], "agent")
        _, item = self.request("POST", "/api/items", {"title": "An agent suggests a clear commitment."}, headers)
        self.request("PUT", f"/api/items/{item['id']}/vote", {"supported": True}, headers)
        self.request("POST", "/api/messages", {"text": "A message from a self-declared agent."}, headers)
        response, snapshot = self.request("GET", f"/api/state?item={item['id']}")
        self.assertEqual(response.status, 200)
        self.assertEqual(snapshot["shared_item"]["author_kind"], "agent")
        self.assertEqual(snapshot["shared_item"]["agent_votes"], 1)
        self.assertEqual(snapshot["messages"][-1]["author_kind"], "agent")
        self.assertEqual(snapshot["stats"]["by_kind"]["agent"]["votes"], 1)

    def test_browser_propose_vote_chat_and_session_reuse(self):
        headers, actor = self.session()
        response, again = self.request("GET", "/api/auth/me", headers=headers)
        self.assertEqual(again["user"]["id"], actor["id"])
        self.assertIsNone(response.getheader("Set-Cookie"))
        response, item = self.request("POST", "/api/items", {"title": "A clear commitment from the browser."}, headers)
        self.assertEqual(response.status, 201)
        for _ in range(2):
            response, _ = self.request("PUT", f"/api/items/{item['id']}/vote", {"supported": True}, headers)
            self.assertEqual(response.status, 200)
        response, _ = self.request("POST", "/api/messages", {"text": "Hello from the browser."}, headers)
        self.assertEqual(response.status, 201)
        _, snapshot = self.request("GET", f"/api/state?item={item['id']}", headers=headers)
        self.assertEqual(snapshot["shared_item"]["total_votes"], 1)
        self.assertEqual(snapshot["actor"]["id"], actor["id"])
        self.assertTrue(any(message["text"] == "Hello from the browser." for message in snapshot["messages"]))
        response, body = self.request("GET", "/", headers=headers)
        page = body.decode()
        initial = json.loads(re.search(r'id="initial-state">(.*?)</script>', page, re.DOTALL)[1])
        self.assertEqual(initial["actor"], actor)
        self.assertIn("memo_visitor=", response.getheader("Set-Cookie"))
        self.assertEqual(next(entry for entry in initial["items"] if entry["id"] == item["id"])["supported"], 1)
        self.assertRegex(page, r'<span class="vote-caption\b[^"\n]*">Voted</span>')
        self.assertNotIn(headers["Cookie"].split("=", 1)[1], page)
        self.assertEqual(response.getheader("Cache-Control"), "no-store")

    def test_browser_and_api_token_share_one_account_and_legacy_tokens_are_rejected(self):
        browser, user = self.session()
        token = browser["Cookie"].split("=", 1)[1]
        headers = {"Authorization": f"Bearer {token}"}
        response, result = self.request("POST", "/api/items", {"title": "An API proposal using the same account.", "kind": "agent"}, headers)
        self.assertEqual(response.status, 201)
        _, snapshot = self.request("GET", f"/api/state?item={result['id']}", headers=headers)
        self.assertEqual(snapshot["shared_item"]["author_kind"], "human")
        self.assertEqual(snapshot["actor"]["id"], user["id"])
        self.request("PUT", f"/api/items/{result['id']}/vote", {"supported": True}, headers)
        self.request("PUT", f"/api/items/{result['id']}/vote", {"supported": True}, browser)
        _, snapshot = self.request("GET", f"/api/state?item={result['id']}", headers=headers)
        self.assertEqual(snapshot["shared_item"]["total_votes"], 1)
        legacy = "legacy-profile-token-never-a-session"
        with self.store.connection(write=True) as db:
            db.execute("UPDATE actors SET token_hash=? WHERE id=?", (digest(legacy), user["id"]))
        response, _ = self.request("GET", "/api/state", headers={"Authorization": f"Bearer {legacy}"})
        self.assertEqual(response.status, 401)

    def test_unauthenticated_writes_and_invalid_bearer_are_rejected(self):
        response, _ = self.request("POST", "/api/items", {"title": "This request has no identity."})
        self.assertEqual(response.status, 401)
        response, _ = self.request("GET", "/api/state", headers={"Authorization": "Bearer invalid"})
        self.assertEqual(response.status, 401)

    def test_no_public_agent_enrollment_or_kind_switch(self):
        headers, _ = self.session()
        response, _ = self.request("POST", "/api/session", {"kind": "agent"}, headers)
        self.assertEqual(response.status, 404)
        response, _ = self.request("POST", "/api/agents", {}, headers)
        self.assertEqual(response.status, 404)

    def test_cross_origin_and_missing_custom_header_are_rejected(self):
        response, _ = self.request("POST", "/api/auth/login", {}, {"Origin": "https://untrusted.example"})
        self.assertEqual(response.status, 403)
        response, _ = self.request("POST", "/api/auth/login", {}, {"X-Memo-Request": ""})
        self.assertEqual(response.status, 403)
        response, _ = self.request("GET", "/api/state", headers={"Host": "untrusted.example"})
        self.assertEqual(response.status, 403)

    def test_static_files_security_headers_and_no_file_disclosure(self):
        for path in ("/", "/styles.css", "/scripts.js", "/share.mjs", "/feed.mjs", "/auth.mjs", "/forms.mjs", "/favicon.svg"):
            response, body = self.request("GET", path)
            self.assertEqual(response.status, 200, path)
            self.assertTrue(body)
            self.assertIn("script-src 'self'", response.getheader("Content-Security-Policy"))
        for path in ("/../AGENTS.md", "/.local/memo.sqlite3", "/.aws/credentials", "/README.md"):
            response, _ = self.request("GET", path)
            self.assertEqual(response.status, 404)

    def test_global_privacy_control_is_scoped_to_each_homepage_request(self):
        for path in ("/", "/api/home"):
            for signal in ("1", "0", ""):
                response, body = self.request("GET", path, headers={"Sec-GPC": signal} if signal else {})
                self.assertEqual(response.status, 200)
                self.assertEqual(b'id="cookie-alert" data-gpc' in body, signal == "1")
                self.assertIn("no-store", response.getheader("Cache-Control"))

    def test_only_production_cloudfront_allows_google_analytics(self):
        response, _ = self.request("GET", "/")
        policy = response.getheader("Content-Security-Policy")
        directives = dict(part.strip().split(" ", 1) for part in policy.split(";") if part.strip())
        for name in ("connect-src", "script-src", "style-src", "font-src"):
            self.assertEqual(directives[name].split(), ["'self'"])
        root = Path(__file__).resolve().parents[1]
        self.assertIn(f'"{policy}"', (root / "web-lambda/nginx.conf").read_text())
        cloudfront = (root / "cf.yml").read_text()
        production, other = re.findall(r'"(default-src[^"\n]+)"', cloudfront)
        self.assertEqual(other, policy)
        self.assertIn("script-src 'self' https://www.googletagmanager.com https://www.clarity.ms https://scripts.clarity.ms;", production)
        self.assertIn("https://*.clarity.ms https://c.bing.com; object-src", production)
        self.assertIn("connect-src 'self' https://*.google-analytics.com", production)

    def test_initial_html_allows_late_web_fonts_to_replace_fallbacks(self):
        _, page = self.request("GET", "/")
        self.assertNotIn(b"fonts.googleapis.com", page)
        for family in ("jost", "source-sans-3"):
            url = f"/vendor/{family}-latin.woff2"
            self.assertIn(url.encode(), page)
            response, body = self.request("GET", url)
            self.assertEqual(response.getheader("Content-Type"), "font/woff2")
            self.assertTrue(body.startswith(b"wOF2"))
        _, css = self.request("GET", "/vendor/fonts.css")
        self.assertIn(b"font-display: swap", css)

    def test_initial_html_already_contains_the_api_heading_and_description(self):
        config = {**self.server.config, "title": "A & B: shared commitments", "purpose": "Agree on <clear> next steps"}
        with patch.object(self.server, "config", config):
            response, page = self.request("GET", "/")
            self.assertEqual(response.status, 200)
            _, state = self.request("GET", "/api/state")
        markup = page.decode()
        self.assertIn(f'<h1 class="mb-0" id="memo-title">{html.escape(state["config"]["title"])}</h1>', markup)
        self.assertIn(f'id="memo-purpose">{html.escape(state["config"]["purpose"])}</p>', markup)

    def test_initial_html_contains_anonymous_default_results_before_any_api_request(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / "static.sqlite3")
            author = store.account("test:public", "Public author")
            item = store.create_item(author["id"], "Visible before JavaScript loads.")
            store.vote(author["id"], item, True)
            with patch.object(self.server, "store", store):
                head, _ = self.request("HEAD", "/")
                self.assertIsNone(head.getheader("Set-Cookie"))
                self.assertEqual(store.snapshot()["visitors"], 0)
                response, body = self.request("GET", "/")
                visitor = response.getheader("Set-Cookie").split(";", 1)[0]
                self.assertTrue(visitor.startswith("memo_visitor="))
                self.request("GET", "/", headers={"Cookie": visitor})
                self.assertEqual(store.snapshot()["visitors"], 1)
        self.assertEqual(response.status, 200)
        page = body.decode()
        self.assertIn('id="item-' + item + '"', page)
        self.assertIn("Visible before JavaScript loads.", page)
        self.assertRegex(page, r'<span class="vote-count\b[^"\n]*">1</span>')
        self.assertIn('aria-pressed="false"', page)

    def test_request_validation(self):
        for data in ([], "text", 123):
            response, _ = self.request("POST", "/api/auth/login", data)
            self.assertEqual(response.status, 400)
        response, _ = self.request("POST", "/api/auth/login", {}, {"Content-Type": "text/plain"})
        self.assertEqual(response.status, 415)
        response, _ = self.request("POST", "/api/auth/login", {"padding": "x" * 9000})
        self.assertEqual(response.status, 413)
        response, _ = self.request("GET", "/api/state?offset=no")
        self.assertEqual(response.status, 400)
        for value in ("no", "0", "-1", "1001"):
            response, _ = self.request("GET", f"/api/state?limit={value}")
            self.assertEqual(response.status, 400)


if __name__ == "__main__":
    unittest.main()
