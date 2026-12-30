import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from auth_helpers import email_code
from memo.auth import Auth
from memo.store import Store
from domain_models import Problem, digest


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = Store(self.root / "auth.sqlite3")
        self.settings = {"auth_provider": "local", "app_stage": "local", "email_files_dir": str(self.root / "emails")}
        self.auth = Auth(self.store, self.settings)
        self.credentials = {"email": "member@example.test", "password": "long password with spaces", "name": "Member", "kind": "human"}

    def confirmed(self):
        self.auth.register(self.credentials)
        code = email_code(self.settings["email_files_dir"], self.credentials["email"])
        self.auth.confirm({"email": self.credentials["email"], "code": code})
        return self.auth.login(self.credentials)

    def test_registration_requires_explicit_declaration_and_preserves_it_on_login(self):
        for kind in (None, "robot", "verified-human"):
            with self.assertRaisesRegex(Problem, "Choose Human or Agent"):
                self.auth.register({**self.credentials, "kind": kind})
        self.credentials["kind"] = "agent"
        result = self.confirmed()
        self.assertEqual(result["user"]["kind"], "agent")
        self.assertEqual(self.auth.authenticate(result["access_token"])["kind"], "agent")
        self.assertEqual(self.auth.login({**self.credentials, "kind": "human"})["user"]["kind"], "agent")

    def test_cognito_registration_preserves_declaration_through_login_and_reset(self):
        auth = Auth(self.store, {**self.settings, "auth_provider": "cognito", "app_stage": "dev", "cognito_client_id": "client", "cognito_user_pool_id": "pool"})
        def provider(operation, **kwargs):
            if operation == "sign_up":
                return {"UserSub": "subject"}
            if operation == "initiate_auth":
                return {"AuthenticationResult": {"AccessToken": "provider-token"}}
            if operation == "get_user":
                return {"UserAttributes": [{"Name": "sub", "Value": "subject"}, {"Name": "email", "Value": self.credentials["email"]}, {"Name": "email_verified", "Value": "true"}]}
            if operation == "confirm_forgot_password":
                return {}
            raise AssertionError(operation)
        with patch.object(auth, "cognito", side_effect=provider):
            auth.register({**self.credentials, "kind": "agent"})
            auth.reset_password({**self.credentials, "code": "123456"})
            self.assertEqual(auth.login(self.credentials)["user"]["kind"], "agent")

    def test_registration_requires_confirmation_and_never_returns_code_or_password(self):
        response = self.auth.register(self.credentials)
        self.assertTrue(response["confirmation_required"])
        self.assertNotIn("code", response)
        self.assertNotIn("password", response)
        with self.assertRaises(Problem) as error:
            self.auth.login(self.credentials)
        self.assertEqual(error.exception.status, 403)
        user = self.store.auth_get("user:" + digest(self.credentials["email"]))
        self.assertNotIn(self.credentials["password"], str(user))
        self.assertEqual(len(list((self.root / "emails").glob("*.eml"))), 1)

    def test_login_tokens_share_persistent_account_and_logout_revokes_one_session(self):
        first = self.confirmed()
        second = self.auth.login(self.credentials)
        self.assertEqual(first["user"], second["user"])
        self.assertNotEqual(first["access_token"], second["access_token"])
        self.assertEqual(self.auth.authenticate(first["access_token"]), first["user"])
        item = self.store.create_item(first["user"]["id"], "A commitment from the API.")
        for login in (first, second):
            self.store.vote(login["user"]["id"], item, True)
        self.assertEqual(self.store.snapshot()["items"][0]["total_votes"], 1)
        self.auth.logout(first["access_token"])
        self.assertIsNone(self.auth.authenticate(first["access_token"]))
        self.assertIsNotNone(self.auth.authenticate(second["access_token"]))
        reopened = Auth(Store(self.root / "auth.sqlite3"), self.settings)
        self.assertEqual(reopened.authenticate(second["access_token"])["id"], first["user"]["id"])

    def test_confirmation_is_single_use_and_wrong_codes_are_rejected(self):
        self.auth.register(self.credentials)
        with self.assertRaises(Problem):
            self.auth.confirm({"email": self.credentials["email"], "code": "invalid"})
        code = email_code(self.settings["email_files_dir"], self.credentials["email"])
        self.auth.confirm({"email": self.credentials["email"], "code": code})
        with self.assertRaises(Problem):
            self.auth.confirm({"email": self.credentials["email"], "code": code})

    def test_expired_code_and_expired_session_are_rejected_without_relying_on_cleanup(self):
        self.auth.register(self.credentials)
        key = "confirm:" + digest(self.credentials["email"])
        self.store.auth_put(key, {"hash": digest("123456")}, expires=1)
        with self.assertRaises(Problem):
            self.auth.confirm({"email": self.credentials["email"], "code": "123456"})
        self.store.auth_put("session:" + digest("x" * 43), {"actor_id": "anything"}, expires=1)
        self.assertIsNone(self.auth.authenticate("x" * 43))

    def test_password_reset_preserves_identity_and_revokes_existing_local_sessions(self):
        old = self.confirmed()
        self.auth.resend(self.credentials, "reset")
        code = email_code(self.settings["email_files_dir"], self.credentials["email"])
        new = {**self.credentials, "password": "a new very long password", "code": code}
        self.auth.reset_password(new)
        self.assertIsNone(self.auth.authenticate(old["access_token"]))
        with self.assertRaises(Problem):
            self.auth.login(self.credentials)
        self.assertEqual(self.auth.login(new)["user"]["id"], old["user"]["id"])

    def test_identity_is_not_email_linked_and_invalid_password_and_short_password_fail(self):
        with self.assertRaises(Problem):
            self.auth.register({**self.credentials, "password": "short"})
        original = self.confirmed()
        with self.assertRaises(Problem):
            self.auth.login({**self.credentials, "password": "wrong but long password"})
        external = self.auth.issue("cognito:pool:different-subject", self.credentials["name"])
        self.assertNotEqual(original["user"]["id"], external["user"]["id"])

    def test_authentication_rate_limits_and_local_mode_cannot_run_in_production(self):
        for _ in range(10):
            with self.assertRaises(Problem):
                self.auth.login(self.credentials)
        with self.assertRaises(Problem) as error:
            self.auth.login(self.credentials)
        self.assertEqual(error.exception.status, 429)
        with self.assertRaises(ValueError):
            Auth(self.store, {**self.settings, "app_stage": "prod"})

    def test_google_flow_binds_browser_uses_pkce_and_claims_callback_once(self):
        settings = {**self.settings, "app_stage": "dev", "auth_provider": "cognito", "google_enabled": True, "cognito_client_id": "client", "cognito_user_pool_id": "pool", "cognito_domain": "https://auth.example.test", "auth_callback_url": "https://memo.example/api/auth/google/callback"}
        auth = Auth(self.store, settings)
        response, binding = auth.google_start({"kind": "agent"})
        parameters = parse_qs(urlsplit(response["authorize_url"]).query)
        state = parameters["state"][0]
        record = self.store.auth_get("oauth:" + digest(state))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(record["verifier"].encode()).digest()).decode().rstrip("=")
        self.assertEqual(parameters["code_challenge"], [challenge])
        self.assertEqual(parameters["identity_provider"], ["Google"])
        with self.assertRaises(Problem):
            auth.google_finish("code", state, "wrong-browser")
        attributes = {"UserAttributes": [{"Name": "sub", "Value": "subject"}, {"Name": "email", "Value": "member@example.test"}, {"Name": "email_verified", "Value": "true"}]}
        import io
        with patch("memo.auth.urllib.request.urlopen", return_value=io.BytesIO(json.dumps({"access_token": "provider-token"}).encode())) as exchange, patch.object(auth, "cognito", return_value=attributes) as provider:
            login = auth.google_finish("code", state, binding)
            self.assertEqual(login["user"]["kind"], "agent")
            self.assertIsNotNone(auth.authenticate(login["access_token"]))
            provider.assert_called_once_with("get_user", AccessToken="provider-token")
            self.assertIn("code_verifier", exchange.call_args.args[0].data.decode())
        with self.assertRaises(Problem):
            auth.google_finish("code", state, binding)

    def test_cognito_password_reset_revokes_application_sessions(self):
        auth = Auth(self.store, {**self.settings, "auth_provider": "cognito", "app_stage": "dev", "cognito_client_id": "client", "cognito_user_pool_id": "pool"})
        def provider(operation, **kwargs):
            if operation == "initiate_auth":
                return {"AuthenticationResult": {"AccessToken": "provider-token"}}
            if operation == "get_user":
                return {"UserAttributes": [{"Name": "sub", "Value": "subject"}, {"Name": "email", "Value": self.credentials["email"]}, {"Name": "email_verified", "Value": "true"}]}
            if operation == "confirm_forgot_password":
                return {}
            raise AssertionError(operation)
        with patch.object(auth, "cognito", side_effect=provider):
            first = auth.login(self.credentials)
            auth.reset_password({**self.credentials, "code": "123456", "password": "a different long password"})
            self.assertIsNone(auth.authenticate(first["access_token"]))
            self.assertEqual(auth.login(self.credentials)["user"]["id"], first["user"]["id"])

    def test_cognito_login_uses_subject_even_for_identical_verified_gmail_addresses(self):
        auth = Auth(self.store, {**self.settings, "auth_provider": "cognito", "app_stage": "dev",
                                 "cognito_client_id": "client", "cognito_user_pool_id": "pool"})
        def profile(subject):
            return {"UserAttributes": [{"Name": "sub", "Value": subject},
                                       {"Name": "email", "Value": "member@gmail.com"},
                                       {"Name": "email_verified", "Value": "true"}]}
        with patch.object(auth, "cognito", side_effect=[profile("native"), profile("google"), profile("native")]):
            original = auth.cognito_identity("first")["user"]
            self.assertNotEqual(auth.cognito_identity("second")["user"]["id"], original["id"])
            self.assertEqual(auth.cognito_identity("linked")["user"], original)

    def test_provider_identity_requires_verified_email(self):
        auth = Auth(self.store, {**self.settings, "auth_provider": "cognito", "app_stage": "dev", "cognito_client_id": "client", "cognito_user_pool_id": "pool"})
        attributes = {"UserAttributes": [{"Name": "sub", "Value": "subject"}, {"Name": "email", "Value": self.credentials["email"]}, {"Name": "email_verified", "Value": "false"}]}
        with patch.object(auth, "cognito", return_value=attributes), self.assertRaises(Problem) as error:
            auth.cognito_identity("unconfirmed-provider-token")
        self.assertEqual(error.exception.status, 403)


    def test_malformed_oauth_token_responses_fail_safely_and_cannot_be_replayed(self):
        import io
        settings = {**self.settings, "app_stage": "dev", "auth_provider": "cognito", "google_enabled": True, "cognito_client_id": "client", "cognito_user_pool_id": "pool", "cognito_domain": "https://auth.example.test", "auth_callback_url": "https://memo.example/api/auth/google/callback"}
        auth = Auth(self.store, settings)
        for tokens in (None, [], {}, {"access_token": ""}, {"access_token": 42}):
            response, binding = auth.google_start({"kind": "human"})
            state = parse_qs(urlsplit(response["authorize_url"]).query)["state"][0]
            with patch("memo.auth.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(tokens).encode())), patch.object(auth, "cognito_identity") as identity:
                with self.assertRaises(Problem):
                    auth.google_finish("private-code", state, binding)
                identity.assert_not_called()
            with self.assertRaises(Problem):
                auth.google_finish("private-code", state, binding)
