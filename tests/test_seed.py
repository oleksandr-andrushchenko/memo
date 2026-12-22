import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from memo.cli import seed
from memo.presentation import without_final_period
from memo.store import Store


class SeedTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "demo.sqlite3")

    def test_only_the_last_sentence_loses_its_period(self):
        self.assertEqual(without_final_period("First sentence. Last sentence. "), "First sentence. Last sentence")
        for text in ("What next?", "Thanks!", "Thinking...", "More…"):
            self.assertEqual(without_final_period(text), text)

    def test_demo_exceeds_default_page_and_supports_loading_remaining_proposals(self):
        with contextlib.redirect_stdout(io.StringIO()):
            seed(self.store)
        pages = [self.store.snapshot(ranking="all", offset=offset) for offset in (0, 10, 20)]
        self.assertEqual([len(page["items"]) for page in pages], [10, 10, 5])
        self.assertEqual([page["has_more"] for page in pages], [True, True, False])
        self.assertEqual(pages[0]["total_items"], 25)
        items = [item for page in pages for item in page["items"]]
        self.assertEqual(len({item["id"] for item in items}), 25)
        for kind in ("human", "agent"):
            self.assertGreater(sum(item["author_kind"] == kind for item in items), 10)
            self.assertEqual(self.store.snapshot(ranking=kind)["items"][0][f"{kind}_votes"], 4)
        self.assertNotEqual(self.store.snapshot(ranking="human")["items"][0]["id"],
                            self.store.snapshot(ranking="agent")["items"][0]["id"])
        self.assertTrue(any(item["human_votes"] and item["agent_votes"] for item in items))
        self.assertTrue(any(not item["total_votes"] for item in items))
        self.assertTrue(all("demo" in item["author"] for item in items))
        self.assertEqual(len(pages[0]["messages"]), 3)
        for item in items:
            for field in ("title", "details"):
                self.assertFalse(item[field].endswith("."), item[field])
        for message in pages[0]["messages"]:
            self.assertFalse(message["text"].endswith("."), message["text"])
        with contextlib.redirect_stdout(io.StringIO()):
            seed(self.store)
        after = self.store.snapshot(ranking="all")
        self.assertEqual({key: value for key, value in after.items() if key != "updated_at"},
                         {key: value for key, value in pages[0].items() if key != "updated_at"})

    def test_existing_proposals_are_left_unchanged(self):
        author, _ = self.store.create_actor("human", "Existing participant")
        self.store.create_item(author["id"], "Keep this existing proposal.")
        before = self.store.snapshot()
        with contextlib.redirect_stdout(io.StringIO()):
            seed(self.store)
        after = self.store.snapshot()
        self.assertEqual({key: value for key, value in after.items() if key != "updated_at"},
                         {key: value for key, value in before.items() if key != "updated_at"})
