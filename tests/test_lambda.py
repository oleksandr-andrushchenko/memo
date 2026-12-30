import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app_config
from app_config import load_config
from ip_blacklist import load_blacklist
from app_helpers import api, gateway_request, web
from app_logging import configure_logging, logger
from memo.store import Store
from auth_helpers import email_code


class LambdaTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = Store(Path(self.directory.name) / "lambda.sqlite3")
        self.settings = load_config({"APP_STAGE": "local", "AUTH_PROVIDER": "local", "EMAIL_FILES_DIR": str(Path(self.directory.name) / "emails"), "ALLOWED_ORIGIN": "https://memo.example"}, site_file=Path(self.directory.name) / "unused.json")

    def login(self):
        data = {"email": "lambda@example.test", "password": "a long local password", "kind": "human"}
        self.request("POST", "/api/auth/register", data)
        self.request("POST", "/api/auth/confirm", {"email": data["email"], "code": email_code(self.settings["email_files_dir"], data["email"])})
        return self.request("POST", "/api/auth/login", data)

    def request(self, method, path, data=None, cookies=None, headers=None, encoded=False):
        raw = json.dumps(data) if data is not None else ""
        event = {
            "version": "2.0", "rawPath": path, "rawQueryString": "",
            "headers": {"host": "api.execute-api.example", "content-type": "application/json", "x-memo-request": "1", "origin": "https://memo.example", **(headers or {})},
            "requestContext": {"http": {"method": method}},
            "body": base64.b64encode(raw.encode()).decode() if encoded else raw,
            "isBase64Encoded": encoded, "cookies": cookies or [],
        }
        response = gateway_request(event, self.store, self.settings, homepage=path == "/api/home")
        return response, None if path == "/api/home" else json.loads(response["body"])

    def test_private_settings_load_once_when_applications_start(self):
        from lambda_adapter import make_handler
        from request_middleware import register_request_middleware
        from web import Application

        self.addCleanup(configure_logging, {})
        self.addCleanup(app_config.get_config.cache_clear)
        app_config.get_config.cache_clear()
        with patch("app_config.runtime_settings", return_value={"IP_BLACKLIST": "192.0.2.1"}) as read:
            app = Application()
            register_request_middleware(app)
            app.get("/probe", name="probe")(lambda request: {"ok": True})
            handler = make_handler(app)
            read.assert_called_once()
            with patch("request_middleware.get_store", return_value=self.store):
                for peer, expected in (("192.0.2.1", 403), ("192.0.2.2", 200), ("192.0.2.1", 403)):
                    event = {"rawPath": "/probe", "requestContext": {"http": {"sourceIp": peer}}}
                    self.assertEqual(handler(event, None)["statusCode"], expected)
            read.assert_called_once()

    def test_startup_failure_does_not_cache_an_unprotected_configuration(self):
        self.addCleanup(app_config.get_config.cache_clear)
        app_config.get_config.cache_clear()
        with patch("app_config.runtime_settings", side_effect=[TimeoutError("secret"), {}]) as read:
            with self.assertLogs("app", level="ERROR") as logs, self.assertRaisesRegex(RuntimeError, "configuration unavailable"):
                app_config.get_config()
            self.assertNotIn("secret", str(logs.output))
            self.assertEqual(app_config.get_config()["blocked"], ())
            self.assertEqual(read.call_count, 2)

    def test_alerts_cover_new_visitors_auth_and_only_changed_votes(self):
        self.addCleanup(configure_logging, {})
        with patch("notifications.send_message") as send:
            configure_logging({"TELEGRAM_BOT_TOKEN": "fake", "TELEGRAM_CHAT_ID": "testing"})
            visit, _ = self.request("GET", "/api/home")
            self.request("GET", "/api/home", cookies=[visit["cookies"][0].split(";")[0]])
            response, _ = self.login()
            cookies = [response["cookies"][0].split(";")[0]]
            _, item = self.request("POST", "/api/items", {"title": "Private example"}, cookies)
            for support in (True, True, False, False):
                self.request("PUT", "/api/items/" + item["id"] + "/vote", {"supported": support}, cookies)
            self.request("POST", "/api/messages", {"text": "Private message"}, cookies)
            self.request("POST", "/api/ui-events", {"event": "statistics_opened"})
            self.request("POST", "/api/auth/logout", {}, cookies)
            self.request("GET", "/api/state")
            alerts = [call.args[-1] for call in send.call_args_list]
            for label in ("New browser visitor", "Account registered", "Email confirmed", "Signed in", "Principle proposed",
                          "Vote added", "Vote withdrawn", "Chat message posted", "Statistics opened", "Signed out"):
                self.assertEqual(sum(label in text for text in alerts), 1, label)
            self.assertEqual(len(alerts), 10)
            self.assertTrue(all(len(text.splitlines()) == 1 for text in alerts))
            self.assertTrue(all(text.count("https://memo.example/") == 1 for text in alerts))
            self.assertTrue(all(text.startswith("🔵 [local] INFO app: ") for text in alerts))
            contexts = [json.loads(text[text.index("{"):]) for text in alerts]
            self.assertEqual(contexts[3], {"method": "email", "actor_kind": "human", "url": "https://memo.example/"})
            for alert in alerts[4:7]:
                self.assertEqual(alert.count(item["id"]), 1)
                self.assertEqual(json.loads(alert[alert.index("{"):])["url"], "https://memo.example/#item-" + item["id"])
            self.assertEqual(contexts[7], {"actor_kind": "human", "url": "https://memo.example/"})
            for hidden in ("actor_id", "message_id", "/api/", "request", '"source"', '"event"', " · "):
                self.assertNotIn(hidden, str(alerts))
            for private in ("Private", "example.test", cookies[0]):
                self.assertNotIn(private, str(alerts))

    def test_telegram_visitor_uses_public_url_and_trusted_client_details(self):
        self.settings["edge_secret"] = "private-origin"
        self.addCleanup(configure_logging, {})
        configure_logging({"TELEGRAM_BOT_TOKEN": "fake", "TELEGRAM_CHAT_ID": "testing"}, stage="prod")
        request = {
            "rawPath": "/api/home", "rawQueryString": "code=private",
            "headers": {"x-memo-origin": "private-origin", "cloudfront-viewer-country": "CA",
                        "x-memo-viewer-ip": "192.0.2.5", "user-agent": "Android Mobile Chrome/120.3 private",
                        "accept-language": "fr-CA", "x-request-id": "private", "host": "private.example",
                        "referer": "https://private.example/?code=private"},
            "requestContext": {"http": {"method": "GET", "protocol": "HTTP/1.1", "sourceIp": "192.0.2.6"}, "requestId": "gateway-123="},
        }
        with patch("notifications.send_message") as send, patch.object(logger, "handle", wraps=logger.handle) as logged:
            gateway_request(request, self.store, self.settings, homepage=True)
            context = logged.call_args.args[0].context
            self.assertEqual(context["event"], "visitor_added")
            self.assertEqual(context["gateway_request_id"], "gateway-123=")
            self.assertEqual(context["route_name"], "home")
            self.assertEqual(context["url"], "https://memo.example/")
            self.assertNotIn("192.0.2.", str(context))
            self.assertNotIn("private", str(context))
            request.update(rawPath="/api/private", headers={"cloudfront-viewer-country": "CA"})
            request["requestContext"]["requestId"] = "private\nspoof"
            request["requestContext"]["http"]["protocol"] = 'HTTP/1.1"\nprivate'
            gateway_request(request, self.store, self.settings)
        visitor, warning = [call.args[-1] for call in send.call_args_list]
        self.assertEqual(visitor, '🔵 [prod] INFO app: New browser visitor {"method": "GET", "url": "https://memo.example/", '
                         '"browser": "Chrome", "major": "120", "os": "Android", "device": "mobile", "language": "fr", "country": "CA"}')
        self.assertEqual(warning, '🟠 [prod] WARNING app: - - "GET https://memo.example/api/{unknown} -" 401 - "-" "-" '
                         '{"client": "api", "reason": "sign-in required"}')
        for hidden in ('"country"', "Chrome", "request_id", "\n"):
            self.assertNotIn(hidden, warning)
        for hidden in ("private", "192.0.2.", "code="):
            self.assertNotIn(hidden, visitor + warning)

    def test_debug_request_uses_only_a_safe_configured_origin(self):
        self.addCleanup(configure_logging, {})
        configure_logging({"TELEGRAM_BOT_TOKEN": "fake", "TELEGRAM_CHAT_ID": "testing", "TELEGRAM_LOG_LEVEL": "DEBUG"})
        with patch("notifications.send_message") as send:
            self.settings["site"]["public_url"] = "https://public.example/"
            self.request("GET", "/api/health")
            self.settings["site"]["public_url"] = "https://private@example.test/?code=private"
            self.request("GET", "/api/health", headers={"host": "private.example"})
        first, second = [call.args[-1] for call in send.call_args_list]
        self.assertEqual(first, '⚪ [local] DEBUG app: - - "GET https://public.example/api/health -" 200 - "-" "-" {"client": "api"}')
        self.assertEqual(second, '⚪ [local] DEBUG app: - - "GET https://memo.example/api/health -" 200 - "-" "-" {"client": "api"}')
        self.assertNotIn("private", second)

    def test_access_alerts_include_the_request_once_and_preserve_safe_error_details(self):
        self.addCleanup(configure_logging, {})
        configure_logging({"TELEGRAM_BOT_TOKEN": "fake", "TELEGRAM_CHAT_ID": "testing"}, stage="prod")
        headers = {"user-agent": "Windows Firefox/127.0 private", "accept-language": "en-US"}
        with patch("notifications.send_message") as send:
            self.request("POST", "/api/messages", {}, headers=headers)
            with patch.object(self.store, "snapshot", side_effect=RuntimeError("private")):
                self.request("GET", "/api/state", headers=headers)
            response = gateway_request({"rawPath": "/api/auth/google/callback", "headers": headers,
                                        "rawQueryString": "code=private&state=private"}, self.store, self.settings)
            self.assertEqual(response["statusCode"], 303)
        warning, error, callback = [call.args[-1] for call in send.call_args_list]
        self.assertEqual(warning, '🟠 [prod] WARNING app: - - "POST https://memo.example/api/messages -" 401 - "-" '
                         '"Firefox 127 Windows desktop" {"language": "en", "reason": "sign-in required"}')
        self.assertEqual(error, '🔴 [prod] ERROR app: - - "GET https://memo.example/api/state -" 503 - "-" '
                         '"Firefox 127 Windows desktop" {"language": "en", "error_type": "RuntimeError"}')
        self.assertEqual(callback, '🟠 [prod] WARNING app: Google sign-in failed {"method": "GET", '
                         '"url": "https://memo.example/api/auth/google/callback", "browser": "Firefox", "major": "127", '
                         '"os": "Windows", "device": "desktop", "language": "en", "status": 400}')

    def test_optional_usage_only_counts_explicitly_enabled_requests(self):
        from datetime import datetime, timezone
        day = datetime.now(timezone.utc).date().isoformat()
        data = {"event": "chat_opened"}
        self.request("POST", "/api/ui-events", data)
        self.assertEqual(self.store.usage(day), {})
        self.request("POST", "/api/ui-events", data, headers={"x-memo-analytics": "1", "user-agent": "Firefox/127.0"})
        self.assertEqual(self.store.usage(day)["browser_Firefox"], 1)
        self.assertEqual(self.store.security_events(day), [])

    def test_private_edge_metadata_and_public_history_are_separate(self):
        self.settings["edge_secret"] = "isolated-test-origin"
        response, _ = self.login()
        cookies = [response["cookies"][0].split(";")[0]]
        headers = {"x-memo-viewer-ip": "192.0.2.44", "cloudfront-viewer-country": "CA",
                   "user-agent": "Mozilla/5.0 (Windows NT 10.0) Firefox/120.1 private-data",
                   "accept-language": "en-CA,en;q=0.9", "x-memo-origin": "isolated-test-origin"}
        _, item = self.request("POST", "/api/items", {"title": "Sample principle"}, cookies, headers)
        event = self.store.history(item["id"])[0]
        day = event["at"][:10]
        records = self.store.security_events(day)
        client = next(r for r in records if r["event_id"] == event["event_id"])["client"]
        self.assertEqual(client, {"ip": "192.0.2.44", "browser": "Firefox", "major": "120", "os": "Windows",
                                  "device": "desktop", "language": "en", "country": "CA", "client": "browser"})
        self.assertNotIn("private-data", str(records))
        headers.pop("x-memo-origin")
        self.request("PUT", "/api/items/" + item["id"] + "/vote", {"supported": True}, cookies, headers)
        records = self.store.security_events(day)
        direct = next(r["client"] for r in records if r["action"] == "vote_added")
        self.assertNotIn("country", direct)
        self.assertNotIn("ip", direct)
        _, report = self.request("GET", "/api/activity")
        self.assertEqual(report["rows"][0]["human_vote_added"], 1)
        for value in (event["actor_id"], item["id"], "192.0.2.44", "Firefox"):
            self.assertNotIn(value, str(report))
        self.request("POST", "/api/auth/login", {"email": "sample@example.test", "password": "invalid-password"})
        records = self.store.security_events(day)
        self.assertTrue({"register", "confirm", "login", "authentication_failed"} <= {r["action"] for r in records})
        for value in ("invalid-password", "sample@example.test", cookies[0], "Sample principle"):
            self.assertNotIn(value, str(records))

    def test_gateway_v2_session_creation_proposal_vote_and_secure_cookie(self):
        response, session = self.login()
        self.assertEqual(response["statusCode"], 200)
        self.assertIn("; Secure", response["cookies"][0])
        cookies = [response["cookies"][0].split(";")[0]]
        response, item = self.request("POST", "/api/items", {"title": "A proposal through API Gateway."}, cookies, encoded=True)
        self.assertEqual(response["statusCode"], 201)
        response, _ = self.request("PUT", f"/api/items/{item['id']}/vote", {"supported": True}, cookies)
        self.assertEqual(response["statusCode"], 200)
        response, state = self.request("GET", "/api/state", cookies=cookies)
        self.assertEqual(state["stats"]["votes"], 1)
        self.assertEqual(state["actor"]["id"], session["user"]["id"])
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")

    def test_homepage_renders_session_votes_and_visitor_before_javascript(self):
        login, session = self.login()
        event = {
            "rawPath": "/api/home", "headers": {"host": "api.execute-api.example"},
            "requestContext": {"http": {"method": "GET"}},
            "cookies": [login["cookies"][0].split(";")[0]],
        }
        with patch.object(self.store, "snapshot", wraps=self.store.snapshot) as read:
            first = gateway_request(event, self.store, self.settings, homepage=True)
        self.assertFalse(read.call_args.kwargs["include_chat"])
        self.assertNotIn("<article", first["body"])
        visitor = first["cookies"][0]
        self.assertTrue(visitor.startswith("memo_visitor="))
        self.assertIn("; Secure", visitor)
        self.assertIn("HttpOnly", visitor)
        event["cookies"].append(visitor.split(";")[0])
        actor = session["user"]
        item = self.store.create_item(actor["id"], "Human dignity & AI", "Protect human dignity")
        self.store.vote(actor["id"], item, True)
        self.store.message(actor["id"], "Chat stays out of the HTML")
        response = gateway_request(event, self.store, self.settings, homepage=True)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(response["headers"]["Cache-Control"], "no-store")
        self.assertEqual(response["cookies"], [visitor])
        page = response["body"]
        for private in (session["access_token"], "lambda@example.test", visitor.split(";")[0].split("=")[1], "Chat stays out of the HTML"):
            self.assertNotIn(private, page)
        self.assertTrue(page.startswith("<!doctype html>"))
        markup, state = page.split('id="initial-state">')
        self.assertIn(f'id="item-{item}"', markup)
        self.assertIn("Human dignity &amp; AI", markup)
        self.assertIn("Protect human dignity", markup)
        snapshot = json.loads(state.split("</script>")[0])
        self.assertEqual(snapshot["actor"], actor)
        self.assertEqual(snapshot["visitors"], 1)
        self.assertEqual(snapshot["messages"], [])
        self.assertEqual(snapshot["items"][0]["id"], item)
        self.assertEqual(snapshot["items"][0]["supported"], 1)
        self.assertIn('aria-pressed="true"', markup)
        event["cookies"] = []
        event["requestContext"]["http"]["method"] = "HEAD"
        head = gateway_request(event, self.store, self.settings, homepage=True)
        self.assertEqual((head["body"], head["cookies"]), ("", []))
        self.assertEqual(self.store.snapshot()["visitors"], 1)
        event["requestContext"]["http"]["method"] = "GET"
        other = gateway_request(event, self.store, self.settings, homepage=True)
        anonymous = json.loads(other["body"].split('id="initial-state">')[1].split("</script>")[0])
        self.assertIsNone(anonymous["actor"])
        self.assertEqual(anonymous["items"][0]["supported"], 0)
        self.assertEqual(anonymous["visitors"], 2)

    def test_homepage_denies_blocked_viewers_before_reading_results(self):
        self.settings["edge_secret"] = "isolated-test-origin"
        self.settings["blocked"] = load_blacklist("192.0.2.44")
        self.addCleanup(configure_logging, {})
        request = {
            "rawPath": "/api/home", "requestContext": {"http": {"method": "GET", "sourceIp": "192.0.2.1"}},
            "headers": {"x-memo-viewer-ip": "192.0.2.44", "x-memo-origin": "isolated-test-origin"},
        }
        with patch.object(self.store, "snapshot") as read, patch.object(self.store, "record_security") as audit:
            response = gateway_request(request, self.store, self.settings, homepage=True)
        self.assertEqual(response["statusCode"], 403)
        read.assert_not_called()
        self.assertEqual(audit.call_args.args[0]["action"], "access_denied")

    def test_application_routes_match_their_own_metadata(self):
        from api_route_metadata import API_URL_ROUTES
        from web_route_metadata import WEB_URL_ROUTES

        for module, paths in ((web, WEB_URL_ROUTES), (api, API_URL_ROUTES)):
            self.assertEqual(len(module.app.routes), len(paths))
            self.assertEqual({route.name: route.path for route in module.app.routes}, paths)
        self.assertFalse(set(WEB_URL_ROUTES.values()) & set(API_URL_ROUTES.values()))

    def test_head_cannot_consume_oauth_state(self):
        with patch("memo.auth.Auth.google_finish") as exchange:
            result = gateway_request({"rawPath": "/api/auth/google/callback",
                                      "requestContext": {"http": {"method": "HEAD"}}}, self.store, self.settings)
        self.assertEqual(result["statusCode"], 404)
        self.assertEqual(result["cookies"], [])
        exchange.assert_not_called()

    def test_lambda_boundaries_reject_misrouted_requests(self):
        for web, method, path in ((True, "GET", "/api/state"), (True, "POST", "/api/items"),
                                  (True, "GET", "/styles.css"), (True, "POST", "/api/home"),
                                  (False, "GET", "/api/home"), (False, "HEAD", "/api/home")):
            with self.subTest(homepage=web, method=method, path=path):
                request = {"rawPath": path, "requestContext": {"http": {"method": method}}}
                response = gateway_request(request, self.store, self.settings, homepage=web)
                self.assertEqual(response["statusCode"], 404)

    def test_configured_origin_and_api_only_routes(self):
        response, _ = self.request("POST", "/api/auth/login", {}, headers={"origin": "https://untrusted.example"})
        self.assertEqual(response["statusCode"], 403)
        response, _ = self.request("GET", "/")
        self.assertEqual(response["statusCode"], 404)

    def test_api_login_token_works_without_browser_cookies(self):
        _, login = self.login()
        token = login["access_token"]
        response, state = self.request("GET", "/api/state", headers={"authorization": f"Bearer {token}"})
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(state["actor"]["id"], login["user"]["id"])


if __name__ == "__main__":
    unittest.main()
