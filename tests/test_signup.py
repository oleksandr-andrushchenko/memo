import contextlib
import io
import unittest
from unittest.mock import Mock, patch

from memo.signup import check_signup, handler


class SignUpTests(unittest.TestCase):
    def setUp(self):
        self.incoming = {"email": "Member@gmail.com", "email_verified": "true"}
        self.event = {"triggerSource": "PreSignUp_ExternalProvider", "userPoolId": "pool",
                      "userName": "Google_123", "request": {"userAttributes": self.incoming}, "response": {}}
        self.client = Mock()
        self.client.exceptions.UserNotFoundException = LookupError
        self.client.list_users.return_value = {"Users": [{"Username": "original"}]}
        self.user = {"Username": "original", "UserStatus": "CONFIRMED", "Enabled": True,
                     "UserAttributes": [{"Name": "email", "Value": "member@gmail.com"},
                                        {"Name": "email_verified", "Value": "true"}]}
        self.client.admin_get_user.return_value = self.user

    def test_google_links_to_confirmed_native_username_even_if_directory_lags(self):
        for users in ([{"Username": "original"}], []):
            self.client.reset_mock()
            self.client.list_users.return_value = {"Users": users}
            check_signup(self.event, self.client)
            self.client.admin_get_user.assert_called_once_with(UserPoolId="pool", Username="member@gmail.com")
            self.client.admin_link_provider_for_user.assert_called_once_with(
                UserPoolId="pool",
                DestinationUser={"ProviderName": "Cognito", "ProviderAttributeValue": "original"},
                SourceUser={"ProviderName": "Google", "ProviderAttributeName": "Cognito_Subject",
                            "ProviderAttributeValue": "123"})
            self.assertEqual(self.event["response"], {})

    def test_unrelated_new_registrations_continue_without_linking(self):
        self.client.list_users.return_value = {"Users": []}
        self.client.admin_get_user.side_effect = LookupError
        self.incoming["email"] = "member@example.test"
        for source in ("PreSignUp_ExternalProvider", "PreSignUp_SignUp", "PreSignUp_AdminCreateUser"):
            check_signup({**self.event, "triggerSource": source}, self.client)
        self.client.admin_link_provider_for_user.assert_not_called()

    def test_password_sign_up_after_google_cannot_create_another_user(self):
        self.client.list_users.return_value = {"Users": [{"Username": "google_123"}]}
        with self.assertRaises(ValueError):
            check_signup({**self.event, "triggerSource": "PreSignUp_SignUp"}, self.client)
        self.client.list_users.assert_called_once_with(UserPoolId="pool", Filter='email = "member@gmail.com"', Limit=2)
        self.client.admin_link_provider_for_user.assert_not_called()

    def test_reject_unsafe_or_ambiguous_matches(self):
        for change in ({"Enabled": False}, {"UserStatus": "UNCONFIRMED"}, {"UserStatus": "EXTERNAL_PROVIDER"},
                       {"UserAttributes": self.user["UserAttributes"] + [{"Name": "identities", "Value": "[{}]"}]},
                       {"UserAttributes": self.user["UserAttributes"][:1]},
                       {"UserAttributes": [{"Name": "email", "Value": "other@gmail.com"}, self.user["UserAttributes"][1]]}):
            self.client.admin_get_user.return_value = {**self.user, **change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                check_signup(self.event, self.client)
        self.client.admin_get_user.return_value = self.user
        for matches in ({"Users": [{"Username": "other"}]}, {"Users": [{}, {}]}, {"Users": [], "PaginationToken": "more"}):
            self.client.list_users.return_value = matches
            with self.subTest(matches=matches), self.assertRaises(ValueError):
                check_signup(self.event, self.client)
        self.client.admin_link_provider_for_user.assert_not_called()

    def test_only_verified_google_hosted_addresses_can_link(self):
        with self.assertRaises(ValueError):
            check_signup({**self.event, "userName": "Other_123"}, self.client)
        self.incoming["email_verified"] = "false"
        with self.assertRaises(ValueError):
            check_signup(self.event, self.client)
        self.incoming.update(email_verified="true", email="member@example.test")
        self.user["UserAttributes"][0]["Value"] = self.incoming["email"]
        with self.assertRaises(ValueError):
            check_signup(self.event, self.client)
        self.client.admin_link_provider_for_user.assert_not_called()

    def test_handler_returns_event_and_sanitizes_provider_failures(self):
        with patch.dict("sys.modules", boto3=Mock(client=Mock(return_value=self.client))):
            self.assertIs(handler(self.event, None), self.event)
            self.client.admin_link_provider_for_user.side_effect = RuntimeError("private details")
            with contextlib.redirect_stdout(io.StringIO()) as logs, self.assertRaises(ValueError) as failure:
                handler(self.event, None)
            self.assertNotIn("private details", logs.getvalue() + str(failure.exception))
