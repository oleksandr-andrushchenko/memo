import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from app_config import load_config
from aws import Deployment, read_env
from generate_lambda_build import build as build_lambda
from generate_site_build import build as build_site
from memo.store import Store


class ToolingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_build_outputs_exclude_secrets_and_runtime_files(self):
        site = build_site(self.root / "site", store=Store(self.root / "build.sqlite3"))
        self.assertEqual({path.name for path in site.iterdir()}, {"index.html", "styles.css", "scripts.js", "share.mjs", "feed.mjs", "auth.mjs", "forms.mjs", "favicon.svg"})
        package = build_lambda(self.root / "code")
        first = package.read_bytes()
        self.assertEqual(build_lambda(self.root / "code").read_bytes(), first)
        with zipfile.ZipFile(package) as archive:
            self.assertIn("handler.py", archive.namelist())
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
        site.write_text('{"unknown_setting": true}')
        with self.assertRaises(ValueError):
            load_config({}, site)

    def test_empty_optional_site_file_uses_defaults_but_invalid_json_is_rejected(self):
        site = self.root / "site.json"
        defaults = load_config({}, site)["site"]
        site.write_text("\n")
        self.assertEqual(load_config({}, site)["site"], defaults)
        site.write_text("{invalid}")
        with self.assertRaises(json.JSONDecodeError):
            load_config({}, site)

    def test_deployment_uses_only_explicit_production_settings_without_shell_execution(self):
        env = self.root / ".env.prod"
        env.write_text("AWS_STACK=memo-dev\nAWS_PROJECT=profile-example\nAWS_REGION=eu-west-1\nAWS_OWNER=$(not-a-shell-command)\nAPP_STAGE=dev\nAPP_ENV=dev\nDOMAIN_NAME=memo.example\nHOSTED_ZONE_ID=ZEXAMPLE\nAPI_LAMBDA_CODE_TIMESTAMP=0123456789abcdef\n")
        original = env.read_text()
        deployment = Deployment(env, dry_run=True)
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
