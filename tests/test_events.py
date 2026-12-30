import contextlib
import io
import json
import logging
import unittest
from unittest.mock import Mock, patch

from app_config import runtime_settings
from ip_blacklist import load_blacklist
from memo.events import configure, diagnostic, event, failure, logger, message_parts, rejection, ui_event
from domain_models import Problem


class EventTests(unittest.TestCase):
    def tearDown(self):
        configure({})

    def test_telegram_opt_in_threshold_and_idempotent_configuration(self):
        with patch("memo.events.urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = b'{"ok":true,"result":{}}'
            configure({})
            event("login")
            send.assert_not_called()
            settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id"}
            for _ in range(2):
                configure(settings, stage="prod", project="Human–AI Memorandum")
            event("vote_added", {"id": "private-user", "kind": "human"}, item_id="a" * 32)
            diagnostic("/api/state?q=secret", 200)
            send.assert_called_once()
            payload = json.loads(send.call_args.args[0].data)
            self.assertEqual(send.call_args.kwargs["timeout"], 2)
            self.assertEqual(payload["chat_id"], "fake-id")
            self.assertTrue(payload["link_preview_options"]["is_disabled"])
            self.assertTrue(payload["text"].startswith("🔵 [prod] INFO app: "))
            self.assertNotIn("\n", payload["text"])
            context = json.loads(payload["text"].split("app: ", 1)[1])
            self.assertEqual(context["project"], "Human–AI Memorandum")
            self.assertRegex(context["time"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
            self.assertIn("Vote added · human", payload["text"])
            self.assertIn("a" * 32, payload["text"])
            self.assertNotIn("private-user", payload["text"])
            configure({**settings, "TELEGRAM_LOG_LEVEL": "WARNING"})
            event("login")
            rejection(429, "/api/auth/login?code=private")
            self.assertEqual(send.call_count, 2)
            warning = json.loads(send.call_args.args[0].data)["text"]
            self.assertIn("auth/login · HTTP 429", warning)
            self.assertNotIn("private", warning)
            configure({**settings, "TELEGRAM_LOG_LEVEL": "off"})
            event("login")
            self.assertEqual(send.call_count, 2)

    def test_diagnostics_exclude_raw_paths_provider_errors_and_stack_info(self):
        settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id", "TELEGRAM_LOG_LEVEL": "debug"}
        with patch("memo.events.send_message") as send:
            configure(settings, project="fake-token")
            diagnostic("/api/state?q=private", 200)
            rejection(403, "/api/auth/google/callback?code=private")
            rejection(404, "/private")
            failure("API request failed", ValueError("private"))
            logger.error("private", stack_info=True, extra={"context": "private"})
            self.assertEqual(send.call_count, 5)
            alerts = " ".join(call.args[-1] for call in send.call_args_list)
            self.assertIn("DEBUG", alerts)
            self.assertIn("auth/google/callback", alerts)
            self.assertIn("ValueError", alerts)
            for hidden in ("fake-token", "private", "Stack (most recent"):
                self.assertNotIn(hidden, alerts)

    def test_telegram_chunks_and_rejections_never_expose_credentials(self):
        message = "A" + "😀" * 4001
        chunks = list(message_parts(message))
        self.assertEqual(len(chunks), 3)
        self.assertEqual("".join(chunks), message)
        self.assertTrue(all(len(chunk.encode("utf-16-le")) <= 8000 for chunk in chunks))
        settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id"}
        with patch("memo.events.urllib.request.urlopen") as send, contextlib.redirect_stderr(io.StringIO()) as errors:
            configure({**settings, "TELEGRAM_LOG_LEVEL": "typo"})
            event("login")
            send.assert_not_called()
            configure(settings)
            send.return_value.__enter__.return_value.read.return_value = b'{"ok":false,"description":"private"}'
            event("login")
            send.side_effect = TimeoutError("fake-token")
            event("login")
            self.assertIn("Invalid TELEGRAM_LOG_LEVEL", errors.getvalue())
            self.assertEqual(errors.getvalue().count("Telegram delivery failed"), 2)
            self.assertNotIn("fake-token", errors.getvalue())
            self.assertNotIn("private", errors.getvalue())

    def test_runtime_rejects_plaintext_and_never_uses_env_fallback(self):
        client = Mock()
        def parameters(Names, WithDecryption):
            self.assertTrue(WithDecryption)
            self.assertEqual(len(Names), 4)
            name = "/test/IP_BLACKLIST"
            return {"Parameters": [{"Name": name, "Value": "192.0.2.0/24", "Type": field_type}],
                    "InvalidParameters": list(set(Names) - {name})}
        client.get_parameters.side_effect = parameters
        field_type = "String"
        with self.assertRaises(ValueError):
            runtime_settings("/test/", client)
        field_type = "SecureString"
        with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "ignored"}):
            settings = runtime_settings("/test/", client)
        self.assertEqual(settings, {"IP_BLACKLIST": "192.0.2.0/24"})
        self.assertEqual(str(load_blacklist(settings["IP_BLACKLIST"])[0]), "192.0.2.0/24")

    def test_runtime_placeholders_keep_integrations_disabled(self):
        client = Mock()
        client.get_parameters.side_effect = lambda Names, WithDecryption: {
            "Parameters": [{"Name": name, "Value": "REPLACE_ME",
                            "Type": "String" if name.endswith("LOG_LEVEL") else "SecureString"} for name in Names],
            "InvalidParameters": [],
        }
        self.assertEqual(runtime_settings("/test/", client), {})

    def test_ui_events_are_strict_and_structured(self):
        with self.assertLogs(logger, logging.INFO) as logs:
            ui_event({"event": "author_filter_changed", "kind": "human"}, {"id": "abc", "kind": "agent"})
            for invalid in ({"event": "share_clicked", "platform": "url"},
                            {"event": "proposal_opened", "item_id": "private"},
                            {"event": "chat_opened", "body": "private"}):
                with self.assertRaises(Problem):
                    ui_event(invalid, None)
        self.assertEqual(json.loads(logs.records[0].message), {
            "source": "frontend", "event": "author_filter_changed", "kind": "human",
            "actor_id": "abc", "actor_kind": "agent",
        })
