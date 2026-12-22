import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from app_config import load_config
from aws import Deployment
from production_config import read_env
from generate_lambda_build import build as build_lambda
from generate_site_build import build as build_site
from memo.store import Store


class ToolingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_build_outputs_exclude_secrets_and_runtime_files(self):
        settings = load_config({}, self.root / "site.json")
        site = build_site(self.root / "site", store=Store(self.root / "build.sqlite3"), settings=settings)
        self.assertEqual({path.name for path in site.iterdir()}, {"index.html", "styles.css", "scripts.js", "share.mjs", "feed.mjs", "auth.mjs", "forms.mjs", "favicon.svg", "favicon-48.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "social.png", "site.webmanifest", "robots.txt", "vendor"})
        package = build_lambda(self.root / "code")
        first = package.read_bytes()
        self.assertEqual(build_lambda(self.root / "code").read_bytes(), first)
        with zipfile.ZipFile(package) as archive:
            self.assertIn("handler.py", archive.namelist())
            self.assertIn(b'id="initial-state"', archive.read("web-lambda/index.html"))
            local = Path(__file__).resolve().parents[1] / "shared/data.json"
            self.assertEqual("shared/data.json" in archive.namelist(), local.is_file())
            if local.is_file():
                self.assertTrue(archive.read("shared/data.json") == local.read_bytes(), "Site settings differ")
            self.assertIn("shared/memo/dynamo_store.py", archive.namelist())
            for path in archive.namelist():
                self.assertNotIn(".env", path)
                self.assertNotIn("sqlite", path)
                self.assertNotIn("__pycache__", path)

    def test_central_config_uses_known_generic_site_settings_and_url_validation(self):
        site = self.root / "site.json"
        site.write_text(json.dumps({"party_a": "Local A", "support_url": "https://example.com/support"}))
        config = load_config({"PARTY_B": "Local B"}, site)
        self.assertEqual(config["site"]["party_a"], "Local A")
        self.assertEqual(config["site"]["party_b"], "Local B")
        with self.assertRaises(ValueError):
            load_config({"SUPPORT_URL": "javascript:bad()"}, site)

    def test_site_overrides_ignore_unknown_keys(self):
        site = self.root / "site.json"
        defaults = load_config({}, site)["site"]
        band = {"count": 5, "color": "primary"}
        site.write_text(json.dumps({
            "redirect_domains": ["old.example"], "domain_name": "new.example", "migration_domain": "old.example",
            "_support_url": "not a URL", "notes": {"title": "ignored"}, "party_a": "Local A",
            "proposal_color_bands": [{**band, "note": "ignored"}],
        }))
        settings = load_config({}, site)["site"]
        self.assertEqual(settings["party_a"], "Local A")
        self.assertEqual(settings["support_url"], defaults["support_url"])
        self.assertFalse({"redirect_domains", "domain_name", "migration_domain"} & settings.keys())
        self.assertNotIn("_support_url", settings)
        self.assertNotIn("notes", settings)
        self.assertEqual(settings["proposal_color_bands"], [band])

    def test_site_file_requires_valid_json_and_only_objects_override_defaults(self):
        site = self.root / "site.json"
        defaults = load_config({}, site)["site"]
        for value in (None, False, 42, "text", [{"title": "ignored"}], {}):
            site.write_text(json.dumps(value))
            self.assertEqual(load_config({}, site)["site"], defaults)
        for invalid in ("\n", "{invalid}"):
            site.write_text(invalid)
            with self.assertRaises(json.JSONDecodeError):
                load_config({}, site)

    def test_deployment_uses_only_explicit_production_settings_without_shell_execution(self):
        env = self.root / ".env.prod"
        env.write_text("AWS_STACK=memo-dev\nAWS_PROJECT=profile-example\nAWS_REGION=eu-west-1\nAWS_OWNER=$(not-a-shell-command)\nAPP_STAGE=dev\nAPP_ENV=dev\nDOMAIN_NAME=memo.example\nHOSTED_ZONE_ID=ZEXAMPLE\nAPI_LAMBDA_CODE_TIMESTAMP=0123456789abcdef\n")
        original = env.read_text()
        deployment = Deployment(env, dry_run=True, site_file=self.root / "data.json")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            deployment.execute("deploy-infra")
        commands = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertTrue(all("profile-example" in command for command in commands))
        self.assertIn("Owner=$(not-a-shell-command)", commands[-1])
        self.assertIn("eu-west-1", commands[-1])
        self.assertIn("us-east-1", commands[0])
        self.assertEqual(env.read_text(), original)
        self.assertEqual(read_env(env)["AWS_STACK"], "memo-dev")


if __name__ == "__main__":
    unittest.main()
