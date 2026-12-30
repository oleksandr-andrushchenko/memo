"""Run the complete API contract through HTTP and API Gateway without networking.

Application storage and authentication are real. External identity providers and
the OAuth token exchange are replaced at their service boundaries.
"""

import base64
import io
from http.cookies import SimpleCookie
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from unittest.mock import patch

from app_config import load_config
from auth_helpers import email_code
from app_helpers import api, gateway_request, http_request
from memo.auth import Auth
from memo.store import Store
from domain_models import Problem, digest


class EndpointContract:
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = Store(self.root / "app.sqlite3")
        self.settings = load_config({
            "APP_STAGE": "local", "AUTH_PROVIDER": "local",
            "EMAIL_FILES_DIR": str(self.root / "emails"),
            "ALLOWED_ORIGIN": "https://memo.example", "ALLOWED_HOSTS": "memo.example",
        }, site_file=self.root / "unused.json")
        self.credentials = {"email": "alex@example.test", "password": "a long test password", "name": "Alex", "kind": "agent"}
        # A test must explicitly mock every external-service call it exercises.
        for target in ("memo.auth.urllib.request.urlopen", "memo.auth.Auth.cognito"):
            mock = patch(target, side_effect=AssertionError("Unexpected external-service call"))
            mock.start()
            self.addCleanup(mock.stop)

    def expect(self, method, path, data=None, status=200, headers=None, **kwargs):
        response = self.request(method, path, data, headers=headers, **kwargs)
        self.assertEqual(response.status, status, (method, path, response.body))
        self.assertEqual(response.headers["cache-control"], "no-store")
        if status >= 400:
            self.assertIsInstance(response.body.get("error"), str)
            self.assertTrue(response.body["error"])
        return response

    @staticmethod
    def payload(body):
        if not body:
            return None
        if body.startswith("<!doctype html>"):
            body = body.split('id="initial-state">')[1].split("</script>")[0]
        return json.loads(body)

    def register(self):
        return self.expect("POST", "/api/auth/register", self.credentials)

    def confirm(self):
        return self.expect("POST", "/api/auth/confirm", {
            "email": self.credentials["email"],
            "code": email_code(self.settings["email_files_dir"], self.credentials["email"]),
        })

    def login(self):
        self.register()
        self.confirm()
        return self.expect("POST", "/api/auth/login", self.credentials)

    def bearer(self, login):
        return {"Authorization": "Bearer " + login.body["access_token"]}

    @staticmethod
    def cookie(response, name):
        return next(value.split(";", 1)[0] for value in response.cookies if value.startswith(name + "="))

    def assert_cookie_cleared(self, response, name):
        cookies = SimpleCookie()
        for value in response.cookies:
            cookies.load(value)
        self.assertEqual(cookies[name].value, "")
        self.assertEqual(cookies[name]["max-age"], "0")

    def test_internal_errors_log_only_the_error_type_not_provider_details(self):
        private = "private-provider-token private-callback-code user@example.test"
        with patch.object(self.store, "snapshot", side_effect=RuntimeError(private)), self.assertLogs("app", level="ERROR") as records:
            response = self.request("GET", "/api/state")
        self.assertIn(response.status, (500, 503))
        self.assertNotIn(private, json.dumps(response.body))
        self.assertEqual(records.records[0].context["error_type"], "RuntimeError")
        for value in private.split():
            self.assertNotIn(value, str(records.output) + str(records.records[0].context))

    def test_request_logs_classify_clients_and_explain_unauthorized_requests(self):
        headers = {"User-Agent": "Windows Firefox/127.0 private", "Accept-Language": "en-US",
                   "CloudFront-Viewer-Country": "DE", "Referer": "https://example.org/private"}
        with self.assertLogs("app", "DEBUG") as logs:
            self.expect("GET", "/api/home?q=private", headers=headers)
            self.expect("GET", "/api/private?code=private", headers={"User-Agent": "examplebot"}, status=401)
            self.expect("GET", "/api/auth/me", headers={"Authorization": "Bearer private"}, status=401)
            self.expect("POST", "/api/messages", {}, headers={"Cookie": "memo_session=private"}, status=401)
        home, unknown, token, session = logs.records
        self.assertEqual(home.levelname, "DEBUG")
        self.assertEqual(home.context, {
            "method": "GET", "url": "https://memo.example/api/home",
            "route_name": "home", "client": "browser", "browser": "Firefox",
            "major": "127", "os": "Windows", "device": "desktop", "language": "en",
        })
        self.assertIn('GET https://memo.example/api/{unknown} HTTP/1.1" 401 ', unknown.message)
        self.assertEqual(unknown.context["client"], "automated")
        self.assertEqual(unknown.context["reason"], "sign-in required")
        self.assertEqual(token.context["reason"], "invalid or expired token")
        self.assertEqual(session.context["reason"], "invalid or expired session")
        for record in logs.records:
            self.assertNotIn("country", record.context)
            for hidden in ("private", "127.0.0.1"):
                self.assertNotIn(hidden, record.message + str(record.context))

    def test_access_lines_use_final_status_for_failed_homepage_and_redirects(self):
        with self.assertLogs("app", "DEBUG") as logs:
            with patch.object(self.store, "snapshot", side_effect=Problem("Invalid page")):
                self.expect("GET", "/api/home", status=400)
            self.expect("GET", "/api/auth/google/callback?code=private", status=303)
        rejected, failure, redirected = logs.records
        self.assertIn('/api/home HTTP/1.1" 400 ', rejected.message)
        self.assertEqual(failure.message, "Google sign-in failed")
        self.assertGreaterEqual(failure.context["status"], 400)
        self.assertIn('/api/auth/google/callback HTTP/1.1" 303 ', redirected.message)
        self.assertEqual(redirected.levelname, "DEBUG")
        for record in logs.records:
            self.assertNotIn("private", record.message + str(record.context))

    def test_safe_event_contract_and_temporary_participation_ban(self):
        with self.assertLogs("app", "INFO") as records:
            login = self.login()
            headers = self.bearer(login)
            actor = login.body["user"]["id"]
            self.store.auth_put("ban:" + actor, {"blocked": True}, 4102444800)
            self.expect("POST", "/api/items", {"title": "Secret title"}, headers=headers, status=403)
            self.expect("GET", "/api/state", headers=headers)
            self.store.auth_put("ban:" + actor, {"blocked": True}, 1)
            item = self.expect("POST", "/api/items", {"title": "Secret title"}, headers=headers, status=201).body["id"]
            for _ in range(2):
                self.expect("PUT", f"/api/items/{item}/vote", {"supported": True}, headers=headers)
            self.expect("POST", "/api/ui-events", {"event": "proposal_opened", "item_id": item})
            for data in ({"event": []}, {"event": "chat_opened", "text": "private"}, {"event": "share_clicked", "platform": "private"}):
                self.expect("POST", "/api/ui-events", data, status=400)
        log = " ".join(records.output) + json.dumps([record.context for record in records.records])
        self.assertEqual(log.count("vote_added"), 1)
        self.assertEqual(log.count("proposal_created"), 1)
        self.assertIn("proposal_opened", log)
        for record in records.records:
            if record.context.get("event") in ("proposal_created", "vote_added"):
                self.assertEqual(record.context["url"], f"https://memo.example/#item-{item}")
                for field in ("request", "client", "method", "route_name"):
                    self.assertNotIn(field, record.context)
        for value in ("Secret title", "private", self.credentials["email"], login.body["access_token"]):
            self.assertNotIn(value, log)

    def test_health_and_public_state_need_no_account(self):
        self.assertTrue(self.expect("GET", "/api/health").body["ok"])
        state = self.expect("GET", "/api/state").body
        self.assertIsNone(state["actor"])
        self.assertEqual(state["items"], [])
        self.assertEqual(state["stats"]["votes"], 0)
        self.assertEqual(set(state["stats"]["by_kind"]), {"human", "agent"})
        self.assertIsNone(self.expect("GET", "/api/auth/me").body["user"])

    def test_development_login_selects_first_stored_user_and_issues_normal_session(self):
        first = self.store.account("test:first", "First demo user", "agent")
        second = self.store.account("test:second", "Later demo user")
        login = self.expect("POST", "/api/auth/development-login", {"actor_id": second["id"]})
        self.assertEqual(login.body["user"], first)
        headers = self.bearer(login)
        self.assertEqual(self.expect("GET", "/api/auth/me", headers=headers).body["user"], first)
        self.expect("POST", "/api/items", {"title": "A proposal from the first user."}, headers=headers, status=201)
        self.expect("POST", "/api/auth/logout", {}, headers=headers)
        self.expect("GET", "/api/auth/me", headers=headers, status=401)

    def test_development_login_creates_one_test_user_when_database_is_empty(self):
        self.assertIsNone(self.store.first_actor())
        first = self.expect("POST", "/api/auth/development-login", {})
        second = self.expect("POST", "/api/auth/development-login", {})
        self.assertEqual(first.body["user"], second.body["user"])
        self.assertEqual(first.body["user"]["name"], "Local user")
        self.assertEqual(self.store.first_actor(), first.body["user"])

    def test_development_login_and_its_sessions_are_unavailable_in_production(self):
        login = self.expect("POST", "/api/auth/development-login", {})
        self.google_settings()
        for stage in ("prod", "production", "unknown", ""):
            self.settings["app_stage"] = stage
            with self.subTest(stage=stage):
                denied = self.expect("POST", "/api/auth/development-login", {}, status=404)
                self.assertFalse(denied.cookies)
                self.expect("GET", "/api/auth/me", headers=self.bearer(login), status=401)
                state = self.expect("GET", "/api/state").body
                self.assertFalse(state["auth"]["development_login"])
                self.assertIsNone(state["actor"])

    def test_development_login_works_in_dev_and_test_without_contacting_cognito(self):
        self.google_settings()
        for stage in ("dev", "test"):
            self.settings["app_stage"] = stage
            login = self.expect("POST", "/api/auth/development-login", {})
            self.assertTrue(self.expect("GET", "/api/state").body["auth"]["development_login"])
            self.expect("GET", "/api/auth/me", headers=self.bearer(login))

    def test_home_and_state_do_not_track_visits(self):
        with self.assertNoLogs("app", "INFO"):
            for path in ("/api/state", "/api/home"):
                response = self.expect("GET", path, headers={"Cookie": "memo_visitor=old"})
                self.assertFalse(response.cookies)
                self.assertIsNone(response.body["actor"])
                self.assertNotIn("visitors", response.body)

    def test_ui_events_use_only_a_verified_session_or_bearer(self):
        login = self.login()
        actor = login.body["user"]
        for headers in (self.bearer(login), {"Cookie": self.cookie(login, "memo_session")}, {}, {"Cookie": "memo_session=invalid"}):
            with self.assertLogs("app", "DEBUG") as logs:
                self.expect("POST", "/api/ui-events", {"event": "chat_closed"}, headers=headers)
            action, access = logs.records
            self.assertEqual(action.context["event"], "chat_closed")
            for record in (action, access):
                if headers and headers.get("Cookie") != "memo_session=invalid":
                    self.assertEqual(record.context["actor_id"], actor["id"])
                    self.assertEqual(record.context["actor_kind"], actor["kind"])
                else:
                    self.assertNotIn("actor_id", record.context)
                    self.assertNotIn("actor_kind", record.context)
        for key in ("actor_id", "actor_kind", "user_id", "text"):
            self.expect("POST", "/api/ui-events", {"event": "search_changed", key: "forged"}, status=400)

    def test_register_confirm_login_me_and_logout_revoke_only_that_session(self):
        login = self.login()
        self.assertEqual(login.body["user"]["kind"], "agent")
        self.assertEqual(login.body["token_type"], "Bearer")
        self.assertEqual(login.body["expires_in"], 604800)
        headers = self.bearer(login)
        self.assertIn("SameSite=Lax", login.cookies[0])
        cookie = {"Cookie": self.cookie(login, "memo_session")}
        second = self.expect("POST", "/api/auth/login", self.credentials)
        for auth in (headers, cookie):
            self.assertEqual(self.expect("GET", "/api/auth/me", headers=auth).body["user"], login.body["user"])
        logout = self.expect("POST", "/api/auth/logout", {}, headers=headers)
        self.assertIn("Max-Age=0", " ".join(logout.cookies))
        self.expect("GET", "/api/auth/me", headers=headers, status=401)
        self.assertIsNone(self.expect("GET", "/api/auth/me", headers=cookie).body["user"])
        self.expect("GET", "/api/auth/me", headers=self.bearer(second))
        self.expect("POST", "/api/auth/logout", {})

    def test_registration_validation_duplicate_account_and_unconfirmed_login(self):
        for changes in ({"email": "invalid"}, {"password": "short"}, {"kind": None}, {"kind": "robot"}, {"name": "x" * 33}):
            with self.subTest(changes=changes):
                self.expect("POST", "/api/auth/register", {**self.credentials, **changes}, status=400)
        result = self.register()
        self.assertTrue(result.body["confirmation_required"])
        self.assertNotIn("password", json.dumps(result.body))
        self.assertNotIn("code", result.body)
        self.expect("POST", "/api/auth/register", self.credentials, status=409)
        self.expect("POST", "/api/auth/login", self.credentials, status=403)
        self.expect("POST", "/api/auth/login", {**self.credentials, "password": "incorrect"}, status=401)

    def test_confirmation_resend_wrong_expired_and_replayed_codes(self):
        self.register()
        self.expect("POST", "/api/auth/confirm", {"email": self.credentials["email"], "code": "invalid"}, status=400)
        self.expect("POST", "/api/auth/resend", {"email": self.credentials["email"]})
        self.store.auth_put("confirm:" + digest(self.credentials["email"]), {"hash": digest("123456")}, expires=1)
        self.expect("POST", "/api/auth/confirm", {"email": self.credentials["email"], "code": "123456"}, status=400)
        self.expect("POST", "/api/auth/resend", {"email": self.credentials["email"]})
        code = email_code(self.settings["email_files_dir"], self.credentials["email"])
        self.confirm()
        self.expect("POST", "/api/auth/confirm", {"email": self.credentials["email"], "code": code}, status=400)

    def test_unverified_registration_grants_no_session_or_participation(self):
        registered = self.register()
        self.assertNotIn("access_token", registered.body)
        self.assertFalse(registered.cookies)
        denied = self.expect("POST", "/api/auth/login", self.credentials, status=403)
        self.assertIn("Confirm your email", denied.body["error"])
        self.assertNotIn("access_token", denied.body)
        self.assertFalse(denied.cookies)
        headers = {}
        for method, path, body in (
            ("POST", "/api/items", {"title": "An unverified proposal."}),
            ("PUT", "/api/items/" + "0" * 32 + "/vote", {"supported": True}),
            ("POST", "/api/messages", {"text": "An unverified message."}),
            ("PUT", "/api/profile", {"name": "Unverified"}),
        ):
            with self.subTest(path=path):
                self.expect(method, path, body, headers=headers, status=401)
        state = self.expect("GET", "/api/state", headers=headers).body
        self.assertIsNone(state["actor"])
        self.assertEqual(state["items"], [])
        self.assertEqual(state["messages"], [])
        self.assertEqual(state["stats"]["votes"], 0)
        # The same account can participate as soon as the email is confirmed.
        self.confirm()
        login = self.expect("POST", "/api/auth/login", self.credentials)
        self.expect("POST", "/api/items", {"title": "A verified proposal."}, headers=self.bearer(login), status=201)

    def test_cognito_unverified_email_cannot_obtain_application_session(self):
        self.google_settings()
        attributes = {"UserAttributes": [{"Name": "sub", "Value": "unverified-subject"}, {"Name": "email", "Value": self.credentials["email"]}, {"Name": "email_verified", "Value": "false"}]}

        def provider(operation, **kwargs):
            if operation == "initiate_auth":
                return {"AuthenticationResult": {"AccessToken": "unverified-provider-token"}}
            if operation == "get_user":
                return attributes
            raise AssertionError(operation)

        with patch.object(Auth, "cognito", side_effect=provider):
            response = self.expect("POST", "/api/auth/login", self.credentials, status=403)
        self.assertNotIn("access_token", response.body)
        self.assertFalse(response.cookies)
        self.assertIsNone(self.expect("GET", "/api/auth/me").body["user"])

    def test_password_forgot_reset_preserves_identity_and_invalidates_old_sessions(self):
        login = self.login()
        email = self.credentials["email"]
        self.expect("POST", "/api/auth/password/forgot", {"email": email})
        code = email_code(self.settings["email_files_dir"], email)
        reset = {"email": email, "password": "a different long password", "code": code}
        self.expect("POST", "/api/auth/password/reset", {**reset, "code": "invalid"}, status=400)
        self.expect("POST", "/api/auth/password/reset", {**reset, "password": "short"}, status=400)
        self.expect("POST", "/api/auth/password/reset", reset)
        self.expect("POST", "/api/auth/password/reset", reset, status=400)
        self.expect("GET", "/api/auth/me", headers=self.bearer(login), status=401)
        self.expect("POST", "/api/auth/login", self.credentials, status=401)
        new = self.expect("POST", "/api/auth/login", reset)
        self.assertEqual(new.body["user"], login.body["user"])

    def test_recovery_does_not_reveal_unknown_email_and_validates_input(self):
        for path in ("/api/auth/resend", "/api/auth/password/forgot"):
            self.expect("POST", path, {"email": "unknown@example.test"})
            self.expect("POST", path, {"email": "invalid"}, status=400)
        self.expect("POST", "/api/auth/password/reset", {"email": "unknown@example.test", "password": "a long test password", "code": "123456"}, status=400)

    def test_authenticated_actions_require_account_and_reject_invalid_tokens(self):
        actions = [("PUT", "/api/profile", {"name": "New name"}), ("POST", "/api/items", {"title": "A public proposal."}), ("PUT", "/api/items/" + "0" * 32 + "/vote", {"supported": True}), ("POST", "/api/messages", {"text": "Hello"})]
        for method, path, data in actions:
            for headers in ({}, {"Authorization": "Bearer invalid"}):
                with self.subTest(path=path, headers=headers):
                    self.expect(method, path, data, headers=headers, status=401)
        self.expect("GET", "/api/auth/me", headers={"Authorization": "Basic invalid"}, status=401)

    def test_profile_update_changes_public_authorship_but_not_declaration(self):
        login = self.login()
        headers = self.bearer(login)
        self.expect("POST", "/api/items", {"title": "Publish a monthly progress report."}, headers=headers, status=201)
        self.expect("POST", "/api/messages", {"text": "Here is my suggestion."}, headers=headers, status=201)
        for name in ("", "x" * 33, None):
            self.expect("PUT", "/api/profile", {"name": name}, headers=headers, status=400)
        for invalid in ("javascript:alert(1)", ["https://one.example", "https://two.example"], "https://one.example https://two.example"):
            self.expect("PUT", "/api/profile", {"name": "New name", "website_url": invalid}, headers=headers, status=400)
        website = "https://alex.example/?a=1&b=2"
        self.expect("PUT", "/api/profile", {"name": "New name", "kind": "human", "website_url": website}, headers=headers)
        user = self.expect("GET", "/api/auth/me", headers=headers).body["user"]
        self.assertEqual((user["name"], user["kind"]), ("New name", "agent"))
        self.assertEqual(user["website_url"], website)
        state = self.expect("GET", "/api/state").body
        self.assertEqual(state["items"][0]["author"], "New name")
        self.assertEqual(state["messages"][0]["author"], "New name")
        self.assertEqual(state["items"][0]["author_website"], website)
        self.assertEqual(state["messages"][0]["author_website"], website)

    def test_single_vote_mode_allows_retry_withdrawal_and_switch(self):
        self.settings["site"]["allow_multiple_votes"] = False
        headers = self.bearer(self.login())
        paths = []
        for title in ("Publish a monthly progress report.", "Publish a review schedule."):
            item = self.expect("POST", "/api/items", {"title": title}, headers=headers, status=201).body["id"]
            paths.append(f"/api/items/{item}/vote")
        for _ in range(2):
            self.expect("PUT", paths[0], {"supported": True}, headers=headers)
        self.expect("PUT", paths[1], {"supported": True}, headers=headers, status=409)
        self.expect("PUT", paths[0], {"supported": False}, headers=headers)
        self.expect("PUT", paths[1], {"supported": True}, headers=headers)
        state = self.expect("GET", "/api/state", headers=headers).body
        self.assertFalse(state["config"]["allow_multiple_votes"])
        self.assertEqual(state["stats"]["votes"], 1)

    def test_proposals_votes_withdrawal_chat_and_public_statistics(self):
        headers = self.bearer(self.login())
        item = self.expect("POST", "/api/items", {"title": "Publish a monthly progress report.", "details": "For everyone."}, headers=headers, status=201).body["id"]
        self.assertRegex(item, r"^[a-f0-9]{32}$")
        vote_path = f"/api/items/{item}/vote"
        for _ in range(2):
            self.expect("PUT", vote_path, {"supported": True}, headers=headers)
        message = self.expect("POST", "/api/messages", {"text": "I support this."}, headers=headers, status=201)
        self.assertIn("id", message.body)
        state = self.expect("GET", f"/api/state?item={item}", headers=headers).body
        proposal = state["shared_item"]
        self.assertEqual((proposal["total_votes"], proposal["agent_votes"], proposal["human_votes"], proposal["supported"]), (1, 1, 0, 1))
        self.assertEqual(state["stats"]["votes"], 1)
        self.assertEqual(state["stats"]["voters"], 1)
        self.assertEqual(state["messages"][0]["author_kind"], "agent")
        self.expect("PUT", vote_path, {"supported": False}, headers=headers)
        self.assertEqual(self.expect("GET", "/api/state").body["stats"]["votes"], 0)

    def test_submission_recovery_is_authenticated_scoped_and_does_not_repeat_events(self):
        headers = self.bearer(self.login())
        self.credentials["email"] = "other@example.test"
        other = self.bearer(self.login())
        for path, data, key in (("/api/items", {"title": "Only one principle"}, "a" * 32),
                                ("/api/messages", {"text": "Only one message"}, "b" * 32)):
            request = {**headers, "Idempotency-Key": key}
            self.expect("GET", "/api/submission", headers=request, status=404)
            with patch.object(api, "event") as event:
                created = self.expect("POST", path, data, headers=request, status=201).body
                self.assertEqual(self.expect("POST", path, data, headers=request, status=201).body, created)
                event.assert_called_once()
            self.assertEqual(self.expect("GET", "/api/submission", headers=request).body, created)
            self.expect("GET", "/api/submission", headers={"Idempotency-Key": key}, status=401)
            self.expect("GET", "/api/submission", headers={**other, "Idempotency-Key": key}, status=404)
            self.expect("POST", path, {**data, "extra": 1}, headers=request, status=409)
            self.expect("POST", path, data, headers={**headers, "Idempotency-Key": "bad"}, status=400)
        state = self.expect("GET", "/api/state").body
        self.assertEqual((len(state["messages"]), state["total_items"]), (1, 1))
        self.assertEqual(self.expect("GET", "/api/state?chat=0").body["messages"], [])

    def test_action_validation_missing_item_and_chat_rate_limit(self):
        headers = self.bearer(self.login())
        for body in ({"title": "tiny"}, {"title": "x" * 161}, {"title": "Valid title", "details": "x" * 1001}):
            self.expect("POST", "/api/items", body, headers=headers, status=400)
        for text in ("", "x" * 501, None, "Invalid \ufffd text", "Invalid \ud800 text", "Invalid \x7f text"):
            self.expect("POST", "/api/messages", {"text": text}, headers=headers, status=400)
        item = self.expect("POST", "/api/items", {"title": "A valid proposal."}, headers=headers, status=201).body["id"]
        for supported in ("true", 1, None):
            self.expect("PUT", f"/api/items/{item}/vote", {"supported": supported}, headers=headers, status=400)
        self.expect("PUT", "/api/items/" + "0" * 32 + "/vote", {"supported": True}, headers=headers, status=404)
        self.expect("POST", "/api/messages", {"text": "First message"}, headers=headers, status=201)
        limited = self.expect("POST", "/api/messages", {"text": "Too soon"}, headers=headers, status=429)
        self.assertEqual(limited.headers["retry-after"], "60")

    def test_registration_login_and_proposal_rate_limits_return_retry_header(self):
        headers = self.bearer(self.login())
        for index in range(5):
            self.expect("POST", "/api/items", {"title": f"A valid proposal {index}"}, headers=headers, status=201)
        limited = self.expect("POST", "/api/items", {"title": "One proposal too many"}, headers=headers, status=429)
        self.assertEqual(limited.headers["retry-after"], "60")
        for _ in range(4):
            self.expect("POST", "/api/auth/register", self.credentials, status=409)
        limited = self.expect("POST", "/api/auth/register", self.credentials, status=429)
        self.assertEqual(limited.headers["retry-after"], "60")
        for _ in range(9):
            self.expect("POST", "/api/auth/login", {**self.credentials, "password": "wrong password"}, status=401)
        limited = self.expect("POST", "/api/auth/login", self.credentials, status=429)
        self.assertEqual(limited.headers["retry-after"], "60")

    def test_state_sorting_pagination_deep_links_and_invalid_queries(self):
        headers = self.bearer(self.login())
        items = [self.expect("POST", "/api/items", {"title": f"Proposal number {index}"}, headers=headers, status=201).body["id"] for index in range(3)]
        self.expect("PUT", f"/api/items/{items[1]}/vote", {"supported": True}, headers=headers)
        top = self.expect("GET", "/api/state?view=top&offset=0&limit=1").body
        self.assertEqual(top["items"][0]["id"], items[1])
        self.assertEqual(top["total_items"], 3)
        common = self.expect("GET", "/api/state?view=common").body
        self.assertEqual(common["view"], "common")
        self.assertTrue(all(item["human_votes"] and item["agent_votes"] for item in common["items"]))
        from urllib.parse import quote
        cursor = quote(top["next_cursor"], safe="")
        continued = self.expect("GET", f"/api/state?limit=1&cursor={cursor}").body
        self.assertEqual(continued["offset"], 1)
        self.assertNotEqual(top["items"][0]["id"], continued["items"][0]["id"])
        next_page = self.expect("GET", "/api/state?view=all&offset=1&limit=1").body
        self.assertNotEqual(next_page["items"][0]["id"], items[1])
        newest = self.expect("GET", "/api/state?view=newest&limit=1").body
        self.assertEqual(newest["items"][0]["id"], items[-1])
        shared = self.expect("GET", f"/api/state?limit=1&item={items[0]}").body
        self.assertEqual(shared["shared_item"]["id"], items[0])
        self.assertEqual(self.expect("GET", "/api/state?offset=100").body["items"], [])
        humans = self.expect("GET", "/api/state?author_kind=human").body
        self.assertEqual((humans["items"], humans["total_items"], humans["stats"]["proposals"]), ([], 0, 3))
        agents = self.expect("GET", "/api/state?author_kind=agent&ranking=agent&limit=1").body
        self.assertEqual(agents["items"][0]["id"], items[1])
        human_votes = self.expect("GET", "/api/state?author_kind=agent&ranking=human&limit=1").body
        self.assertEqual(human_votes["items"][0]["id"], items[0])
        self.assertEqual(human_votes["total_items"], 3)
        for query in ("author_kind=invalid", "view=invalid", "ranking=invalid", "offset=-1", "offset=no", "limit=no", "limit=0", "limit=1001"):
            with self.subTest(query=query):
                self.expect("GET", "/api/state?" + query, status=400)

    def test_all_writes_enforce_origin_headers_json_and_size(self):
        for headers, body, status in [
            ({"Origin": "https://evil.example"}, {}, 403),
            ({"X-Memo-Request": ""}, {}, 403),
            ({"Content-Type": "text/plain"}, {}, 415),
            ({}, [], 400), ({}, {"padding": "x" * 8192}, 413),
        ]:
            self.expect("POST", "/api/auth/login", body, headers=headers, status=status)
        for raw, status in ((b"{", 400), (b"\xff", 400), (b"", 413)):
            self.expect("POST", "/api/auth/login", raw=raw, status=status)

    def test_unknown_routes_and_wrong_methods_do_not_mutate(self):
        headers = self.bearer(self.login())
        for method, path in (("GET", "/api/missing"), ("POST", "/api/auth/missing"), ("PUT", "/api/items"), ("POST", "/api/profile"), ("GET", "/api/auth/login")):
            self.expect(method, path, {}, headers=headers, status=404)
        self.assertEqual(self.expect("GET", "/api/state").body["items"], [])

    def google_settings(self):
        self.settings.update(auth_provider="cognito", app_stage="dev", google_enabled=True, cognito_user_pool_id="pool", cognito_client_id="client", cognito_domain="https://auth.example.test", auth_callback_url="https://memo.example/api/auth/google/callback")

    def test_cognito_email_lifecycle_routes_use_mocked_provider(self):
        self.google_settings()
        calls = []

        def provider(operation, **kwargs):
            calls.append((operation, kwargs))
            if operation == "sign_up":
                return {"UserSub": "email-subject"}
            if operation == "initiate_auth":
                return {"AuthenticationResult": {"AccessToken": "provider-token"}}
            if operation == "get_user":
                return {"UserAttributes": [{"Name": "sub", "Value": "email-subject"}, {"Name": "email", "Value": self.credentials["email"]}, {"Name": "email_verified", "Value": "true"}]}
            if operation in ("confirm_sign_up", "resend_confirmation_code", "forgot_password", "confirm_forgot_password"):
                return {}
            raise AssertionError(operation)

        with patch.object(Auth, "cognito", side_effect=provider):
            self.register()
            self.expect("POST", "/api/auth/resend", {"email": self.credentials["email"]})
            self.expect("POST", "/api/auth/confirm", {"email": self.credentials["email"], "code": "123456"})
            login = self.expect("POST", "/api/auth/login", self.credentials)
            self.assertEqual(login.body["user"]["kind"], "agent")
            self.expect("POST", "/api/auth/password/forgot", {"email": self.credentials["email"]})
            self.expect("POST", "/api/auth/password/reset", {**self.credentials, "code": "123456"})
        self.assertEqual([operation for operation, _ in calls], ["sign_up", "resend_confirmation_code", "confirm_sign_up", "initiate_auth", "get_user", "forgot_password", "confirm_forgot_password", "initiate_auth", "get_user"])
        self.assertEqual(calls[0][1]["ClientId"], "client")
        self.assertEqual(calls[2][1]["ConfirmationCode"], "123456")
        self.expect("GET", "/api/auth/me", headers=self.bearer(login), status=401)

    def test_cognito_errors_and_extra_signin_challenge_do_not_issue_session(self):
        self.google_settings()
        for path, status in (("/api/auth/register", 409), ("/api/auth/confirm", 400), ("/api/auth/resend", 429), ("/api/auth/login", 403), ("/api/auth/password/forgot", 429), ("/api/auth/password/reset", 400)):
            with self.subTest(path=path), patch.object(Auth, "cognito", side_effect=Problem("Provider rejected the request", status)):
                response = self.expect("POST", path, {**self.credentials, "code": "123456"}, status=status)
                self.assertFalse(response.cookies)
                self.assertNotIn("access_token", response.body)
        with patch.object(Auth, "cognito", return_value={"ChallengeName": "SOFTWARE_TOKEN_MFA"}):
            self.expect("POST", "/api/auth/login", self.credentials, status=403)

    def test_google_start_disabled_and_invalid_declaration(self):
        self.expect("POST", "/api/auth/google/start", {"kind": "human"}, status=503)
        self.google_settings()
        self.expect("POST", "/api/auth/google/start", {"kind": "unknown"}, status=400)
        self.settings["cognito_domain"] = ""
        self.assertFalse(self.expect("GET", "/api/state").body["auth"]["google_enabled"])
        self.expect("POST", "/api/auth/google/start", {}, status=503)

    def google_callback(self, verified="true"):
        start = self.expect("POST", "/api/auth/google/start", {})
        state = parse_qs(urlsplit(start.body["authorize_url"]).query)["state"][0]
        path = "/api/auth/google/callback?" + urlencode({"code": "provider-code", "state": state})
        attributes = {"UserAttributes": [{"Name": "sub", "Value": "provider-subject"},
                                         {"Name": "email", "Value": "google@example.test"},
                                         {"Name": "email_verified", "Value": verified}]}
        with patch("memo.auth.urllib.request.urlopen", return_value=io.BytesIO(b'{"access_token":"provider-token"}')), \
                patch.object(Auth, "cognito", return_value=attributes):
            return self.expect("GET", path, headers={"Cookie": self.cookie(start, "memo_oauth")}, status=303)

    def test_google_first_visit_requires_profile_then_signs_in_without_another_declaration(self):
        self.google_settings()
        self.settings["app_stage"] = "prod"
        self.assertTrue(self.expect("GET", "/api/state").body["auth"]["google_enabled"])
        callback = self.google_callback()
        self.assertEqual(callback.headers["location"], "/#auth=signup")
        self.assertEqual(len(callback.cookies), 1)
        self.assertIn("HttpOnly", callback.cookies[0])
        signup = {"Cookie": self.cookie(callback, "memo_oauth")}
        self.assertIsNone(self.expect("GET", "/api/auth/me", headers=signup).body["user"])
        path = "/api/auth/google/register"
        profile = {"kind": "agent", "name": "Public name"}
        self.expect("POST", path, profile, status=401)
        self.expect("POST", path, profile, headers={"Cookie": "memo_oauth=wrong"}, status=401)
        self.expect("POST", path, {"name": "Someone"}, headers=signup, status=400)
        self.expect("POST", path, {"kind": "human", "name": " "}, headers=signup, status=400)
        self.assertIsNone(self.store.first_actor())
        login = self.expect("POST", path, profile, headers=signup)
        self.assert_cookie_cleared(login, "memo_oauth")
        self.assertNotIn("access_token", login.body)
        user = login.body["user"]
        self.assertEqual((user["kind"], user["name"]), ("agent", "Public name"))
        session = {"Cookie": self.cookie(login, "memo_session")}
        self.assertEqual(self.expect("GET", "/api/auth/me", headers=session).body["user"], user)
        self.expect("POST", path, profile, headers=signup, status=401)
        self.expect("POST", "/api/auth/logout", {}, headers=session)
        returning = self.google_callback()
        self.assertEqual(returning.headers["location"], "/#auth=success")
        session = {"Cookie": self.cookie(returning, "memo_session")}
        self.assertEqual(self.expect("GET", "/api/auth/me", headers=session).body["user"], user)

    def test_google_signup_rejects_unverified_identity_and_expired_or_disabled_handoff(self):
        self.google_settings()
        rejected = self.google_callback(verified="false")
        self.assertEqual(rejected.headers["location"], "/#auth=error")
        self.assertFalse(any(value.startswith("memo_session=") for value in rejected.cookies))
        signup = {"Cookie": self.cookie(self.google_callback(), "memo_oauth")}
        profile = {"kind": "human", "name": "Public name"}
        self.settings["google_enabled"] = False
        self.expect("POST", "/api/auth/google/register", profile, headers=signup, status=401)
        self.settings["google_enabled"] = True
        with patch("memo.store.time.time", return_value=10**10):
            self.expect("POST", "/api/auth/google/register", profile, headers=signup, status=401)
        self.assertIsNone(self.store.first_actor())

    def test_google_start_callback_session_and_replay_with_mocked_provider(self):
        self.google_settings()
        start = self.expect("POST", "/api/auth/google/start", {"kind": "agent"})
        params = parse_qs(urlsplit(start.body["authorize_url"]).query)
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertEqual(params["identity_provider"], ["Google"])
        binding = {"Cookie": self.cookie(start, "memo_oauth")}
        self.assertIn("SameSite=Lax", start.cookies[0])
        path = "/api/auth/google/callback?" + urlencode({"code": "provider-code", "state": params["state"][0]})
        attributes = {"UserAttributes": [{"Name": "sub", "Value": "provider-subject"}, {"Name": "email", "Value": "google@example.test"}, {"Name": "email_verified", "Value": "true"}]}
        with patch("memo.auth.urllib.request.urlopen", return_value=io.BytesIO(b'{"access_token":"provider-token"}')) as exchange, patch.object(Auth, "cognito", return_value=attributes) as provider:
            callback = self.expect("GET", path, headers=binding, status=303)
            provider.assert_called_once_with("get_user", AccessToken="provider-token")
            self.assertIn(b"code_verifier=", exchange.call_args.args[0].data)
        self.assertEqual(callback.headers["location"], "/#auth=success")
        self.assert_cookie_cleared(callback, "memo_oauth")
        self.assertIn("SameSite=Lax", next(value for value in callback.cookies if value.startswith("memo_session=")))
        user = self.expect("GET", "/api/home", headers={"Cookie": self.cookie(callback, "memo_session")}).body["actor"]
        self.assertEqual(user["kind"], "agent")
        replay = self.expect("GET", path, headers=binding, status=303)
        self.assertEqual(replay.headers["location"], "/#auth=error")
        self.assertFalse(any(value.startswith("memo_session=") for value in replay.cookies))

    def test_google_callback_rejects_missing_state_wrong_browser_and_provider_failure(self):
        self.google_settings()
        missing = self.expect("GET", "/api/auth/google/callback?error=access_denied", status=303)
        self.assertEqual(missing.headers["location"], "/#auth=error")
        start = self.expect("POST", "/api/auth/google/start", {"kind": "human"})
        state = parse_qs(urlsplit(start.body["authorize_url"]).query)["state"][0]
        path = "/api/auth/google/callback?" + urlencode({"code": "code", "state": state})
        wrong = self.expect("GET", path, headers={"Cookie": "memo_oauth=wrong-browser"}, status=303)
        self.assertEqual(wrong.headers["location"], "/#auth=error")
        with patch("memo.auth.urllib.request.urlopen", side_effect=TimeoutError):
            failed = self.expect("GET", path, headers={"Cookie": self.cookie(start, "memo_oauth")}, status=303)
        self.assertEqual(failed.headers["location"], "/#auth=error")
        self.assertFalse(any(value.startswith("memo_session=") for value in failed.cookies))

    def test_google_cancellation_consumes_state_without_exchanging_a_code(self):
        self.google_settings()
        start = self.expect("POST", "/api/auth/google/start", {})
        state = parse_qs(urlsplit(start.body["authorize_url"]).query)["state"][0]
        binding = {"Cookie": self.cookie(start, "memo_oauth")}
        path = "/api/auth/google/callback?" + urlencode({"state": state})
        for query in ("&error=access_denied&code=ignored", "&code=replay"):
            response = self.expect("GET", path + query, headers=binding, status=303)
            self.assertEqual(response.headers["location"], "/#auth=error")
            self.assert_cookie_cleared(response, "memo_oauth")
        self.assertIsNone(self.store.first_actor())


