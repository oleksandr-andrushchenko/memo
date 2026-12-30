"""Connect a dedicated administrator bot without putting its token in shell history."""

import argparse
import getpass
import re
import secrets
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))

from notifications import LEVELS, send_message, telegram_api
from production_config import aws_json, bootstrap_values, ensure_record, parameter_type
from production_lock import production_lock

TOKEN = "TELEGRAM_BOT_TOKEN"
CHAT = "TELEGRAM_CHAT_ID"
LEVEL = "TELEGRAM_LOG_LEVEL"


class SetupError(Exception):
    """Only fixed, safe instructions may be shown to the operator."""


def read_settings(bootstrap):
    names = {bootstrap["PROD_CONFIG_PREFIX"] + key: key for key in (TOKEN, CHAT, LEVEL)}
    response = aws_json(bootstrap, "ssm", "get-parameters",
                        payload={"Names": sorted(names), "WithDecryption": True})
    values = {}
    for row in response["Parameters"]:
        key = names[row["Name"]]
        if row["Type"] != parameter_type(row["Name"]) or key in values:
            raise SetupError("Check the Telegram parameter names and types")
        values[key] = row["Value"]
    if set(response["InvalidParameters"]) != {name for name, key in names.items() if key not in values}:
        raise SetupError("Incomplete Telegram settings, retry the operation")
    return values


def discover_chat(token):
    bot = telegram_api(token, "getMe", {})
    if telegram_api(token, "getWebhookInfo", {}).get("url"):
        raise SetupError("This bot has a webhook. Create a dedicated notification bot instead")
    username = bot["username"]
    if not re.fullmatch("[A-Za-z0-9_]+", username):
        raise SetupError("Invalid bot username")
    challenge = "/start " + secrets.token_hex(12)
    print(f"Send this exact message in a private chat with @{username}\n{challenge}")
    input("Press Enter after sending it ")
    updates = telegram_api(token, "getUpdates", {"timeout": 0, "limit": 100}, timeout=10)
    chats = set()
    for update in updates:
        message = update.get("message", {})
        chat = message.get("chat", {})
        if (message.get("text") == challenge and chat.get("type") == "private"
                and chat.get("id") == message.get("from", {}).get("id") and type(chat.get("id")) is int):
            chats.add(str(chat["id"]))
    if len(chats) != 1:
        raise SetupError("Could not identify a unique private chat. Retry with a dedicated bot and the new message")
    return chats.pop()


def set_level(bootstrap, level):
    if level not in LEVELS:
        raise SetupError("Invalid Telegram level")
    aws_json(bootstrap, "ssm", "put-parameter", payload={
        "Name": bootstrap["PROD_CONFIG_PREFIX"] + LEVEL, "Value": level, "Type": "String", "Overwrite": True,
    })


def connect(bootstrap, existing):
    if not sys.stdin.isatty():
        raise SetupError("Use an interactive terminal to protect the bot token")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass("BotFather token (hidden) ").strip()
    if not re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]+", token):
        raise SetupError("Enter the token issued by BotFather")
    chat = discover_chat(token)
    desired = {TOKEN: token, CHAT: chat}
    if any(existing.get(key) not in (None, "REPLACE_ME", value) for key, value in desired.items()):
        raise SetupError("A different bot or chat is already configured. Review the destination in Parameter Store")
    if input("Send one test to this chat and enable INFO alerts in AWS? Type yes ").strip() != "yes":
        raise SetupError("Cancelled before sending or writing settings")
    send_message(token, chat, f"🔵 {bootstrap['AWS_STACK']} · Telegram connection test")
    prefix = bootstrap["PROD_CONFIG_PREFIX"]
    for key, value in desired.items():
        if existing.get(key) == "REPLACE_ME":
            aws_json(bootstrap, "ssm", "put-parameter", payload={
                "Name": prefix + key, "Value": value, "Type": "SecureString", "Overwrite": True,
            })
        elif key not in existing:
            ensure_record(bootstrap, "ssm", prefix + key, value, aws_json)
    set_level(bootstrap, "INFO")
    if read_settings(bootstrap) != {**desired, LEVEL: "INFO"}:
        raise SetupError("Readback failed. Check the three Telegram parameters before retrying")
    print("Private chat verified and INFO settings saved")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env.prod")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup", help="Connect a dedicated bot and enable INFO")
    commands.add_parser("status", help="Check configuration without sending a message")
    commands.add_parser("level", help="Change the alert threshold").add_argument("level", choices=LEVELS)
    args = parser.parse_args()
    try:
        with production_lock(args.env_file):
            bootstrap = bootstrap_values(args.env_file)
            if not bootstrap.get("PROD_CONFIG_PREFIX"):
                raise SetupError("Migrate the production configuration to Parameter Store first")
            print(f"Stack {bootstrap['AWS_STACK']} in {bootstrap['AWS_REGION']}")
            settings = read_settings(bootstrap)
            configured = all(settings.get(key) not in (None, "", "REPLACE_ME") for key in (TOKEN, CHAT))
            if args.command == "setup":
                connect(bootstrap, settings)
            elif args.command == "level":
                if not configured and args.level != "OFF":
                    raise SetupError("Run setup before enabling alerts")
                set_level(bootstrap, args.level)
                if read_settings(bootstrap).get(LEVEL) != args.level:
                    raise SetupError("Level readback failed")
                print(f"Saved Telegram level {args.level}")
            else:
                level = settings.get(LEVEL, "INFO")
                print("Credentials configured" if configured else "Missing bot token or chat ID")
                print("Telegram level", level if level in LEVELS else "unset or invalid")
            if args.command != "status":
                print("Run make deploy-infra to apply these settings to both Lambdas")
    except SetupError as error:
        parser.exit(1, str(error) + "\n")
    except (EOFError, KeyboardInterrupt):
        parser.exit(1, "Setup interrupted. Use status to check the saved configuration\n")
    except Exception as error:
        parser.exit(1, f"Telegram configuration failed ({type(error).__name__}). Check bot access and AWS permissions\n")


if __name__ == "__main__":
    main()
