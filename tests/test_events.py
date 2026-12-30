import contextlib
import io
import json
import logging
import unittest
from unittest.mock import Mock, patch

from starlette.requests import Request

from app_config import runtime_settings
from app_logging import configure_logging, logger
from ip_blacklist import load_blacklist
from memo.events import event, ui_event
from notifications import ContextFormatter, TelegramFormatter, get_access_log, get_request_log_context, message_parts
from domain_models import Problem


class EventTests(unittest.TestCase):
    def tearDown(self):
        configure_logging({})

    def test_telegram_opt_in_threshold_and_idempotent_configuration(self):
        with patch("notifications.urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = b'{"ok":true,"result":{}}'
            configure_logging({})
            event("login")
            send.assert_not_called()
            settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id"}
            for _ in range(2):
                configure_logging(settings, stage="prod")
            event("vote_added", {"id": "private-user", "kind": "human"}, item_id="a" * 32)
            logger.debug("State request")
            send.assert_called_once()
            payload = json.loads(send.call_args.args[0].data)
            self.assertEqual(send.call_args.kwargs["timeout"], 2)
            self.assertEqual(payload["chat_id"], "fake-id")
            self.assertTrue(payload["link_preview_options"]["is_disabled"])
            self.assertEqual(payload["text"], '🔵 [prod] INFO app: Vote added {"actor_kind": "human"}')
            configure_logging({**settings, "TELEGRAM_LOG_LEVEL": "WARNING"})
            event("login")
            logger.warning("Rate limited", extra={"context": {"status": 429}})
            self.assertEqual(send.call_count, 2)
            warning = json.loads(send.call_args.args[0].data)["text"]
            self.assertEqual(warning, '🟠 [local] WARNING app: Rate limited {"status": 429}')
            configure_logging({**settings, "TELEGRAM_LOG_LEVEL": "off"})
            event("login")
            self.assertEqual(send.call_count, 2)

    def test_telegram_payload_has_promptcatalog_prefix_message_and_json_context(self):
        settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id", "TELEGRAM_LOG_LEVEL": "DEBUG"}
        with patch("notifications.urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.read.return_value = b'{"ok":true,"result":{}}'
            configure_logging(settings, stage="prod")
            for level, icon in (("DEBUG", "⚪"), ("INFO", "🔵"), ("WARNING", "🟠"), ("ERROR", "🔴"), ("CRITICAL", "🔴")):
                with self.subTest(level=level):
                    logger.log(getattr(logging, level), "Test %s", "event", extra={"context": {"label": "Привіт", "count": 2},
                                                                                 "ignored": "private"})
                    payload = json.loads(send.call_args.args[0].data)
                    self.assertEqual(payload["text"], f'{icon} [prod] {level} app: Test event {{"label": "Привіт", "count": 2}}')
                    self.assertNotIn("parse_mode", payload)
            logger.warning("No details")
            self.assertEqual(json.loads(send.call_args.args[0].data)["text"], "🟠 [prod] WARNING app: No details {}")
            self.assertEqual(send.call_count, 6)

    def test_access_levels_and_safe_request_context(self):
        request = Request({"type": "http", "path": "/api/auth/google/callback", "method": "GET",
                           "query_string": b"code=private", "http_version": "1.1", "aws_request_id": "abcd",
                           "headers": [(b"referer", b"https://other.example/private"), (b"cookie", b"private")]})
        request.state.site = {"public_url": "https://memo.example"}
        for status, expected in ((200, logging.DEBUG), (303, logging.DEBUG), (404, logging.DEBUG), (405, logging.DEBUG),
                                 (401, logging.WARNING), (429, logging.WARNING), (503, logging.ERROR)):
            with self.subTest(status=status):
                level, line = get_access_log(request, status)
                self.assertEqual(level, expected)
                self.assertEqual(line, f'- - "GET https://memo.example/api/auth/google/callback HTTP/1.1" {status} - "-" "-"')
                context = get_request_log_context(request, status)
                self.assertEqual(context["aws_request_id"], "abcd")
                self.assertNotIn("private", str(context))

    def test_console_and_telegram_format_the_same_record_without_mutating_it(self):
        record = logger.makeRecord("app", logging.INFO, "", 0, "Chat message posted", (), None,
                                   extra={"context": {"event": "chat_posted", "source": "backend", "actor_id": "private",
                                                      "message_id": "private", "actor_kind": "human"}})
        record.created = record.msecs = 0
        record.stack_info = record.exc_text = "private stack"
        console = ContextFormatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")
        telegram = TelegramFormatter("prod")
        self.assertEqual(telegram.format(record), '🔵 [prod] INFO app: Chat message posted {"actor_kind": "human"}')
        line = console.format(record)
        self.assertTrue(line.startswith("1970-01-01 00:00:00,000 [INFO] app - Chat message posted "))
        self.assertEqual(json.loads(line.split("posted ", 1)[1]), record.context)
        self.assertEqual(record.context["actor_id"], "private")
        self.assertNotIn("private stack", line)

    def test_access_urls_keep_public_values_and_exclude_untrusted_input(self):
        vote = "/api/items/" + "a" * 32 + "/vote"
        for path, query, expected in (
            (vote, b"code=private", vote),
            ("/api/items/private/vote", b"", "/api/{unknown}"),
            ("/api/activity", b"period=week&token=private", "/api/activity?period=week"),
            ("/api/state", b"view=newest&q=private&cursor=private&limit=10&chat=0", "/api/state?view=newest&limit=10&chat=0"),
            ("/api/state", b"view=private&offset=1%0Aprivate&item=private", "/api/state"),
            ("/api/auth/google/callback", b"period=day&state=private&code=private", "/api/auth/google/callback"),
        ):
            with self.subTest(path=path):
                request = Request({"type": "http", "path": path, "method": "GET", "query_string": query,
                                   "http_version": "1.1", "headers": [(b"host", b"private.example")]})
                request.state.site = {"public_url": "https://memo.example/"}
                self.assertEqual(get_request_log_context(request)["url"], "https://memo.example" + expected)
                self.assertNotIn("private", get_access_log(request, 200)[1])

    def test_visitor_context_leaves_request_ids_in_cloudwatch(self):
        context = {"event": "visitor_added", "source": "backend", "url": "https://memo.example/", "method": "GET",
                   "route_name": "home", "client": "browser", "browser": "Safari", "major": "13", "os": "iOS",
                   "device": "mobile", "language": "zh", "country": "DE", "gateway_request_id": "gateway", "aws_request_id": "lambda"}
        record = logger.makeRecord("app", logging.INFO, "", 0, "New browser visitor", (), None,
                                   extra={"context": context})
        telegram = TelegramFormatter("prod")
        self.assertEqual(telegram.format(record), '🔵 [prod] INFO app: New browser visitor {"url": "https://memo.example/", '
                         '"method": "GET", "browser": "Safari", "major": "13", "os": "iOS", "device": "mobile", '
                         '"language": "zh", "country": "DE"}')
        line = ContextFormatter("%(message)s").format(record)
        self.assertEqual(json.loads(line.removeprefix("New browser visitor ")), context)
        record.context = {"event": "visitor_added"}
        self.assertEqual(telegram.format(record), "🔵 [prod] INFO app: New browser visitor {}")
        record.context["client"] = "automated"
        self.assertEqual(telegram.format(record), '🔵 [prod] INFO app: New browser visitor {"client": "automated"}')

    def test_browser_alerts_keep_choices_and_omit_submitted_ids(self):
        with self.assertLogs(logger, logging.INFO) as logs:
            ui_event({"event": "share_clicked", "platform": "telegram"}, None)
            ui_event({"event": "proposal_opened", "item_id": "a" * 32}, None)
        telegram = TelegramFormatter("prod")
        self.assertEqual(telegram.format(logs.records[0]), '🔵 [prod] INFO app: Share clicked {"platform": "telegram"}')
        self.assertEqual(telegram.format(logs.records[1]), "🔵 [prod] INFO app: Proposal opened {}")

    def test_diagnostics_exclude_provider_errors_and_stack_info(self):
        settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id", "TELEGRAM_LOG_LEVEL": "debug"}
        with patch("notifications.send_message") as send:
            configure_logging(settings, stage="prod")
            self.assertEqual(next(h.level for h in logger.handlers if isinstance(h, logging.StreamHandler)), logging.INFO)
            logger.debug("Request %s", "fake-token", extra={"context": {"gateway_request_id": "private"}})
            try:
                raise ValueError("private")
            except ValueError as error:
                logger.exception("API request failed", extra={"context": {"error_type": type(error).__name__}})
            logger.error("private", stack_info=True, extra={"context": "private"})
            self.assertEqual(send.call_count, 3)
            alerts = " ".join(call.args[-1] for call in send.call_args_list)
            self.assertIn("DEBUG", alerts)
            self.assertIn("ValueError", alerts)
            self.assertIn("[REDACTED]", alerts)
            for hidden in ("fake-token", "private", "Stack (most recent"):
                self.assertNotIn(hidden, alerts)

    def test_telegram_chunks_and_rejections_never_expose_credentials(self):
        message = "A" + "😀" * 4001
        chunks = list(message_parts(message))
        self.assertEqual(len(chunks), 3)
        self.assertEqual("".join(chunks), message)
        self.assertTrue(all(len(chunk.encode("utf-16-le")) <= 8000 for chunk in chunks))
        settings = {"TELEGRAM_BOT_TOKEN": "fake-token", "TELEGRAM_CHAT_ID": "fake-id"}
        with patch("notifications.urllib.request.urlopen") as send, contextlib.redirect_stderr(io.StringIO()) as errors:
            configure_logging({**settings, "TELEGRAM_LOG_LEVEL": "typo"})
            event("login")
            send.assert_not_called()
            configure_logging(settings)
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
        self.assertEqual(logs.records[0].message, "Author filter changed")
        self.assertEqual(logs.records[0].context, {
            "source": "frontend", "event": "author_filter_changed", "kind": "human",
            "actor_id": "abc", "actor_kind": "agent",
        })
