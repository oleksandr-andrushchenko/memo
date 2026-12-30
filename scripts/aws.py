"""Familiar deployment operations with explicit .env.prod configuration.

No dotenv file is executed as shell code. Commands use argv arrays, and production
settings never inherit local .env values. This module does nothing on import.
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from change_sets import review
from domain_redirects import deploy_redirects, public_zone, read_domains
from production_config import (
    CONFIG_KEYS, LOCAL_KEYS, RUNTIME_KEYS, SECRET_KEYS, aws_json, bootstrap_values, cloud_values, read_env,
    validate_settings, write_bootstrap,
)


def fetch_initial_snapshot(site_url):
    parsed = urlsplit(site_url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("The production snapshot requires an HTTPS site URL")
    url = site_url.rstrip("/") + "/api/state?ranking=all&view=top&offset=0&limit=10&chat=0"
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


def check_settings(path):
    values = bootstrap_values(path)
    if values.get("PROD_CONFIG_PREFIX"):
        if set(values) - LOCAL_KEYS:
            raise ValueError("Cloud mode requires a bootstrap-only .env.prod")
        versions = {}
        settings, _ = cloud_values(values, versions=versions)
        # Change both execution environments when SSM changes, even for identical ZIPs.
        revision = "-".join(str(versions.get(key, 0)) for key in RUNTIME_KEYS)
        return {**values, **settings, "RUNTIME_CONFIG_VERSION": revision}
    if "PROD_SECRETS_PREFIX" in values:
        raise ValueError("Missing production configuration prefix")
    if set(values) - LOCAL_KEYS - CONFIG_KEYS - SECRET_KEYS:
        raise ValueError("Review unknown migration settings")
    validate_settings(values, values)
    return values


def check_aws(values, expected_account=None):
    if not shutil.which("aws"):
        raise ValueError("Install the AWS CLI before deploying")
    account = aws_json(values, "sts", "get-caller-identity").get("Account", "")
    if not re.fullmatch(r"[0-9]{12}", account) or (expected_account and account != expected_account):
        raise ValueError("Unexpected AWS account")
    zone = aws_json(values, "route53", "get-hosted-zone", "--id", values["HOSTED_ZONE_ID"])["HostedZone"]
    domain = values["DOMAIN_NAME"].lower().rstrip(".")
    suffix = zone["Name"].lower().rstrip(".")
    if zone["Config"]["PrivateZone"] or not suffix or not domain or not ("." + domain).endswith("." + suffix):
        raise ValueError("The public hosted zone must cover DOMAIN_NAME")
    print(f"Verified AWS account {account} and public hosted zone")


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
    def __init__(self, env_file, dry_run=False, *, site_file=None):
        self.site_file = Path(site_file) if site_file else ROOT / "shared/data.json"
        self.path = Path(env_file).resolve()
        self.settings = read_env(self.path)
        if "PROD_CONFIG_PREFIX" in self.settings or "PROD_SECRETS_PREFIX" in self.settings:
            self.settings = check_settings(self.path)
        else:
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

    def run(self, arguments, region=None, capture=False, *, allow_missing_stack=False):
        command = ["aws", *arguments, "--profile", self.settings.get("AWS_PROFILE") or self.settings["AWS_PROJECT"], "--region", region or self.settings["AWS_REGION"], "--no-cli-pager"]
        if self.dry_run:
            print(json.dumps(command))
            return "dry-run-value"
        result = subprocess.run(command, text=True, capture_output=True)
        if result.returncode:
            if allow_missing_stack and "ValidationError" in result.stderr and "does not exist" in result.stderr:
                return "null"
            raise ValueError(f"AWS {arguments[0]} {arguments[1]} failed. Check login, permissions and stack status")
        if capture:
            return result.stdout.strip()
        if arguments[1] == "describe-stack-events":
            print(result.stdout.strip())
        return ""

    def output(self, stack, key, region=None):
        value = self.run(["cloudformation", "describe-stacks", "--stack-name", stack, "--query", f"Stacks[0].Outputs[?OutputKey=='{key}'].OutputValue | [0]", "--output", "text"], region=region, capture=True)
        if not value or value == "None":
            raise ValueError(f"Stack {stack} has no {key} output")
        return value

    def deploy(self, template, stack, extra=(), region=None, template_bucket=None, *, code_only=False):
        settings = self.settings
        region = region or settings["AWS_REGION"]
        current = None
        if not self.dry_run:
            current = json.loads(self.run([
                "cloudformation", "describe-stacks", "--stack-name", stack,
                "--query", "Stacks[0].{Status:StackStatus,Tags:Tags}", "--output", "json",
            ], region=region, capture=True, allow_missing_stack=True))
        creating = not current or current["Status"] == "REVIEW_IN_PROGRESS"
        if code_only and creating and not self.dry_run:
            raise ValueError("Deploy the application stack before a single code update")
        defaults = [f"Project={settings['AWS_PROJECT']}", f"Owner={settings['AWS_OWNER']}", f"Stage={settings['APP_STAGE']}"]
        tags = defaults if creating else [f"{tag['Key']}={tag['Value']}" for tag in current.get("Tags") or []]
        upload = ["--s3-bucket", template_bucket, "--s3-prefix", "cloudformation"] if template_bucket else []
        result = self.run([
            "cloudformation", "deploy", "--template-file", str(ROOT / template), "--stack-name", stack, *upload,
            "--capabilities", "CAPABILITY_IAM", "--no-fail-on-empty-changeset", "--no-execute-changeset",
            "--parameter-overrides", *([] if code_only else defaults), *extra, *(["--tags", *tags] if tags else []),
        ], region=region, capture=True)
        if self.dry_run:
            return
        # The deploy command returns a suggested describe-change-set command, not JSON.
        match = re.search(r"--change-set-name (arn:[a-z0-9-]+:cloudformation:[a-z0-9-]+:[0-9]+:changeSet/[A-Za-z0-9-]+/[A-Za-z0-9-]+)(?:\s|$)", result)
        if not match:
            if "No changes to deploy" in result:
                print(f"No changes to deploy for {stack}")
                return
            raise ValueError("Missing CloudFormation change set ID")
        change_set = match[1]
        review(self.run, stack, change_set, region)
        self.run(["cloudformation", "execute-change-set", "--stack-name", stack, "--change-set-name", change_set], region=region)
        waiter = "stack-create-complete" if creating else "stack-update-complete"
        self.run(["cloudformation", "wait", waiter, "--stack-name", stack], region=region)

    def require_domain(self):
        if not self.settings.get("DOMAIN_NAME") or not self.settings.get("HOSTED_ZONE_ID"):
            raise ValueError("Set DOMAIN_NAME and HOSTED_ZONE_ID in .env.prod")

    def domain_parameters(self):
        self.require_domain()
        target = self.settings["DOMAIN_NAME"]
        primary, additional = read_domains(self.site_file, target)
        names = ([primary] if primary else []) + additional
        zones = {name: f"ZDRYRUN{i}" if self.dry_run else public_zone(self.settings, name)
                 for i, name in enumerate(names)}
        params = [f"DomainName={target}", f"HostedZoneId={self.settings['HOSTED_ZONE_ID']}",
                  f"RedirectDomainName={primary}", f"RedirectHostedZoneId={zones.pop(primary, '')}"]
        return params, zones

    def execute(self, action):
        settings = self.settings
        if action.startswith("get-"):
            suffix = {"get-cert": "-cert", "get-code": "-code", "get-infra": ""}[action]
            return self.run(["cloudformation", "describe-stack-events", "--stack-name", self.stack + suffix, "--query", "StackEvents[:12].[Timestamp,LogicalResourceId,ResourceStatus]", "--output", "table"], region="us-east-1" if action == "get-cert" else None)
        if action == "deploy-code":
            return self.deploy("cf-code.yml", self.stack + "-code")
        if action == "deploy-cert":
            parameters, _ = self.domain_parameters()
            return self.deploy("cf-cert.yml", self.stack + "-cert", parameters, region="us-east-1")
        if action in ("upload-code", "upload-api", "upload-web"):
            targets = ("api", "web") if action == "upload-code" else (action.removeprefix("upload-"),)
            versions = {}
            bucket = self.output(self.stack + "-code", "CodeBucketName")
            for target in targets:
                version = (ROOT / f".code-build/{target}-version").read_text().strip()
                if not re.fullmatch(r"[a-f0-9]{16}", version):
                    raise ValueError("Invalid code build version")
                archive = ROOT / f".code-build/{target}-function-{version}.zip"
                self.run(["s3", "cp", str(archive), f"s3://{bucket}/{archive.name}"])
                versions[f"{target.upper()}_LAMBDA_CODE_TIMESTAMP"] = version
            if not self.dry_run:
                write_bootstrap(self.path, {**read_env(self.path), **versions})
            return
        if action in ("deploy-infra", "deploy-api", "deploy-web"):
            parameters = []
            # Leave the other stack key unchanged even if its last upload never went live.
            targets = ("Api", "Web") if action == "deploy-infra" else (action.removeprefix("deploy-").title(),)
            for target in targets:
                version = settings.get(f"{target.upper()}_LAMBDA_CODE_TIMESTAMP", "")
                if not re.fullmatch(r"[a-f0-9]{16}", version):
                    raise ValueError("Run make deploy-code-files first to upload both Lambda ZIPs")
                parameters.append(f"{target}FuncS3Key={target.lower()}-function-{version}.zip")
            if action != "deploy-infra":
                bucket = self.output(self.stack + "-code", "CodeBucketName")
                return self.deploy("cf.yml", self.stack, parameters, template_bucket=bucket, code_only=True)
            domains, zones = self.domain_parameters()
            parameters.extend(domains)
            parameters.append(f"RuntimeConfigVersion={settings.get('RUNTIME_CONFIG_VERSION', '0-0-0-0')}")
            certificate = self.output(self.stack + "-cert", "CertificateArn", "us-east-1")
            bucket = self.output(self.stack + "-code", "CodeBucketName")
            self.deploy("cf.yml", self.stack, [f"DeploymentName={self.stack}", f"ParameterPrefix={settings.get('PROD_CONFIG_PREFIX', '')}", f"Env={settings.get('APP_ENV') or 'dev'}", f"GoogleCredentialsSecretArn={settings.get('GOOGLE_CREDENTIALS_SECRET_ARN', '')}", f"SESSourceArn={settings.get('SES_SOURCE_ARN', '')}", f"SESFromEmail={settings.get('SES_FROM_EMAIL', '')}", *parameters, f"CertificateArn={certificate}", f"CodeBucketName={bucket}"], template_bucket=bucket)
            if zones:
                deploy_redirects(self, zones)
            return
        if action == "upload-site":
            bucket = self.output(self.stack, "SiteBucketName")
            # Never sync a reused directory. A local preview can contain stale files.
            with tempfile.TemporaryDirectory() as directory:
                output = Path(directory)
                if not self.dry_run:
                    from generate_site_build import build
                    snapshot = fetch_initial_snapshot(self.output(self.stack, "SiteURL"))
                    build(output, snapshot=snapshot, settings={"site": snapshot["config"]})
                self.run(["s3", "sync", str(output), f"s3://{bucket}", "--exclude", "index.html", "--exclude", "*.mjs", "--exclude", "site.webmanifest", "--cache-control", "public,max-age=300"])
                self.run(["s3", "cp", str(output / "site.webmanifest"), f"s3://{bucket}/site.webmanifest", "--content-type", "application/manifest+json", "--cache-control", "public,max-age=300"])
                for module in sorted(output.glob("*.mjs")):
                    self.run(["s3", "cp", str(module), f"s3://{bucket}/{module.name}", "--content-type", "text/javascript", "--cache-control", "public,max-age=300"])
                return self.run(["s3", "cp", str(output / "index.html"), f"s3://{bucket}/index.html", "--content-type", "text/html; charset=utf-8", "--cache-control", "no-cache"])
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
    parser.add_argument("--expected-account")
    parser.add_argument("action", choices=("check-config", "check-aws", "login", "deploy-cert", "get-cert", "deploy-code", "get-code", "upload-code", "upload-api", "upload-web", "deploy-infra", "deploy-api", "deploy-web", "get-infra", "upload-site", "invalidate"))
    args = parser.parse_args()
    try:
        if args.dry_run and args.action in ("check-aws", "login"):
            raise ValueError("This operation requires AWS access")
        if args.action in ("check-config", "check-aws"):
            values = check_settings(args.env_file)
            if args.action == "check-aws":
                check_aws(values, args.expected_account)
                primary, additional = read_domains(ROOT / "shared/data.json", values["DOMAIN_NAME"])
                for domain in [primary, *additional]:
                    if domain:
                        public_zone(values, domain)
                        print("Verified redirect zone", domain)
            elif not values.get("PROD_CONFIG_PREFIX"):
                print("Migration input validated. Apply SSM migration before deployment")
            else:
                print("Production SSM configuration validated")
            return
        # Login must work before cloud-mode configuration can be read.
        if args.action == "login":
            identity = bootstrap_values(args.env_file)
            return subprocess.run(["aws", "login", "--profile", identity.get("AWS_PROFILE") or identity["AWS_PROJECT"], "--region", identity["AWS_REGION"], "--no-cli-pager"], check=True)
        if args.action == "invalidate":
            validate_invalidation_paths(args.paths)
        deployment = Deployment(args.env_file, args.dry_run)
        deployment.invalidation_paths = args.paths
        deployment.execute(args.action)
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        parser.exit(1, f"Production operation failed ({type(error).__name__}). Check configuration, AWS login and permissions\n")


if __name__ == "__main__":
    main()
