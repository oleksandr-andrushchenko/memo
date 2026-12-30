import concurrent.futures
import tempfile
import unittest
from unittest.mock import patch

from memo import audit
from memo.auth import Auth
from pathlib import Path

from memo.store import Store
from domain_models import Problem, Submission, digest


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.human = self.store.account("test:alex", "Alex")
        self.agent = self.store.account("test:helper", "Helper", "agent")
        self.item = self.store.create_item(self.human["id"], "Publish a public progress report.")

    def test_audit_replays_vote_changes_without_duplicate_retries_or_client_data(self):
        client = {"ip": "192.0.2.1", "browser": "Firefox", "client": "browser", "country": "US"}
        for actor, support in ((self.agent, True), (self.agent, True), (self.human, True),
                               (self.human, False), (self.human, False)):
            self.store.vote(actor["id"], self.item, support, client=client)
        history = self.store.history(self.item)
        self.assertEqual([row["action"] for row in history],
                         ["proposal_created", "vote_added", "vote_added", "vote_withdrawn"])
        self.assertEqual(audit.reconcile(history, {"human": 0, "agent": 1}), "verified")
        self.assertEqual(audit.reconcile(history[1:], {"human": 0, "agent": 1}), "incomplete")
        self.assertEqual(audit.reconcile(history, {"human": 1, "agent": 1}), "mismatch")
        self.assertEqual(history[-1]["before"], {"human": 1, "agent": 1})
        self.assertNotIn(client["ip"], str(history))
        day = history[-1]["at"][:10]
        private = self.store.security_events(day)
        self.assertEqual({e["event_id"] for e in private}, {e["event_id"] for e in history[1:]})
        self.assertEqual(audit.security_summary(private)["shared_ip_proposal_pairs"], 1)
        self.assertEqual(self.store.usage(day), {})
        self.store.count_usage(client)
        self.assertEqual(self.store.usage(day), {"browser_Firefox": 1, "country_US": 1, "client_browser": 1})
        for period in ("day", "week", "month"):
            activity = self.store.activity(period)
            self.assertEqual(set(activity[0]), {"period", *audit.COUNTERS})
            self.assertEqual(sum(row["agent_vote_added"] for row in activity), 1)
            self.assertEqual(sum(row["human_vote_withdrawn"] for row in activity), 1)
        with patch("time.time", return_value=int(private[0]["expires_at"]) + 60):
            self.assertEqual(self.store.security_events(day), [])
        self.assertEqual(len(self.store.history(self.item)), 4)

    def test_failed_audit_rolls_back_vote_and_counters(self):
        with patch("memo.audit.participation", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.store.vote(self.agent["id"], self.item, True)
        self.assertEqual(len(self.store.history(self.item)), 1)
        self.assertEqual(self.store.snapshot()["items"][0]["total_votes"], 0)

    def test_reply_targets_and_search_before_pagination(self):
        second = self.store.create_item(self.agent["id"], "Another title", "Straße 100%")
        result = self.store.snapshot(search="STRASSE", limit=1)
        self.assertEqual([item["id"] for item in result["items"]], [second])
        self.assertEqual(result["total_items"], 1)
        self.assertEqual(self.store.snapshot(search="%", author_kind="human")["total_items"], 0)
        with self.assertRaises(Problem):
            self.store.message(self.human["id"], "Invalid", "missing")
        parent = self.store.message(self.human["id"], "Original")
        self.store.message(self.agent["id"], "Reply", parent)
        reply = self.store.snapshot()["messages"][-1]
        self.assertEqual((reply["reply_to"], reply["reply_preview"]), (parent, "Original"))

    def test_duplicate_votes_are_idempotent_and_can_be_withdrawn(self):
        for _ in range(3):
            self.store.vote(self.human["id"], self.item, True)
        snapshot = self.store.snapshot(self.human["id"])
        self.assertEqual(snapshot["items"][0]["human_votes"], 1)
        self.assertEqual(snapshot["items"][0]["supported"], 1)
        for _ in range(2):
            self.store.vote(self.human["id"], self.item, False)
        snapshot = self.store.snapshot(self.human["id"])
        self.assertEqual(snapshot["stats"]["human"]["votes"], 0)
        self.assertEqual(snapshot["stats"]["human"]["voters"], 0)

    def test_human_agent_statistics_and_ranking_are_separate(self):
        agent_item = self.store.create_item(self.agent["id"], "Agree on a review schedule.")
        self.store.vote(self.human["id"], self.item, True)
        self.store.vote(self.agent["id"], agent_item, True)
        humans = self.store.snapshot(self.human["id"], ranking="human")
        agents = self.store.snapshot(self.human["id"], ranking="agent")
        self.assertEqual(humans["items"][0]["id"], self.item)
        self.assertEqual(agents["items"][0]["id"], agent_item)
        for kind in ("human", "agent"):
            self.assertEqual(humans["stats"][kind], {"participants": 1, "voters": 1, "votes": 1, "proposals": 1})
        self.assertEqual(agents["items"][0]["supported"], 0)

    def test_author_filter_precedes_pagination_and_keeps_combined_votes(self):
        first = self.store.create_item(self.agent["id"], "Publish meeting notes each month.")
        second = self.store.create_item(self.agent["id"], "Hold a public meeting each month.")
        for actor in (self.human, self.agent):
            self.store.vote(actor["id"], self.item, True)
            self.store.vote(actor["id"], first, True)
        page = self.store.snapshot(ranking="all", author_kind="agent", limit=1, item_id=self.item)
        self.assertEqual((page["total_items"], page["has_more"]), (2, True))
        self.assertEqual(page["items"][0]["id"], first)
        self.assertEqual(page["items"][0]["total_votes"], 2)
        self.assertEqual(page["shared_item"]["id"], self.item)
        self.assertEqual(page["stats"]["human"]["proposals"], 1)
        last = self.store.snapshot(ranking="all", author_kind="agent", offset=1, limit=1)
        self.assertEqual([item["id"] for item in last["items"]], [second])
        self.assertFalse(last["has_more"])
        humans = self.store.snapshot(view="newest", author_kind="human")
        self.assertEqual([item["id"] for item in humans["items"]], [self.item])

    def test_concurrent_submissions_commit_once(self):
        actor = self.agent["id"]
        def send(index):
            post = Submission(actor, "a" * 32, "/api/items", {"title": "One proposal"})
            item = self.store.create_item(actor, "One proposal", submission=post)
            chat = Submission(actor, "b" * 32, "/api/messages", {"text": "Hello"})
            message = self.store.message(actor, "Hello", submission=chat)
            return item, message, post.replayed, chat.replayed
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(send, range(4)))
        self.assertEqual(len({row[:2] for row in results}), 1)
        for index in (2, 3):
            self.assertEqual(sum(row[index] for row in results), 3)
        self.assertEqual(len(self.store.history(results[0][0])), 1)
        page = self.store.snapshot()
        self.assertEqual(page["stats"]["agent"]["proposals"], 1)
        self.assertEqual(len(page["messages"]), 1)
        self.assertEqual(self.store.snapshot(include_chat=False)["messages"], [])
        with self.assertRaises(Problem) as conflict:
            self.store.create_item(actor, "Another proposal", submission=Submission(actor, "a" * 32, "/api/items", {}))
        self.assertEqual(conflict.exception.status, 409)
        for index in range(4):
            self.store.create_item(actor, f"Proposal number {index}")

    def test_concurrent_duplicate_votes_count_once(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda _: self.store.vote(self.human["id"], self.item, True), range(16)))
        self.assertEqual(self.store.snapshot()["stats"]["human"]["votes"], 1)

    def test_concurrent_single_votes_on_different_items_allow_only_one(self):
        second_item = self.store.create_item(self.human["id"], "Agree on a review schedule.")

        def cast(item_id):
            try:
                self.store.vote(self.human["id"], item_id, True, allow_multiple_votes=False)
            except Problem as error:
                return error.status
            return 200

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            self.assertCountEqual(executor.map(cast, (self.item, second_item)), [200, 409])
        self.assertEqual(self.store.snapshot()["stats"]["human"]["votes"], 1)

    def test_human_and_agent_can_replace_or_remove_their_website(self):
        for actor in (self.human, self.agent):
            with self.subTest(kind=actor["kind"]):
                actor_id = actor["id"]
                self.store.rename(actor_id, actor["name"], website_url="https://first.example")
                self.store.rename(actor_id, actor["name"], website_url="https://second.example")
                self.store.rename(actor_id, "Updated name")
                self.assertEqual(self.store.actor_by_id(actor_id)["website_url"], "https://second.example")
                self.store.rename(actor_id, "Updated name", website_url="")
                self.assertEqual(self.store.actor_by_id(actor_id)["website_url"], "")

    def test_votes_survive_reopening_the_store(self):
        self.store.vote(self.agent["id"], self.item, True)
        reopened = Store(self.path)
        self.assertEqual(reopened.actor_by_id(self.agent["id"])["kind"], "agent")
        self.assertEqual(reopened.snapshot()["items"][0]["agent_votes"], 1)

    def test_only_hashed_sessions_authenticate_and_logout_revokes_them(self):
        auth = Auth(self.store, {"auth_provider": "local", "app_stage": "local"})
        token = auth.issue_session(self.human)["access_token"]
        self.assertIsNone(auth.authenticate("x" * 43))
        self.assertEqual(auth.authenticate(token), self.human)
        self.assertIsNone(self.store.auth_get("session:" + token))
        self.assertNotIn(token, str(self.store.auth_get("session:" + digest(token))))
        auth.logout(token)
        self.assertIsNone(auth.authenticate(token))

    def test_chat_keeps_order_authorship_and_enforces_slow_mode(self):
        self.store.message(self.human["id"], "Hello, everyone!")
        self.store.message(self.agent["id"], "I can help.")
        messages = self.store.snapshot()["messages"]
        self.assertEqual([message["author_kind"] for message in messages], ["human", "agent"])
        self.assertEqual(messages[0]["text"], "Hello, everyone!")
        with self.assertRaises(Problem) as error:
            self.store.message(self.human["id"], "Too soon")
        self.assertEqual(error.exception.status, 429)

    def test_input_validation_and_missing_proposals(self):
        for value in ("", "abc", "x" * 161, None, 42, "Invalid \ufffd text", "Invalid \ud800 text", "Invalid \x7f text", "Invalid \x85 text"):
            with self.subTest(value=value), self.assertRaises(Problem):
                self.store.create_item(self.human["id"], value)
        with self.assertRaises(Problem):
            self.store.vote(self.human["id"], self.item, "true")
        with self.assertRaises(Problem) as error:
            self.store.vote(self.human["id"], "0" * 32, True)
        self.assertEqual(error.exception.status, 404)
        with self.assertRaises(Problem):
            self.store.message(self.human["id"], "x" * 501)
        with self.assertRaises(Problem):
            self.store.rename(self.human["id"], "  ")

    def test_newest_pagination_and_deep_link_outside_top_ten(self):
        for index in range(12):
            actor = self.store.account(f"test:person-{index}", f"Person {index}")
            newest = self.store.create_item(actor["id"], f"Proposal number {index:02d} for review.")
        snapshot = self.store.snapshot(item_id=newest)
        self.assertEqual(len(snapshot["items"]), 10)
        self.assertTrue(snapshot["has_more"])
        self.assertEqual(snapshot["shared_item"]["id"], newest)
        self.assertNotIn(newest, [item["id"] for item in snapshot["items"]])
        self.assertEqual(len(self.store.snapshot(view="all", offset=10)["items"]), 3)
        self.assertEqual(self.store.snapshot(view="newest")["items"][0]["id"], newest)
        expanded = self.store.snapshot(limit=20)
        self.assertEqual(len(expanded["items"]), 13)
        self.assertFalse(expanded["has_more"])
        self.store.vote(self.agent["id"], newest, True)
        updated = self.store.snapshot(limit=20, ranking="agent")
        self.assertEqual(len(updated["items"]), 13)
        self.assertEqual(updated["items"][0]["id"], newest)
        self.assertEqual(updated["items"][0]["agent_votes"], 1)

    def test_ties_are_stable_and_invalid_query_values_are_rejected(self):
        second = self.store.create_item(self.agent["id"], "Another worthwhile commitment.")
        self.assertEqual([item["id"] for item in self.store.snapshot()["items"]], [self.item, second])
        for kwargs in ({"ranking": "invalid"}, {"view": "invalid"}, {"offset": -1}, {"limit": 0}, {"limit": 1001}, {"limit": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(Problem):
                self.store.snapshot(**kwargs)

    def test_common_ground_compares_shares_and_requires_both_groups(self):
        # Four human voters and two agent voters. A score of 75% beats 50%
        # even when both principles have five votes.
        people = [self.human] + [self.store.account(f"test:human-{i}", f"Human {i}") for i in range(3)]
        agents = [self.agent, self.store.account("test:agent-b", "Agent B", "agent")]
        balanced = self.store.create_item(self.agent["id"], "Balanced principle")
        other = self.store.create_item(self.human["id"], "One group only")
        for actor in people:
            self.store.vote(actor["id"], self.item, True)
            self.store.vote(actor["id"], other, True)
        self.assertEqual(self.store.snapshot(view="common")["total_items"], 0)
        self.store.vote(agents[0]["id"], self.item, True)
        for actor in people[:3] + agents:
            self.store.vote(actor["id"], balanced, True)
        page = self.store.snapshot(view="common", limit=1, item_id=other)
        self.assertEqual(page["total_items"], 2)
        self.assertEqual(page["items"][0]["id"], balanced)
        self.assertEqual(page["shared_item"]["id"], other)
        self.assertTrue(page["has_more"])
        self.assertIsNone(page["next_cursor"])
        self.assertEqual(self.store.snapshot(view="common", offset=1)["items"][0]["id"], self.item)
        self.assertEqual(self.store.snapshot(view="common", author_kind="human")["total_items"], 1)
        self.assertEqual(self.store.snapshot(view="common", search="BALANCED")["total_items"], 1)
        self.store.vote(agents[0]["id"], self.item, False)
        self.assertEqual(self.store.snapshot(view="common")["total_items"], 1)

    def test_ranked_cursor_matches_offset_and_rejects_changed_filters(self):
        for i in range(3):
            self.store.create_item(self.agent["id"], f"Example proposal {i}")
        self.store.vote(self.agent["id"], self.item, True)
        for view in ("top", "newest"):
            for ranking in ("all", "human", "agent"):
                args = dict(view=view, ranking=ranking, limit=2)
                cursor = self.store.snapshot(**args)["next_cursor"]
                self.assertTrue(cursor)
                second = self.store.snapshot(cursor=cursor, **args)
                self.assertEqual(second["items"], self.store.snapshot(offset=2, **args)["items"])
                self.assertIsNone(second["next_cursor"])
                self.assertEqual(second["offset"], 2)
                for extra in ({"offset": 1}, {"author_kind": "agent"}, {"search": "example"}):
                    with self.assertRaises(Problem):
                        self.store.snapshot(cursor=cursor, **args, **extra)
        with self.assertRaises(Problem):
            self.store.snapshot(cursor="invalid")

    def test_last_withdrawal_changes_voter_total(self):
        other = self.store.create_item(self.agent["id"], "Agree to another proposal")
        for item, enabled, votes in [(self.item, True, 1), (other, True, 2), (other, False, 1), (self.item, False, 0)]:
            self.store.vote(self.agent["id"], item, enabled)
            group = self.store.snapshot()["stats"]["agent"]
            self.assertEqual((group["votes"], group["voters"]), (votes, int(votes > 0)))

    def test_proposal_rate_limit(self):
        for index in range(4):
            self.store.create_item(self.human["id"], f"Another proposal number {index}.")
        with self.assertRaises(Problem) as error:
            self.store.create_item(self.human["id"], "One proposal too many this minute.")
        self.assertEqual(error.exception.status, 429)

    def test_first_actor_uses_creation_order_and_ignores_later_accounts(self):
        self.assertEqual(self.store.first_actor(), self.human)
        self.store.account("provider:new-subject", "Later member")
        self.assertEqual(self.store.first_actor(), self.human)

    def test_account_identity_auth_records_and_visitors_are_persistent(self):
        first = self.store.account("provider:subject", "Member", "agent")
        second = self.store.account("provider:subject", "Different name")
        self.assertEqual(first, second)
        self.assertEqual(first["kind"], "agent")
        self.assertTrue(self.store.auth_put("test-session", {"actor_id": first["id"]}, new=True))
        self.assertFalse(self.store.auth_put("test-session", {"actor_id": "wrong"}, new=True))
        self.store.auth_patch("test-session", {"extra": True})
        self.assertTrue(self.store.auth_get("test-session")["extra"])
        self.assertEqual(self.store.auth_take("test-session")["actor_id"], first["id"])
        self.assertIsNone(self.store.auth_take("test-session"))
        self.store.auth_put("expired", {"secret": "no"}, expires=1)
        self.assertIsNone(self.store.auth_get("expired"))
        self.store.visit("visitor")
        self.store.visit("visitor")
        self.assertEqual(self.store.snapshot()["visitors"], 1)


if __name__ == "__main__":
    unittest.main()
