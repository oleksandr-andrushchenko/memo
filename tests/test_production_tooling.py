"""Production tools are tested with in-memory AWS responses, never real accounts."""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import production_config as config
from aws import Deployment, check_aws, check_settings, fetch_initial_snapshot
from production_lock import run_locked, production_lock
from utils import load_template
from validate_infra import validate
from worktree_production import link_production_env
from create_worktree import copy_configuration, rewrite_env, SetupError, port_value


class ProductionToolingTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / ".env.prod"
        self.values = {"AWS_STACK": "memo-prod", "AWS_PROJECT": "example-profile", "AWS_REGION": "us-west-2", "AWS_OWNER": "Example owner", "APP_STAGE": "prod", "APP_ENV": "prod", "DOMAIN_NAME": "memo.example.test", "HOSTED_ZONE_ID": "ZEXAMPLE", "GOOGLE_CREDENTIALS_SECRET_ARN": "", "API_LAMBDA_CODE_TIMESTAMP": "0123456789abcdef", "WEB_LAMBDA_CODE_TIMESTAMP": "1111222233334444"}
        self.path.write_text("".join(f"{key}={value}\n" for key, value in self.values.items()))
        self.records = {}
        self.calls = []

    def reader(self, bootstrap, service, operation, *args, payload=None):
        self.calls.append((service, operation, args, payload))
        self.assertEqual(service, "ssm")
        if operation == "get-parameters":
            return {
                "Parameters": [{"Name": name, "Value": self.records[name], "Type": config.parameter_type(name), "Version": 1} for name in payload["Names"] if name in self.records],
                "InvalidParameters": [name for name in payload["Names"] if name not in self.records],
            }
        if operation == "put-parameter":
            self.assertFalse(payload["Overwrite"])
            if payload["Name"] in self.records:
                raise config.StoreError(service, operation, "ParameterAlreadyExists")
            self.records[payload["Name"]] = payload["Value"]
            return {}
        if operation == "get-parameter":
            name = payload["Name"] if payload else args[1]
            return {"Parameter": {"Value": self.records[name], "Type": config.parameter_type(name)}}
        raise AssertionError(operation)

    def migrate(self, apply=False):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            config.migrate(self.path, "/memo/prod/", "memo/prod/", apply, self.reader)
        return output.getvalue()

    def deployment(self, path):
        self.migrate(True)
        with patch("aws.cloud_values", side_effect=lambda values, **kwargs: config.cloud_values(values, self.reader, **kwargs)):
            return Deployment(path, site_file=self.root / "data.json")

    def test_preflight_and_safe_aws_errors(self):
        values = check_settings(self.path)
        zone = {"HostedZone": {"Name": "example.test.", "Config": {"PrivateZone": False}}}
        identity = {"Account": "123456789012"}
        with patch("shutil.which", return_value="aws"), patch("aws.aws_json") as call:
            call.side_effect = [identity, zone]
            with contextlib.redirect_stdout(io.StringIO()):
                check_aws(values, identity["Account"])
            call.side_effect = [identity]
            with self.assertRaises(ValueError):
                check_aws(values, "000000000000")
            call.side_effect = [identity, zone]
            with self.assertRaises(ValueError):
                check_aws({**values, "DOMAIN_NAME": "notexample.test"})
        deployment = self.deployment(self.path)
        with patch("aws.subprocess.run", return_value=SimpleNamespace(returncode=1, stderr="private")) as run:
            with self.assertRaises(ValueError) as error:
                deployment.run(["s3", "cp", "private"])
            self.assertTrue(run.call_args.kwargs["capture_output"])
            self.assertNotIn("private", str(error.exception))

    def test_block_local_prefix_and_incomplete_production_input(self):
        for prefix in ("/memo/local/", "/memo/../"):
            with self.assertRaises(config.ConfigurationError):
                config.validate_prefix(prefix)
        for overrides in ({"HOSTED_ZONE_ID": config.PLACEHOLDER}, {"APP_ENV": "dev"}, {"SES_FROM_EMAIL": "example@example.test"}):
            with self.assertRaises(config.ConfigurationError):
                config.validate_settings({**self.values, **overrides}, {})

    def test_production_requires_ssm(self):
        with self.assertRaises(ValueError):
            Deployment(self.path)
        with self.assertRaises(config.ConfigurationError):
            config.script_environment(self.values, {}, self.reader)

    def test_first_deploy_placeholders_are_verified_but_inactive(self):
        self.path.write_text(self.path.read_text().replace("ZEXAMPLE", ""))
        with contextlib.redirect_stdout(io.StringIO()):
            config.migrate(self.path, "/memo/prod/", apply=True, reader=self.reader, fill_missing=True, profile="default")
        bootstrap = config.bootstrap_values(self.path)
        self.assertEqual(bootstrap["AWS_PROFILE"], "default")
        self.assertEqual(len(self.records), len(config.CONFIG_KEYS | config.SECRET_KEYS))
        self.assertEqual(self.records["/memo/prod/HOSTED_ZONE_ID"], "REPLACE_ME")
        with self.assertRaises(config.ConfigurationError):
            config.cloud_values(bootstrap, self.reader)
        self.records["/memo/prod/HOSTED_ZONE_ID"] = "ZEXAMPLE"
        values, credentials = config.cloud_values(bootstrap, self.reader)
        self.assertNotIn("GOOGLE_CREDENTIALS_SECRET_ARN", values)
        self.assertFalse(credentials)

    def test_secure_parameter_migration_and_no_plaintext_fallback(self):
        self.path.write_text(self.path.read_text() + "TELEGRAM_BOT_TOKEN=dummy-token\nTELEGRAM_CHAT_ID=dummy-chat\n")
        self.records["/memo/prod/TELEGRAM_BOT_TOKEN"] = "dummy-token"
        output = self.migrate(True)
        self.assertNotIn("dummy-token", output + self.path.read_text())
        writes = [payload for _, operation, _, payload in self.calls if operation == "put-parameter"]
        self.assertEqual({row["Name"] for row in writes if row["Type"] == "SecureString"},
                         {"/memo/prod/TELEGRAM_BOT_TOKEN", "/memo/prod/TELEGRAM_CHAT_ID"})
        bootstrap = config.bootstrap_values(self.path)
        self.assertEqual(bootstrap["PROD_SECRET_STORE"], "ssm")
        def plaintext(*args, **kwargs):
            result = self.reader(*args, **kwargs)
            for row in result["Parameters"]:
                row["Type"] = "String"
            return result
        with self.assertRaises(config.ConfigurationError):
            config.cloud_values(bootstrap, plaintext)

    def test_migration_review_is_read_only_and_does_not_print_values(self):
        before = self.path.read_bytes()
        output = self.migrate()
        self.assertFalse(self.calls)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn(self.values["DOMAIN_NAME"], output)
        actions = [json.loads(line)["output"]["action"] for line in output.splitlines()]
        self.assertIn("skip empty", actions)

    def test_apply_verifies_records_and_preserves_symlink_generated_version_and_permissions(self):
        link = self.root / "worktree.env.prod"
        link.symlink_to(self.path)
        with contextlib.redirect_stdout(io.StringIO()):
            config.migrate(link, "/memo/prod/", "memo/prod/", True, self.reader)
        self.assertTrue(link.is_symlink())
        bootstrap = config.bootstrap_values(link)
        self.assertEqual(bootstrap["API_LAMBDA_CODE_TIMESTAMP"], self.values["API_LAMBDA_CODE_TIMESTAMP"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("DOMAIN_NAME", bootstrap)
        settings, credentials = config.cloud_values(bootstrap, self.reader)
        self.assertEqual(settings["DOMAIN_NAME"], self.values["DOMAIN_NAME"])
        self.assertFalse(credentials)
        self.assertNotIn("/memo/prod/GOOGLE_CREDENTIALS_SECRET_ARN", self.records)

    def test_migration_reuses_matching_records_and_refuses_conflicting_values(self):
        self.records["/memo/prod/DOMAIN_NAME"] = "different.example.test"
        before = self.path.read_bytes()
        with self.assertRaises(config.ConfigurationError), contextlib.redirect_stdout(io.StringIO()):
            self.migrate(True)
        self.assertEqual(self.path.read_bytes(), before)
        self.records["/memo/prod/DOMAIN_NAME"] = self.values["DOMAIN_NAME"]
        self.migrate(True)
        self.assertEqual(config.bootstrap_values(self.path)["PROD_CONFIG_PREFIX"], "/memo/prod/")

    def test_unknown_keys_duplicate_keys_and_incomplete_store_reads_fail_closed(self):
        with self.path.open("a") as stream:
            stream.write("UNKNOWN_CREDENTIAL=private\n")
        with self.assertRaises(config.ConfigurationError):
            self.migrate()
        self.path.write_text("AWS_STACK=one\nAWS_STACK=two\n")
        with self.assertRaises(config.ConfigurationError):
            config.read_env(self.path)
        bootstrap = {"PROD_CONFIG_PREFIX": "/memo/prod/", "PROD_SECRETS_PREFIX": "memo/prod/"}
        with self.assertRaises(config.ConfigurationError):
            config.cloud_values(bootstrap, lambda *args, **kwargs: {"Parameters": [], "InvalidParameters": []})

    def test_deployment_resolves_current_cloud_values_without_using_local_environment(self):
        self.migrate(True)
        bootstrap = config.bootstrap_values(self.path)
        with patch("aws.cloud_values", side_effect=lambda values, **kwargs: config.cloud_values(values, self.reader, **kwargs)), patch.dict(os.environ, {"DOMAIN_NAME": "local.example.test"}):
            first = Deployment(self.path, dry_run=True)
            self.records["/memo/prod/DOMAIN_NAME"] = "updated.example.test"
            second = Deployment(self.path, dry_run=True)
        self.assertEqual(first.settings["DOMAIN_NAME"], "memo.example.test")
        self.assertEqual(second.settings["DOMAIN_NAME"], "updated.example.test")
        self.assertEqual(config.bootstrap_values(self.path), bootstrap)

    def test_ssm_versions_refresh_both_lambdas_without_disclosing_values(self):
        self.migrate(True)
        self.records["/memo/prod/IP_BLACKLIST"] = "192.0.2.55"
        self.records["/memo/prod/TELEGRAM_LOG_LEVEL"] = "WARNING"

        def reader(*args, **kwargs):
            result = self.reader(*args, **kwargs)
            for row in result["Parameters"]:
                if row["Name"].endswith("IP_BLACKLIST"):
                    row["Version"] = 7
            return result

        with patch("aws.cloud_values", side_effect=lambda values, **kwargs: config.cloud_values(values, reader, **kwargs)):
            deployment = Deployment(self.path, dry_run=True, site_file=self.root / "data.json")
        with patch.object(deployment, "output", return_value="bucket"), patch.object(deployment, "deploy") as deploy:
            deployment.execute("deploy-infra")
        parameters = deploy.call_args.args[2]
        self.assertIn("RuntimeConfigVersion=0-0-1-7", parameters)
        self.assertNotIn("192.0.2.55", str(parameters))
        self.assertNotIn("WARNING", str(parameters))
        resources = load_template(Path(__file__).resolve().parents[1] / "cf.yml")["Resources"]
        for target in ("WebFunction", "ApiFunction"):
            env = resources[target]["Properties"]["Environment"]["Variables"]
            self.assertEqual(env["RUNTIME_CONFIG_VERSION"], "RuntimeConfigVersion")

    def test_scoped_cache_invalidation_and_atomic_build_version_update(self):
        link = self.root / "linked.env.prod"
        link.symlink_to(self.path)
        deployment = self.deployment(link)
        deployment.invalidation_paths = ["/", "/index.html", "/scripts.js"]
        with patch.object(deployment, "output", return_value="distribution"), patch.object(deployment, "run") as run:
            deployment.execute("invalidate")
            self.assertEqual(run.call_args.args[0][-3:], deployment.invalidation_paths)
        with patch("aws.ROOT", self.root), patch.object(deployment, "output", return_value="bucket"), patch.object(deployment, "run"):
            (self.root / ".code-build").mkdir()
            (self.root / ".code-build/api-version").write_text("fedcba9876543210\n")
            (self.root / ".code-build/web-version").write_text("aaaabbbbccccdddd\n")
            deployment.execute("upload-code")
        self.assertTrue(link.is_symlink())
        self.assertEqual(config.read_env(link)["API_LAMBDA_CODE_TIMESTAMP"], "fedcba9876543210")
        self.assertEqual(config.read_env(link)["WEB_LAMBDA_CODE_TIMESTAMP"], "aaaabbbbccccdddd")

    def test_failed_second_upload_preserves_both_versions(self):
        deployment = self.deployment(self.path)
        before = self.path.read_bytes()
        (self.root / ".code-build").mkdir()
        for name in ("web", "api"):
            (self.root / f".code-build/{name}-version").write_text("fedcba9876543210")
        with patch("aws.ROOT", self.root), patch.object(deployment, "output", return_value="bucket"), \
                patch.object(deployment, "run", side_effect=[None, ValueError("upload failed")]):
            with self.assertRaisesRegex(ValueError, "upload failed"):
                deployment.execute("upload-code")
        self.assertEqual(self.path.read_bytes(), before)

    def test_upload_single_package_keeps_other_version(self):
        deployment = self.deployment(self.path)
        (self.root / ".code-build").mkdir()
        for name in ("web", "api"):
            previous = config.read_env(self.path)
            (self.root / f".code-build/{name}-version").write_text("fedcba9876543210")
            with patch("aws.ROOT", self.root), patch.object(deployment, "output", return_value="bucket"), \
                    patch.object(deployment, "run") as run:
                deployment.execute("upload-" + name)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], f"s3://bucket/{name}-function-fedcba9876543210.zip")
            previous[f"{name.upper()}_LAMBDA_CODE_TIMESTAMP"] = "fedcba9876543210"
            self.assertEqual(config.read_env(self.path), previous)

    def test_targeted_deployment_omits_other_code_key(self):
        deployment = self.deployment(self.path)
        for name in ("web", "api"):
            with patch.object(deployment, "output", return_value="existing"), patch.object(deployment, "deploy") as deploy:
                deployment.execute("deploy-" + name)
            keys = [value for value in deploy.call_args.args[2] if "FuncS3Key=" in value]
            version = self.values[f"{name.upper()}_LAMBDA_CODE_TIMESTAMP"]
            self.assertEqual(keys, [f"{name.title()}FuncS3Key={name}-function-{version}.zip"])

    def test_production_scripts_resolve_stack_resources_and_clear_local_credentials(self):
        self.migrate(True)
        bootstrap = config.bootstrap_values(self.path)
        outputs = {"DynamoDBTableName": "memo-prod-app", "CognitoUserPoolId": "pool", "CognitoClientId": "client"}
        def reader(bootstrap, service, operation, *args, payload=None):
            if service == "ssm":
                return self.reader(bootstrap, service, operation, *args, payload=payload)
            self.assertEqual((service, operation), ("cloudformation", "describe-stacks"))
            return {"Stacks": [{"Outputs": [{"OutputKey": key, "OutputValue": value} for key, value in outputs.items()]}]}
        environment = config.script_environment(bootstrap, {"PATH": "/usr/bin", "STORAGE_BACKEND": "sqlite", "DYNAMODB_ENDPOINT": "http://localhost:8000", "MEMO_DB": "private.sqlite3", "AWS_SECRET_ACCESS_KEY": "local-dummy"}, reader)
        self.assertEqual(environment["STORAGE_BACKEND"], "dynamodb")
        self.assertEqual(environment["DYNAMODB_TABLE"], "memo-prod-app")
        self.assertEqual(environment["AUTH_PROVIDER"], "cognito")
        self.assertEqual(environment["PATH"], "/usr/bin")
        for name in ("MEMO_DB", "DYNAMODB_ENDPOINT", "AWS_SECRET_ACCESS_KEY"):
            self.assertNotIn(name, environment)
        with self.assertRaises(config.ConfigurationError):
            with patch("production_config.cloud_values", return_value=({}, {})):
                config.script_environment(bootstrap, {}, lambda *args, **kwargs: {"Stacks": []})

    def test_site_upload_captures_production_results_before_upload_and_stops_on_failure(self):
        deployment = self.deployment(self.path)
        site = {"title": "Production question", "purpose": "A public discussion", "party_a": "A", "party_b": "B"}
        snapshot = {"view": "top", "ranking": "all", "offset": 0, "limit": 10, "items": [], "config": site}
        with patch.object(deployment, "output", side_effect=lambda stack, key: "https://memo.example.test/" if key == "SiteURL" else "bucket"), patch("aws.fetch_initial_snapshot", return_value=snapshot) as fetch, patch("generate_site_build.build") as build, patch.object(deployment, "run") as upload:
            deployment.execute("upload-site")
            fetch.assert_called_once_with("https://memo.example.test/")
            self.assertEqual(build.call_args.kwargs["snapshot"], snapshot)
            self.assertEqual(build.call_args.kwargs["settings"], {"site": site})
            directory = build.call_args.args[0]
            self.assertNotEqual(directory.name, ".site-build")
            self.assertEqual(upload.call_args_list[0].args[0][2], str(directory))
            self.assertFalse(directory.exists())
            self.assertTrue(upload.call_args.args[0][3].endswith("/index.html"))
        with patch.object(deployment, "output", return_value="https://memo.example.test/"), patch("aws.fetch_initial_snapshot", side_effect=ValueError("Unavailable")), patch.object(deployment, "run") as upload:
            with self.assertRaises(ValueError):
                deployment.execute("upload-site")
            upload.assert_not_called()

    def test_snapshot_fetch_is_public_https_bounded_and_validated(self):
        snapshot = {"view": "top", "ranking": "all", "offset": 0, "limit": 10, "items": [], "config": {}}
        with patch("aws.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(snapshot).encode())) as fetch:
            self.assertEqual(fetch_initial_snapshot("https://memo.example.test/"), snapshot)
            self.assertEqual(fetch.call_args.args[0], "https://memo.example.test/api/state?ranking=all&view=top&offset=0&limit=10&chat=0")
        for payload in (b"invalid JSON", b"x" * 1_000_001, b'{"view":"newest"}'):
            with patch("aws.urllib.request.urlopen", return_value=io.BytesIO(payload)), self.assertRaises(ValueError):
                fetch_initial_snapshot("https://memo.example.test/")
        with patch("aws.urllib.request.urlopen") as fetch:
            for url in ("http://memo.example.test", "https://user:password@memo.example.test", "https://memo.example.test?secret=value"):
                with self.assertRaises(ValueError):
                    fetch_initial_snapshot(url)
            fetch.assert_not_called()

    def test_lock_resolves_shared_file_and_propagates_child_failure(self):
        link = self.root / "linked.env.prod"
        link.symlink_to(self.path)
        process = SimpleNamespace(pid=123, wait=lambda: 7)
        with patch("production_lock.subprocess.Popen", return_value=process) as spawn, patch("production_lock.fcntl.flock") as flock, contextlib.redirect_stdout(io.StringIO()):
            result = run_locked(link, ["make", "deploy"])
        self.assertEqual(result, 7)
        self.assertEqual(spawn.call_args.kwargs["env"]["PROD_ENV_FILE"], str(self.path))
        self.assertEqual(spawn.call_args.kwargs["env"]["PRODUCTION_LOCK_HELD"], "1")
        flock.assert_called_once()

    def test_worktree_config_is_private_local_and_has_independent_test_ports(self):
        source, target = self.root / "main", self.root / "feature"
        for path in (source, target):
            (path / "shared").mkdir(parents=True)
        (source / ".env").write_text("PROJECT_NAME=memo\nAUTH_PROVIDER=cognito\nGOOGLE_SIGN_IN_ENABLED=true\nAPP_STAGE=prod\n")
        (source / ".env.test").write_text("PROJECT_NAME=memo-tests\n")
        (source / "shared/data.json").write_text('{"question":"A local question?"}')
        ports = {".env": {"WEB_LAMBDA_PORT": 5310, "API_LAMBDA_PORT": 5311, "DYNAMODB_PORT": 5312}, ".env.test": {"WEB_LAMBDA_PORT": 6310, "API_LAMBDA_PORT": 6311, "DYNAMODB_PORT": 6312}}
        with patch("create_worktree.git", return_value=""):
            copy_configuration(source, target, "memo-feature", ports)
        local = config.read_env(target / ".env")
        self.assertEqual(local["AUTH_PROVIDER"], "local")
        self.assertEqual(local["GOOGLE_SIGN_IN_ENABLED"], "false")
        self.assertEqual(local["APP_STAGE"], "local")
        self.assertEqual(local["WEB_LAMBDA_PORT"], "5310")
        self.assertEqual(config.read_env(target / ".env.test.local")["WEB_LAMBDA_PORT"], "6310")
        self.assertEqual((target / ".env").stat().st_mode & 0o777, 0o600)
        self.assertTrue((target / ".env.prod").is_symlink())
        (target / ".env.prod").unlink()
        (target / ".env.prod").write_text("Different private configuration")
        with self.assertRaises(ValueError):
            link_production_env(source, target)

    def test_port_and_env_rewriting_preserves_unrelated_values(self):
        for value in ("0", "65536", "bad", "5200; command"):
            with self.assertRaises(SetupError):
                port_value(value)
        self.assertEqual(port_value("5300"), 5300)
        self.assertEqual(rewrite_env("KEY=keep\nPORT=1\nPORT=2\n", {"PORT": 3}), "KEY=keep\nPORT=3\n")

    def test_templates_match_deployment_parameters_and_outputs(self):
        with contextlib.redirect_stdout(io.StringIO()):
            validate()
        def incompatible(path):
            template = load_template(path)
            if path.name == "cf.yml":
                del template["Parameters"]["ParameterPrefix"]
            return template
        with patch("validate_infra.load_template", incompatible), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "deployment parameters"):
                validate()

    def test_stack_alias_controls_display_names_without_renaming_storage(self):
        deployment = self.deployment(self.path)
        deployment.stack = "new-name"
        with patch.object(deployment, "output", return_value="existing"), patch.object(deployment, "deploy") as deploy:
            deployment.execute("deploy-infra")
        self.assertEqual(deploy.call_args.args[1], "new-name")
        self.assertIn("DeploymentName=new-name", deploy.call_args.args[2])
        resources = load_template(Path(__file__).resolve().parents[1] / "cf.yml")["Resources"]
        for logical_id in ("DynamoDBTable", "AuditTable", "SecurityTable", "UserPoolDomain", "ApiFunction", "WebFunction"):
            self.assertIn("${AWS::StackName}", str(resources[logical_id]["Properties"]))
        for logical_id in ("UserPool", "HttpApi", "SiteCachePolicy", "DisabledCachePolicy", "SecurityHeaders", "OriginAccessControl"):
            self.assertIn("${DeploymentName}", str(resources[logical_id]["Properties"]))

    def test_no_redirect_stack_without_explicit_list(self):
        deployment = self.deployment(self.path)
        deployment.settings.update(REDIRECT_DOMAIN_NAME="stale.example", REDIRECT_HOSTED_ZONE_ID="ZOLD")
        with patch("domain_redirects.aws_json") as reader, patch.object(deployment, "output", return_value="existing"), \
                patch.object(deployment, "deploy") as deploy, patch("domain_redirects.redirect_template") as build:
            for data in (None, {}, {"migration_domain": "old.example", "redirect_domains": []}):
                if data is not None:
                    deployment.site_file.write_text(json.dumps(data))
                deploy.reset_mock()
                deployment.execute("deploy-cert")
                deployment.execute("deploy-infra")
                self.assertEqual([c.args[1] for c in deploy.call_args_list], ["memo-prod-cert", "memo-prod"])
                for call in deploy.call_args_list:
                    self.assertIn("RedirectDomainName=", call.args[2])
                    self.assertIn("RedirectHostedZoneId=", call.args[2])
            reader.assert_not_called()
            build.assert_not_called()
        resources = load_template(Path(__file__).resolve().parents[1] / "cf.yml")["Resources"]
        self.assertNotIn("Condition", resources["CanonicalDNS"])
        for group in ("DNS", "RedirectWWW"):
            self.assertEqual(resources[group]["Condition"], "HasRedirect")

    def test_deploy_uses_only_listed_redirect_domains(self):
        deployment = self.deployment(self.path)
        def zone(settings, *args):
            name = args[args.index("--dns-name") + 1]
            return {"HostedZones": [{"Name": name + ".", "Config": {"PrivateZone": False},
                                     "Id": "/hostedzone/Z" + name.split(".")[0].upper()}]}

        hosts = []

        def capture(template, stack, extra=(), **kwargs):
            if stack.endswith("-redirects"):
                self.assertEqual(kwargs["region"], "us-east-1")
                resources = json.loads(Path(template).read_text())["Resources"]
                hosts.extend(resources["Distribution"]["Properties"]["DistributionConfig"]["Aliases"])

        with patch("domain_redirects.aws_json", side_effect=zone), patch.object(deployment, "output", return_value="existing"), \
                patch.object(deployment, "deploy", side_effect=capture) as deploy:
            for names in (["old.example", "extra.example"], ["extra.example", "old.example"], ["extra.example"], ["old.example"]):
                deployment.site_file.write_text(json.dumps({"domain_name": "memo.example.test",
                                                            "migration_domain": "old.example", "redirect_domains": names}))
                deploy.reset_mock()
                deployment.execute("deploy-cert")
                hosts.clear()
                deployment.execute("deploy-infra")
                for call in deploy.call_args_list[:2]:
                    legacy = "old.example" in names
                    self.assertIn("RedirectDomainName=" + ("old.example" if legacy else ""), call.args[2])
                    self.assertIn("RedirectHostedZoneId=" + ("ZOLD" if legacy else ""), call.args[2])
                if "extra.example" in names:
                    self.assertEqual(hosts, ["extra.example", "www.extra.example"])
                    self.assertEqual(deploy.call_args.args[1], "memo-prod-redirects")
                else:
                    self.assertEqual(deploy.call_count, 2)

    def test_invalid_redirect_configuration_stops_before_cloudformation(self):
        deployment = self.deployment(self.path)
        with patch.object(deployment, "deploy") as deploy, patch("domain_redirects.aws_json") as reader:
            for value in ("example.org", None, [42], ["www.example.org"], ["memo.example.test"],
                          ["https://bad.example"], ["foo.example", "foo.example"], ["bad-.example"]):
                deployment.site_file.write_text(json.dumps({"redirect_domains": value}))
                with self.assertRaises(ValueError):
                    deployment.execute("deploy-cert")
            deployment.site_file.write_text('{"domain_name":"different.example"}')
            with self.assertRaises(ValueError):
                deployment.execute("deploy-infra")
            reader.assert_not_called()
            deployment.site_file.write_text('{"redirect_domains":["unknown.example"]}')
            reader.return_value = {"HostedZones": []}
            with self.assertRaisesRegex(ValueError, "public zone"):
                deployment.execute("deploy-infra")
            deploy.assert_not_called()

    def test_redirect_domains_cover_assets_api_and_homepage(self):
        resources = load_template(Path(__file__).resolve().parents[1] / "cf.yml")["Resources"]
        distribution = resources["Distribution"]["Properties"]["DistributionConfig"]
        assets = distribution["DefaultCacheBehavior"]["FunctionAssociations"]["Fn::If"]
        self.assertEqual(assets, ["HasRedirect", [{"EventType": "viewer-request", "FunctionARN": "ViewerAddress.FunctionARN"}], "AWS::NoValue"])
        for behavior in distribution["CacheBehaviors"]:
            self.assertEqual(behavior["FunctionAssociations"][0]["EventType"], "viewer-request")
            self.assertEqual(behavior["ViewerProtocolPolicy"], "redirect-to-https")
        function = resources["ViewerAddress"]["Properties"]["FunctionCode"]
        function = function.replace("${DomainName}", "new.example").replace("${RedirectDomainName}", "old.example")
        subprocess.run(["node", "-"], input=function + """
const assert = require('node:assert/strict');
function visit(host, uri) {
  return handler({viewer: {ip: '192.0.2.1'}, request: {uri, headers: {host: {value: host}},
    querystring: {q: {value: 'a%20b'}, id: {multiValue: [{value: '1'}, {value: '2'}]}}}});
}
for (const host of ['old.example', 'www.old.example', 'WWW.NEW.EXAMPLE']) {
  for (const path of ['/', '/index.html', '/api/health', '/social.png']) {
    const result = visit(host, path);
    assert.equal(result.statusCode, 308);
    assert.equal(result.headers.location.value, 'https://new.example' + path + '?q=a%20b&id=1&id=2');
  }
}
assert.equal(visit('new.example', '/').uri, '/api/home');
assert.equal(visit('new.example', '/index.html').uri, '/api/home');
assert.equal(visit('new.example', '/social.png').uri, '/social.png');
""", check=True, text=True)

    def test_homepage_paths_use_uncached_web_rendering(self):
        resources = load_template(Path(__file__).resolve().parents[1] / "cf.yml")["Resources"]
        distribution = resources["Distribution"]["Properties"]["DistributionConfig"]
        self.assertNotIn("DefaultRootObject", distribution)
        self.assertEqual(distribution["DefaultCacheBehavior"]["TargetOriginId"], "site")
        paths = {entry["PathPattern"]: entry for entry in distribution["CacheBehaviors"]}
        for path in ("/", "/index.html"):
            self.assertEqual(paths[path]["TargetOriginId"], "api")
            self.assertEqual(paths[path]["CachePolicyId"], "DisabledCachePolicy")
            self.assertEqual(paths[path]["OriginRequestPolicyId"], "b689b0a8-53d0-40ab-baf2-68738e2966ac")
            self.assertEqual(paths[path]["FunctionAssociations"], paths["/api/*"]["FunctionAssociations"])
        self.assertIn("event.request.uri = '/api/home'", resources["ViewerAddress"]["Properties"]["FunctionCode"])

        self.assertEqual(resources["WebRoute"]["Properties"]["RouteKey"], "ANY /api/home")
        self.assertEqual(resources["WebIntegration"]["Properties"]["IntegrationUri"], "WebFunction.Arn")
        self.assertTrue(resources["WebPermission"]["Properties"]["SourceArn"].endswith("/*/*/api/home"))
        self.assertEqual(resources["WebFunction"]["Properties"]["Code"]["S3Key"], "WebFuncS3Key")
        self.assertEqual({name for name, resource in resources.items() if resource["Type"] == "AWS::Lambda::Function"},
                         {"ApiFunction", "WebFunction"})
        self.assertNotIn("LambdaConfig", resources["UserPool"]["Properties"])
        self.assertEqual(resources["GoogleProvider"]["Properties"]["UserPoolId"], "UserPool")
        self.assertNotIn("AdminLinkProviderForUser", str(resources))
        self.assertEqual(resources["WebFunction"]["Properties"]["Environment"], resources["ApiFunction"]["Properties"]["Environment"])
        statements = resources["WebRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        writes = [entry for entry in statements if entry.get("Resource") == "DynamoDBTable.Arn" and "Condition" in entry]
        self.assertEqual(len(writes), 1)
        self.assertCountEqual(writes[0]["Action"], ["dynamodb:PutItem", "dynamodb:UpdateItem"])
        self.assertEqual(writes[0]["Condition"], {
            "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["DIRECTORY#visitors", "STATS"]},
            "Null": {"dynamodb:LeadingKeys": "false"},
        })
        grants = {entry["Resource"]: entry["Action"] for entry in statements if "Resource" in entry and "Condition" not in entry}
        self.assertCountEqual(grants["DynamoDBTable.Arn"], ["dynamodb:GetItem", "dynamodb:BatchGetItem", "dynamodb:Query"])
        self.assertEqual(grants["SecurityTable.Arn"], "dynamodb:PutItem")
        self.assertNotIn("AuditTable.Arn", grants)

    def test_https_and_access_log_policy_match_the_ported_practices(self):
        root = Path(__file__).resolve().parents[1]
        resources = load_template(root / "cf.yml")["Resources"]
        stage = resources["ApiStage"]["Properties"]
        self.assertIn("ApiAccessLogGroup", stage["AccessLogSettings"]["DestinationArn"])
        record = json.loads(stage["AccessLogSettings"]["Format"])
        self.assertIn("requestId", record)
        self.assertNotIn("queryString", record)
        self.assertNotIn("authorization", record)
        self.assertEqual(resources["ApiAccessLogGroup"]["Properties"]["RetentionInDays"], 14)
        private = resources["SecurityTable"]["Properties"]
        self.assertEqual(private["TimeToLiveSpecification"], {"AttributeName": "expires_at", "Enabled": True})
        self.assertNotIn("PointInTimeRecoverySpecification", private)
        self.assertNotIn("TimeToLiveSpecification", resources["AuditTable"]["Properties"])
        statements = resources["ApiRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
        grants = [entry for entry in statements if "SecurityTable.Arn" in str(entry) or "AuditTable.Arn" in str(entry)]
        self.assertEqual([entry["Action"] for entry in grants], ["dynamodb:PutItem"])
        distribution = resources["Distribution"]["Properties"]["DistributionConfig"]
        secret = resources["ApiFunction"]["Properties"]["Environment"]["Variables"]["EDGE_SECRET"]
        self.assertEqual(distribution["Origins"][1]["OriginCustomHeaders"][0]["HeaderValue"], secret)
        self.assertEqual(distribution["HttpVersion"], "http2and3")
        self.assertTrue(distribution["DefaultCacheBehavior"]["Compress"])
        encodings = resources["SiteCachePolicy"]["Properties"]["CachePolicyConfig"]["ParametersInCacheKeyAndForwardedToOrigin"]
        self.assertTrue(encodings["EnableAcceptEncodingBrotli"])
        self.assertTrue(encodings["EnableAcceptEncodingGzip"])
        self.assertEqual(distribution["DefaultCacheBehavior"]["ViewerProtocolPolicy"], "redirect-to-https")


    def test_invalidation_requires_exact_explicit_paths_before_any_aws_call(self):
        deployment = self.deployment(self.path)
        for paths in ([], ["/*"], ["/assets/*"], ["/assets/"], ["//other/path"], ["/a?b"], ["/a b"]):
            deployment.invalidation_paths = paths
            with self.subTest(paths=paths), patch.object(deployment, "output") as output:
                with self.assertRaises(ValueError):
                    deployment.execute("invalidate")
                output.assert_not_called()

    def test_large_application_templates_use_the_existing_code_bucket(self):
        deployment = self.deployment(self.path)
        with patch.object(deployment, "output", return_value="existing-bucket"), \
                patch.object(deployment, "run", side_effect=["null", "No changes to deploy. Stack memo-prod is up to date"]) as run:
            deployment.execute("deploy-infra")
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--s3-bucket") + 1], "existing-bucket")
        self.assertEqual(command[command.index("--s3-prefix") + 1], "cloudformation")

    def test_review_resolves_every_page_and_executes_only_the_reviewed_change_set(self):
        deployment = self.deployment(self.path)
        arn = "arn:aws:cloudformation:us-west-2:123456789012:changeSet/test-plan/abc-123"
        stack = {"Status": "UPDATE_COMPLETE", "Tags": [{"Key": "Existing", "Value": "keep"}]}
        ready = {"ChangeSetId": arn, "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE"}
        unchanged = json.dumps({"Properties": {"IntegrationUri": "private-arn"}})
        first = {**ready, "NextToken": "opaque", "Changes": [{"ResourceChange": {
            "Action": "Modify", "LogicalResourceId": "ApiIntegration", "ResourceType": "AWS::ApiGatewayV2::Integration",
            "BeforeContext": unchanged, "AfterContext": unchanged, "Replacement": "False"}}]}
        second = {**ready, "Changes": [{"ResourceChange": {
            "Action": "Modify", "LogicalResourceId": "WebFunction", "ResourceType": "AWS::Lambda::Function",
            "BeforeContext": json.dumps({"Properties": {"MemorySize": 256, "Environment": "private-old"}}),
            "AfterContext": json.dumps({"Properties": {"MemorySize": 512, "Environment": "private-new"}}),
            "Replacement": "True"}}, {"ResourceChange": {
                "Action": "Remove", "LogicalResourceId": "SignUpFunction", "ResourceType": "AWS::Lambda::Function"}}]}
        replies = [json.dumps(stack), "aws cloudformation describe-change-set --change-set-name " + arn,
                   json.dumps(first), json.dumps(second), "", ""]
        with patch.object(deployment, "output", return_value="bucket"), patch.object(deployment, "run", side_effect=replies) as run, \
                patch("builtins.input", return_value="yes"), contextlib.redirect_stdout(io.StringIO()) as output:
            deployment.execute("deploy-web")
        commands = [call.args[0] for call in run.call_args_list]
        self.assertIn("--no-execute-changeset", commands[1])
        self.assertEqual(commands[1][commands[1].index("--parameter-overrides") + 1:],
                         ["WebFuncS3Key=web-function-1111222233334444.zip", "--tags", "Existing=keep"])
        self.assertTrue(all("--include-property-values" in cmd for cmd in commands[2:4]))
        self.assertEqual(commands[3][-2:], ["--starting-token", "opaque"])
        self.assertEqual(commands[4], ["cloudformation", "execute-change-set", "--stack-name", "memo-prod", "--change-set-name", arn])
        self.assertEqual(commands[5][1:3], ["wait", "stack-update-complete"])
        self.assertNotIn("private-", output.getvalue())
        for label in ("ApiIntegration", "no visible property difference", "REPLACEMENT", "REMOVAL", "MemorySize 256 → 512"):
            self.assertIn(label, output.getvalue())

    def test_new_stack_needs_approval_and_waits_for_creation(self):
        deployment = self.deployment(self.path)
        arn = "arn:aws:cloudformation:us-west-2:123456789012:changeSet/new-code/abc"
        plan = "aws cloudformation describe-change-set --change-set-name " + arn
        page = {"ChangeSetId": arn, "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE",
                "Changes": [{"ResourceChange": {"Action": "Add", "LogicalResourceId": "CodeBucket",
                                                "ResourceType": "AWS::S3::Bucket"}}]}
        for answer in (EOFError, "y"):
            replies = ["null", plan, json.dumps(page), "", ""]
            with patch.object(deployment, "run", side_effect=replies) as run, \
                    patch("builtins.input", side_effect=[answer]), contextlib.redirect_stdout(io.StringIO()):
                if answer is EOFError:
                    with self.assertRaises(ValueError):
                        deployment.execute("deploy-code")
                    self.assertEqual(run.call_count, 3)
                else:
                    deployment.execute("deploy-code")
                    self.assertEqual(run.call_args.args[0][1:3], ["wait", "stack-create-complete"])

    def test_review_rejects_stale_incomplete_or_declined_change_sets(self):
        deployment = self.deployment(self.path)
        arn = "arn:aws:cloudformation:us-west-2:123456789012:changeSet/example/abc"
        plan = "aws cloudformation describe-change-set --change-set-name " + arn
        ready = {"ChangeSetId": arn, "Status": "CREATE_COMPLETE", "ExecutionStatus": "AVAILABLE", "Changes": []}
        for pages in ([{**ready, "ChangeSetId": "different"}], [{**ready, "ExecutionStatus": "OBSOLETE"}],
                      [{**ready, "NextToken": "loop"}] * 2, [ready]):
            replies = ["null", plan, *map(json.dumps, pages)]
            with patch.object(deployment, "run", side_effect=replies) as run, patch("builtins.input", return_value="no"), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
                deployment.execute("deploy-code")
            self.assertNotIn("execute-change-set", [call.args[0][1] for call in run.call_args_list])

    def test_maintenance_resolves_under_lock_then_releases_before_exec(self):
        import fcntl
        def environment(bootstrap, inherited):
            self.assertEqual(inherited["PRODUCTION_LOCK_HELD"], "1")
            return {**inherited, "DYNAMODB_TABLE": "memo-prod"}
        def execute(program, command, env):
            self.assertNotIn("PRODUCTION_LOCK_HELD", env)
            self.assertEqual(env["DYNAMODB_TABLE"], "memo-prod")
            with (self.root / ".production-deploy.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.dict(os.environ, {}, clear=True), patch.object(config, "script_environment", side_effect=environment), patch.object(config.os, "execvpe", side_effect=execute) as execute_mock, contextlib.redirect_stdout(io.StringIO()):
            config.main(["--env-file", str(self.path), "run", "--", "maintenance"])
        execute_mock.assert_called_once()

    def test_nested_matching_lock_does_not_reacquire_or_spawn_a_session(self):
        inherited = {"PRODUCTION_LOCK_HELD": "1", "PROD_ENV_FILE": str(self.path.resolve())}
        with patch.dict(os.environ, inherited, clear=True), patch("production_lock.fcntl.flock") as flock, patch("production_lock.subprocess.run", return_value=SimpleNamespace(returncode=4)) as run:
            with production_lock(self.path) as environment:
                self.assertEqual(environment["PROD_ENV_FILE"], str(self.path.resolve()))
            self.assertEqual(run_locked(self.path, ["make", "deploy"]), 4)
        flock.assert_not_called()
        run.assert_called_once()
