import contextlib
import io
import json
import logging
import unittest
from unittest.mock import Mock, patch

from memo.events import configure, event, logger, runtime_settings, ui_event
from memo.store import Problem


class EventTests(unittest.TestCase):
    def tearDown(self):
        configure({})

    def test_telegram_opt_in_threshold_chunks_and_failure_redaction(self):
        with patch("memo.events.urllib.request.urlopen") as send:
            configure({})
            event("login")
            send.assert_not_called()
            settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id"}
            configure(settings)
            configure(settings)
            event("login")
            send.assert_not_called()
            logger.warning("😀" * 4001)
            chunks = [json.loads(call.args[0].data)["text"] for call in send.call_args_list]
            self.assertEqual(len(chunks), 3)
            self.assertEqual("".join(chunks), "WARNING " + "😀" * 4001)
            self.assertTrue(all(len(chunk.encode("utf-16-le")) <= 8000 for chunk in chunks))
            configure({**settings, "TELEGRAM_LOG_LEVEL": "info"})
            send.side_effect = TimeoutError("fake-token")
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                event("login")
            self.assertEqual(errors.getvalue(), "Telegram delivery failed\n")
            self.assertEqual(send.call_count, 4)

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
        self.assertEqual(str(configure(settings)[0]), "192.0.2.0/24")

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
