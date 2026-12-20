"""Familiar deployment operations with explicit .env.prod configuration.

No dotenv file is executed as shell code. Commands use argv arrays, and production
settings never inherit local .env values. This module does nothing on import.
"""

import argparse
import json
import re
import shlex
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from production_config import bootstrap_values, cloud_values, write_bootstrap


def fetch_initial_snapshot(site_url):
    parsed = urlsplit(site_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("The production snapshot requires an HTTPS site URL")
    url = site_url.rstrip("/") + "/api/state?ranking=all&view=top&offset=0&limit=10"
    try:
        with urllib.request.urlopen(url, timeout=15) as response:
            payload = response.read(1_000_001)
        if len(payload) > 1_000_000:
            raise ValueError("Initial snapshot is too large")
        snapshot = json.loads(payload)
    except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError):
        raise ValueError("Could not read the deployed public results; site upload was stopped") from None
    if not isinstance(snapshot, dict) or snapshot.get("view") != "top" or snapshot.get("ranking") != "all" or snapshot.get("offset") != 0 or snapshot.get("limit") != 10 or not isinstance(snapshot.get("items"), list) or not isinstance(snapshot.get("config"), dict):
        raise ValueError("Invalid initial results snapshot; site upload was stopped")
    return snapshot

ROOT = Path(__file__).resolve().parent.parent


