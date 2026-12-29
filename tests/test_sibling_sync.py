"""Exercise sibling reviews against disposable local Git histories."""
import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import sibling_sync as sync


class SiblingSyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name) / "memo"
        settings = patch.multiple(sync, ROOT=root, STATE=root / ".tmp/sibling-sync")
        settings.start()
        self.addCleanup(settings.stop)
        self.assertEqual(sync.SOURCES, ("promptcatalog", "examme"))
        for name in sync.SOURCES:
            repo = root.parent / name
            repo.mkdir()
            sync.git(repo, "init", "--template=", "-b", "main")

    def commit(self, name, text, subject, days=0):
        repo = sync.ROOT.parent / name
        (repo / "example").write_text(text)
        sync.git(repo, "add", "example")
        date = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        subprocess.run(["git", "-C", repo, "-c", "user.name=Example", "-c", "user.email=test@example.com",
                        "commit", "-q", "--no-gpg-sign", "-m", subject], check=True,
                       env={**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date})
        return sync.git(repo, "rev-parse", "HEAD").decode().strip()

    def review(self, *args):
        with patch.object(sys, "argv", ["sibling_sync.py", *args]), contextlib.redirect_stdout(io.StringIO()) as output:
            sync.main()
        return output.getvalue()

    def test_preview_groups_patches_and_preserves_distinct_adaptations(self):
        origin = "Catalog@" + "a" * 40
        for name in sync.SOURCES:
            self.commit(name, "base\n", "Outside the window", days=45)
            self.commit(name, "common\n", f"Fix in {name}")
            self.commit(name, name, f"Adapt search\n\nPorted-from: Other@1234567\nPorted-from: {origin}\nPorted-from: {origin}")
        output = self.review()
        self.assertNotIn("Outside the window", output)
        self.assertIn("Fix in promptcatalog | Fix in examme", output)
        self.assertEqual(output.count("Adapt search"), 2)
        self.assertEqual(output.count(f"ported from Other@1234567, {origin}"), 2)
        self.assertFalse(any((sync.STATE / f"{name}.json").exists() for name in sync.SOURCES))

    def test_completion_pins_review_and_keeps_deferred_and_later_work(self):
        name = "promptcatalog"
        self.commit(name, "old", "Older", days=70)
        pending = self.commit(name, "one", "Deferred\n\nPorted-from: Other@1234567", days=45)
        tip = self.commit(name, "two", "Approved")
        since = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        output = self.review(name, "--since", since)
        self.assertNotIn("Older", output)
        self.assertIn("Deferred", output)
        later = self.commit(name, "three", "After review")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.review(name, "--complete", later)
        self.assertFalse((sync.STATE / "promptcatalog.json").exists())
        self.review(name, "--complete", tip, "--defer", pending)
        self.review(name)
        review = json.loads((sync.STATE / "promptcatalog-review.json").read_text())
        self.assertEqual(review["base"], tip)
        self.assertEqual([item["commit"] for item in review["changes"]], [pending, later])
        self.assertEqual(review["changes"][0]["ported_from"], ["Other@1234567"])
        self.assertFalse((sync.STATE / "examme-review.json").exists())
