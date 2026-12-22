import unittest

from memo import audit


class AuditTests(unittest.TestCase):
    def test_reports_use_monday_and_utc_calendar_months(self):
        days = [("2026-01-31", {"agent_vote_added": 1, "ip": "private"}),
                ("2026-02-01", {"agent_vote_added": 2}), ("2026-02-02", {"agent_vote_added": 3})]
        weekly = audit.report(days, "week")
        monthly = audit.report(days, "month")
        self.assertEqual([(r["period"], r["agent_vote_added"]) for r in weekly], [("2026-02-02", 3), ("2026-01-26", 3)])
        self.assertEqual([(r["period"], r["agent_vote_added"]) for r in monthly], [("2026-02", 5), ("2026-01", 1)])
        self.assertNotIn("private", str(weekly))

    def test_device_hints_do_not_retain_raw_headers(self):
        for ua, expected in (("iPhone Mobile Version/17.0 Safari/604.1", ("Safari", "mobile", "browser")),
                             ("Android Chrome/111.0", ("Chrome", "tablet", "browser")),
                             ("HeadlessChrome/122", ("Chrome", "unknown", "automated")),
                             ("python-requests/2", ("Other", "unknown", "api"))):
            client = audit.client_details({"User-Agent": ua, "Authorization": "private",
                                           "CloudFront-Viewer-Country": "US"}, "2001:db8::1")
            self.assertEqual((client["browser"], client["device"], client["client"]), expected)
            self.assertNotIn("country", client)
            self.assertNotIn("private", str(client))
            self.assertNotIn("ip_", str(audit.analytics_fields(client)))

    def test_review_reports_flag_bursts_without_showing_addresses(self):
        client = {"ip": "192.0.2.44"}
        rows = [audit.security_record("authentication_failed", client)] * 10
        rows.extend([{"action": "vote_added", "client": client, "actor_id": "example",
                      "at": "2026-01-01T00:00:02+00:00", "item_id": "sample"}] * 10)
        summary = audit.security_summary(rows)
        self.assertEqual(summary["ips_with_ten_or_more_auth_failures"], 1)
        self.assertEqual(summary["ip_minutes_with_ten_or_more_votes"], 1)
        self.assertEqual(summary["shared_ip_proposal_pairs"], 0)
        self.assertNotIn(client["ip"], str(summary))
