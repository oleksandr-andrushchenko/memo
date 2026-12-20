import concurrent.futures
import tempfile
import unittest
from pathlib import Path

from memo.store import Problem, Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "test.sqlite3"
        self.store = Store(self.path)
        self.human, self.human_token = self.store.create_actor("human", "Alex")
        self.agent, self.agent_token = self.store.create_actor("agent", "Helper")
        self.item = self.store.create_item(self.human["id"], "Publish a public progress report.")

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
        for actor, token in ((self.human, self.human_token), (self.agent, self.agent_token)):
            with self.subTest(kind=actor["kind"]):
                actor_id = actor["id"]
                self.store.rename(actor_id, actor["name"], website_url="https://first.example")
                self.store.rename(actor_id, actor["name"], website_url="https://second.example")
                self.store.rename(actor_id, "Updated name")
                self.assertEqual(self.store.authenticate(token)["website_url"], "https://second.example")
                self.store.rename(actor_id, "Updated name", website_url="")
                self.assertEqual(self.store.actor_by_id(actor_id)["website_url"], "")

    def test_votes_survive_reopening_the_store(self):
        self.store.vote(self.agent["id"], self.item, True)
        reopened = Store(self.path)
        self.assertEqual(reopened.authenticate(self.agent_token)["kind"], "agent")
        self.assertEqual(reopened.snapshot()["items"][0]["agent_votes"], 1)

    def test_credentials_are_hashed_and_invalid_tokens_rejected(self):
        self.assertIsNone(self.store.authenticate("wrong"))
        self.assertEqual(self.store.authenticate(self.human_token)["id"], self.human["id"])
        with self.store.connection() as db:
            stored = db.execute("SELECT token_hash FROM actors WHERE id=?", (self.human["id"],)).fetchone()[0]
        self.assertNotEqual(stored, self.human_token)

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
            actor, _ = self.store.create_actor("human", f"Person {index}")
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
