import base64
import json
import tempfile
import unittest
from pathlib import Path

from app_config import load_config
from handler import handle_event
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
        response = handle_event(event, self.store, self.settings)
        return response, json.loads(response["body"])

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

    def test_configured_origin_and_api_only_routes(self):
        response, _ = self.request("POST", "/api/session", {}, headers={"origin": "https://untrusted.example"})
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
