import contextlib
import io
import unittest
from unittest.mock import patch

import telegram_alerts as alerts


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.settings = {"AWS_STACK": "unit-test", "PROD_CONFIG_PREFIX": "/unit/prod/"}
        self.values = {}
        self.writes = []

    def aws(self, bootstrap, service, operation, payload):
        self.assertEqual(service, "ssm")
        if operation == "get-parameters":
            return {"Parameters": list(self.values.values()),
                    "InvalidParameters": list(set(payload["Names"]) - set(self.values))}
        self.assertEqual(operation, "put-parameter")
        self.writes.append(payload)
        self.values[payload["Name"]] = payload
        return {}

    def test_private_chat_proof_and_encrypted_readback(self):
        proof = "/start example"
        messages = [{"message": {"chat": {"type": "private", "id": 42}, "from": {"id": 42}, "text": proof}},
                    {"message": {"chat": {"type": "private", "id": 23}, "from": {"id": 23}, "text": "old"}},
                    {"message": {"chat": {"type": "group", "id": 12}, "from": {"id": 12}, "text": proof}}]
        with patch("telegram_alerts.aws_json", self.aws), patch("sys.stdin.isatty", return_value=True), \
                patch("telegram_alerts.getpass.getpass", return_value="100:dummy-token"), \
                patch("telegram_alerts.telegram_api", side_effect=[{"username": "dummy_bot"}, {}, messages]), \
                patch("telegram_alerts.send_message") as send, patch("secrets.token_hex", return_value="example"), \
                patch("builtins.input", side_effect=["", "yes"]), contextlib.redirect_stdout(io.StringIO()) as output:
            alerts.connect(self.settings, {})
            self.assertEqual(send.call_args.args[1], "42")
            self.assertNotIn("100:dummy-token", output.getvalue())
            self.assertNotIn("42", output.getvalue())
            self.assertEqual([row["Type"] for row in self.writes], ["SecureString", "SecureString", "String"])
            self.assertEqual([row["Overwrite"] for row in self.writes], [False, False, True])
            self.assertEqual(alerts.read_settings(self.settings)[alerts.LEVEL], "INFO")

    def test_existing_destination_and_cancellation_prevent_writes(self):
        with patch("telegram_alerts.aws_json", self.aws), patch("sys.stdin.isatty", return_value=True), \
                patch("telegram_alerts.getpass.getpass", return_value="100:dummy-token"), \
                patch("telegram_alerts.discover_chat", return_value="42"), patch("telegram_alerts.send_message") as send, \
                patch("builtins.input", return_value="no"):
            for existing in ({alerts.CHAT: "other"}, {}):
                with self.assertRaises(alerts.SetupError):
                    alerts.connect(self.settings, existing)
            send.assert_not_called()
            self.assertFalse(self.writes)

    def test_refuses_webhooks_and_unmatched_messages(self):
        with patch("telegram_alerts.telegram_api", side_effect=[{}, {"url": "configured"}]):
            with self.assertRaisesRegex(alerts.SetupError, "webhook"):
                alerts.discover_chat("dummy")
        with patch("telegram_alerts.telegram_api", side_effect=[{"username": "dummy_bot"}, {}, []]), \
                patch("builtins.input"), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(alerts.SetupError, "unique"):
                alerts.discover_chat("dummy")