class HTTPEndpointTests(EndpointContract, unittest.TestCase):
    def request(self, method, path, data=None, headers=None, raw=None):
        body = raw if raw is not None else json.dumps(data).encode() if data is not None else b""
        values = {"Host": "memo.example", "Origin": "https://memo.example", "Content-Type": "application/json", "X-Memo-Request": "1", **(headers or {}), "Content-Length": str(len(body))}
        response = http_request(method, path, body, values, self.store, self.settings)
        return SimpleNamespace(status=response.status_code, headers=response.headers,
                               cookies=response.headers.get_list("set-cookie"), body=self.payload(response.text))


class LambdaEndpointTests(EndpointContract, unittest.TestCase):
    def test_blocked_cloudfront_viewer(self):
        from ipaddress import ip_network
        self.settings["blocked"] = (ip_network("2001:db8::/32"),)
        self.expect("GET", "/api/state", headers={"X-Memo-Viewer-IP": "2001:db8::1"}, status=403)
        self.expect("GET", "/api/state", headers={"X-Memo-Viewer-IP": "192.0.2.4"})

    def request(self, method, path, data=None, headers=None, raw=None):
        body = raw if raw is not None else json.dumps(data).encode() if data is not None else b""
        parts = urlsplit(path)
        values = {"host": "memo.example", "origin": "https://memo.example", "content-type": "application/json", "x-memo-request": "1", **{key.lower(): value for key, value in (headers or {}).items()}}
        cookies = values.pop("cookie", "")
        response = gateway_request({"version": "2.0", "rawPath": parts.path, "rawQueryString": parts.query, "headers": values, "requestContext": {"http": {"method": method, "protocol": "HTTP/1.1"}}, "body": base64.b64encode(body).decode(), "isBase64Encoded": True, "cookies": cookies.split("; ") if cookies else []}, self.store, self.settings, homepage=parts.path == "/api/home")
        return SimpleNamespace(status=response["statusCode"], headers={key.lower(): value for key, value in response["headers"].items()}, cookies=response.get("cookies", []), body=self.payload(response["body"]))