def read_env(path):
    settings = {}
    for number, raw in enumerate(Path(path).read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValueError(f"Invalid environment assignment at line {number}")
        value = value.strip()
        if value.startswith(("'", '"')):
            parts = shlex.split(value)
            if len(parts) != 1:
                raise ValueError(f"Invalid quoted value at line {number}")
            value = parts[0]
        settings[key] = value
    return settings


def validate_invalidation_paths(paths):
    if not paths:
        raise ValueError("List the exact changed paths with --paths; no cache invalidation runs by default")
    for path in paths:
        if (not isinstance(path, str) or not path.startswith("/") or path.startswith("//")
                or any(char.isspace() or ord(char) < 32 for char in path)
                or any(char in path for char in ("*", "?", "#", "\\"))
                or (path != "/" and path.endswith("/"))):
            raise ValueError("Invalidation requires exact file paths (or /); wildcards and directories are not allowed")


class Deployment:
    def __init__(self, env_file, dry_run=False):
        self.path = Path(env_file).resolve()
        self.settings = read_env(self.path)
        if "PROD_CONFIG_PREFIX" in self.settings or "PROD_SECRETS_PREFIX" in self.settings:
            bootstrap = bootstrap_values(self.path)
            if not bootstrap.get("PROD_CONFIG_PREFIX"):
                raise ValueError("Production configuration prefixes must be nonempty")
            from production_config import LOCAL_KEYS
            if set(bootstrap) - LOCAL_KEYS:
                raise ValueError("Cloud mode requires a bootstrap-only .env.prod")
            config, _ = cloud_values(bootstrap)
            self.settings = {**config, **bootstrap}
        else:
            from production_config import SECRET_KEYS
            if not dry_run or set(self.settings) & SECRET_KEYS:
                raise ValueError("Migrate production configuration to SSM before deploying")
        self.dry_run = dry_run
        self.invalidation_paths = []
        required = ("AWS_STACK", "AWS_PROJECT", "AWS_REGION", "AWS_OWNER", "APP_STAGE")
        missing = [key for key in required if not self.settings.get(key)]
        if missing:
            raise ValueError(f"Missing values in {self.path.name}: {', '.join(missing)}")
        if self.settings["APP_STAGE"] not in ("dev", "test", "prod"):
            raise ValueError("APP_STAGE must be dev, test, or prod")
        self.stack = self.settings["AWS_STACK"]

    def run(self, arguments, region=None, capture=False):
        command = ["aws", *arguments, "--profile", self.settings.get("AWS_PROFILE") or self.settings["AWS_PROJECT"], "--region", region or self.settings["AWS_REGION"], "--no-cli-pager"]
        if self.dry_run:
            print(json.dumps(command))
            return "dry-run-value"
        result = subprocess.run(command, check=True, text=True, capture_output=capture)
        return result.stdout.strip() if capture else ""

    def output(self, stack, key, region=None):
        value = self.run(["cloudformation", "describe-stacks", "--stack-name", stack, "--query", f"Stacks[0].Outputs[?OutputKey=='{key}'].OutputValue | [0]", "--output", "text"], region=region, capture=True)
        if not value or value == "None":
            raise ValueError(f"Stack {stack} has no {key} output")
        return value

    def deploy(self, template, stack, extra=(), region=None, template_bucket=None):
        settings = self.settings
        upload = ["--s3-bucket", template_bucket, "--s3-prefix", "cloudformation"] if template_bucket else []
        self.run(["cloudformation", "deploy", "--template-file", str(ROOT / template), "--stack-name", stack, *upload, "--capabilities", "CAPABILITY_IAM", "--no-fail-on-empty-changeset", "--parameter-overrides", f"Project={settings['AWS_PROJECT']}", f"Owner={settings['AWS_OWNER']}", f"Stage={settings['APP_STAGE']}", *extra, "--tags", f"Project={settings['AWS_PROJECT']}", f"Owner={settings['AWS_OWNER']}", f"Stage={settings['APP_STAGE']}"], region=region)

    def require_domain(self):
        if not self.settings.get("DOMAIN_NAME") or not self.settings.get("HOSTED_ZONE_ID"):
            raise ValueError("Set DOMAIN_NAME and HOSTED_ZONE_ID in .env.prod")

    def execute(self, action):
        settings = self.settings
        if action == "login":
            return self.run(["login"])
        if action.startswith("get-"):
            suffix = {"get-cert": "-cert", "get-code": "-code", "get-infra": ""}[action]
            return self.run(["cloudformation", "describe-stack-events", "--stack-name", self.stack + suffix, "--query", "StackEvents[:12].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]", "--output", "table"], region="us-east-1" if action == "get-cert" else None)
        if action == "deploy-code":
            return self.deploy("cf-code.yml", self.stack + "-code")
        if action == "deploy-cert":
            self.require_domain()
            return self.deploy("cf-cert.yml", self.stack + "-cert", [f"DomainName={settings['DOMAIN_NAME']}", f"HostedZoneId={settings['HOSTED_ZONE_ID']}"], region="us-east-1")
        if action == "upload-code":
            version = (ROOT / ".code-build/api-version").read_text().strip()
            if not re.fullmatch(r"[a-f0-9]{16}", version):
                raise ValueError("Invalid code build version")
            archive = ROOT / f".code-build/api-function-{version}.zip"
            bucket = self.output(self.stack + "-code", "CodeBucketName")
            self.run(["s3", "cp", str(archive), f"s3://{bucket}/{archive.name}"])
            if not self.dry_run:
                state = read_env(self.path)
                state["API_LAMBDA_CODE_TIMESTAMP"] = version
                write_bootstrap(self.path, state)
            return
        if action == "deploy-infra":
            self.require_domain()
            version = settings.get("API_LAMBDA_CODE_TIMESTAMP", "")
            if not re.fullmatch(r"[a-f0-9]{16}", version):
                raise ValueError("Run make deploy-code-files first to upload a versioned Lambda ZIP")
            certificate = self.output(self.stack + "-cert", "CertificateArn", "us-east-1")
            bucket = self.output(self.stack + "-code", "CodeBucketName")
            return self.deploy("cf.yml", self.stack, [f"ParameterPrefix={settings.get('PROD_CONFIG_PREFIX', '')}", f"Env={settings.get('APP_ENV') or 'dev'}", f"GoogleCredentialsSecretArn={settings.get('GOOGLE_CREDENTIALS_SECRET_ARN', '')}", f"SESSourceArn={settings.get('SES_SOURCE_ARN', '')}", f"SESFromEmail={settings.get('SES_FROM_EMAIL', '')}", f"DomainName={settings['DOMAIN_NAME']}", f"HostedZoneId={settings['HOSTED_ZONE_ID']}", f"CertificateArn={certificate}", f"CodeBucketName={bucket}", f"ApiFuncS3Key=api-function-{version}.zip"], template_bucket=bucket)
        if action == "upload-site":
            bucket = self.output(self.stack, "SiteBucketName")
            if not self.dry_run:
                from generate_site_build import build
                snapshot = fetch_initial_snapshot(self.output(self.stack, "SiteURL"))
                build(ROOT / ".site-build", snapshot=snapshot, settings={"site": snapshot["config"]})
            self.run(["s3", "sync", str(ROOT / ".site-build"), f"s3://{bucket}", "--cache-control", "public,max-age=300"])
            for filename in ("share.mjs", "feed.mjs", "auth.mjs", "forms.mjs"):
                self.run(["s3", "cp", str(ROOT / ".site-build" / filename), f"s3://{bucket}/{filename}", "--content-type", "text/javascript", "--cache-control", "public,max-age=300"])
            return self.run(["s3", "cp", str(ROOT / ".site-build/index.html"), f"s3://{bucket}/index.html", "--content-type", "text/html; charset=utf-8", "--cache-control", "no-cache"])
        if action == "invalidate":
            validate_invalidation_paths(self.invalidation_paths)
            distribution = self.output(self.stack, "DistributionId")
            return self.run(["cloudfront", "create-invalidation", "--distribution-id", distribution, "--paths", *self.invalidation_paths])
        raise ValueError(f"Unknown operation: {action}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env.prod")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--paths", nargs="+", default=[], help="Exact changed-file paths; wildcards are not allowed")
    parser.add_argument("action", choices=("login", "deploy-cert", "get-cert", "deploy-code", "get-code", "upload-code", "deploy-infra", "get-infra", "upload-site", "invalidate"))
    args = parser.parse_args()
    try:
        # Login must work before cloud-mode configuration can be read.
        if args.action == "login":
            identity = bootstrap_values(args.env_file)
            return subprocess.run(["aws", "login", "--profile", identity.get("AWS_PROFILE") or identity["AWS_PROJECT"], "--region", identity["AWS_REGION"], "--no-cli-pager"], check=True)
        if args.action == "invalidate":
            validate_invalidation_paths(args.paths)
        deployment = Deployment(args.env_file, args.dry_run)
        deployment.invalidation_paths = args.paths
        deployment.execute(args.action)
    except (ValueError, FileNotFoundError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
