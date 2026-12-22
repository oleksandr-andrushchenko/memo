"""Central configuration; site copy stays in data.default.json/data.json."""

import json
import os
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from memo.presentation import normalize_site

ROOT = Path(__file__).resolve().parent.parent


def load_config(environ=None, site_file=None):
    env = os.environ if environ is None else environ
    site = json.loads((ROOT / "shared/data.default.json").read_text())
    # Deployment-only domain settings are never part of public API configuration.
    for key in ("domain_name", "redirect_domains", "migration_domain"):
        site.pop(key, None)
    local = Path(site_file) if site_file else ROOT / "shared/data.json"
    if local.is_file():
        overrides = json.loads(local.read_text())
        if isinstance(overrides, dict):
            site.update({key: value for key, value in overrides.items() if key in site})
    for key, variable in (("question", "MEMO_QUESTION"), ("party_a", "PARTY_A"), ("party_b", "PARTY_B"), ("title", "MEMO_TITLE"), ("purpose", "MEMO_PURPOSE"), ("support_url", "SUPPORT_URL")):
        site[key] = (env.get(variable) or site[key]) if key in ("question", "support_url") else env.get(variable, site[key])
    if not isinstance(site["question"], str):
        raise ValueError("question must be text")
    site["question"] = site["question"].strip()
    for key in ("title", "purpose", "party_a", "party_b"):
        if not isinstance(site[key], str) or not site[key].strip():
            raise ValueError(f"{key} must be nonempty text")
    for key in ("project_name", "short_name", "social_image_alt", "tagline", "seo_title", "seo_description", "voting_instructions", "proposal_button_label", "about_intro"):
        if not isinstance(site[key], str):
            raise ValueError(f"{key} must be text")
        site[key] = site[key].strip()
    if site["brand_icon"] not in ("document", "human-ai"):
        raise ValueError("Unknown brand_icon")
    due_date = site["due_date"]
    if due_date is not None:
        try:
            if not isinstance(due_date, str) or date.fromisoformat(due_date).isoformat() != due_date:
                raise ValueError
        except ValueError:
            raise ValueError("due_date must be a date in YYYY-MM-DD format or null") from None
    positions = site["considered_positions"]
    if positions is not None and (type(positions) is not int or positions < 1):
        raise ValueError("considered_positions must be a positive integer or null")
    if type(site["allow_multiple_votes"]) is not bool:
        raise ValueError("allow_multiple_votes must be true or false")
    site["public_url"] = env.get("PUBLIC_URL", "")
    for key in ("support_url", "github_url", "author_url", "public_url"):
        url = site[key]
        if not isinstance(url, str) or (url and (urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc)):
            raise ValueError(f"{key} must be an absolute HTTP(S) URL")
    return {
        "site": normalize_site(site), "app_stage": env.get("APP_STAGE", "local"),
        "app_env": env.get("APP_ENV", "dev"),
        "storage_backend": env.get("STORAGE_BACKEND", "sqlite"),
        "memo_db": env.get("MEMO_DB", ".local/memo.sqlite3"),
        "host": env.get("APP_HOST", "127.0.0.1"),
        "port": int(env.get("PORT", "8000")),
        "allowed_hosts": env.get("ALLOWED_HOSTS", ""),
        "allowed_origin": env.get("ALLOWED_ORIGIN", ""),
        "aws_region": env.get("AWS_REGION", "us-west-2"),
        "dynamodb_endpoint": env.get("DYNAMODB_ENDPOINT", ""),
        "audit_table": env.get("AUDIT_TABLE", ""),
        "security_table": env.get("SECURITY_TABLE", ""),
        "edge_secret": env.get("EDGE_SECRET", ""),
        "dynamodb_table": env.get("DYNAMODB_TABLE", "app"),
        "auth_provider": env.get("AUTH_PROVIDER", "local" if env.get("APP_STAGE", "local") == "local" else "cognito"),
        "email_files_dir": env.get("EMAIL_FILES_DIR", ".emails"),
        "cognito_user_pool_id": env.get("COGNITO_USER_POOL_ID", ""),
        "cognito_client_id": env.get("COGNITO_CLIENT_ID", ""),
        "cognito_domain": env.get("COGNITO_DOMAIN", ""),
        "auth_callback_url": env.get("AUTH_CALLBACK_URL", ""),
        "google_enabled": env.get("GOOGLE_SIGN_IN_ENABLED", "false").lower() == "true",
    }


def create_store(settings=None):
    settings = settings or load_config()
    if settings["storage_backend"] == "sqlite":
        from memo.store import Store
        return Store(settings["memo_db"])
    if settings["storage_backend"] == "dynamodb":
        if settings.get("app_stage") == "prod" and (not settings.get("security_table") or not settings.get("audit_table")
                                                     or len({settings["security_table"], settings["audit_table"], settings["dynamodb_table"]}) != 3):
            raise ValueError("Production requires separate application, audit and security tables")
        from memo.dynamo_store import DynamoStore
        return DynamoStore(settings["dynamodb_table"], settings["dynamodb_endpoint"], settings["aws_region"],
                           audit_table=settings.get("audit_table"), security_table=settings.get("security_table"))
    raise ValueError("STORAGE_BACKEND must be sqlite or dynamodb")


config = load_config()
