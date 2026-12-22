# Telegram administrator alerts

The API forwards selected application events directly to a private Telegram chat through a dedicated bot. There is no incoming webhook, public bot command endpoint or web admin role. The setup utility runs on the operator's computer. The Lambda reads its settings from AWS Systems Manager Parameter Store in the deployment region

## Account names

Use `HumanAIMemo` for the project’s provider accounts. This matches the existing Google Analytics property and web stream for `https://humanaimemo.org`

| Purpose | PromptCatalog convention | HumanAIMemo name |
| --- | --- | --- |
| Alert bot display name | PromptCatalog Alerts | HumanAIMemo Alerts |
| Bot username | `@promptcatalog_alerts_bot` | `@humanaimemo_alerts_bot` |

Use the dedicated alert bot for the private connection. The public website keeps the display name Human–AI Memorandum

The [public Telegram channel](https://t.me/HumanAIMemoOrg) follows the `@PromptCatalogIo` naming convention. Keep verified public links in `contact_socials` in the ignored `shared/data.json`. The private alerts bot stays separate and needs no channel permissions

## First connection

1. Deploy the updated API once using the normal [production release process](production-configuration.md). The updated API refreshes settings on warm requests. An older deployment can keep old settings until the next cold start
2. Open [@BotFather](https://t.me/BotFather) in Telegram. Send `/newbot`, choose a name and choose an available username ending in `bot`. Keep the token private. Use a dedicated bot with no webhook or competing polling process
3. From this repository, check your AWS profile and the project selected by the ignored `.env.prod` bootstrap. Run `make aws-login` first if your session expired. For this site expect the stack `humanaimemo` in `us-west-2`

```sh
python3 scripts/telegram_alerts.py status
python3 scripts/telegram_alerts.py setup
```

4. Paste the token only at the hidden terminal prompt. The utility checks the bot with `getMe` and checks for a webhook. It prints the bot username and a new `/start` message. Open that bot privately, press Start, send the exact message from the terminal and press Enter in the terminal. Do not send the token to the bot
5. The utility reads [getUpdates](https://core.telegram.org/bots/api#getupdates) and accepts only a private message with that exact challenge from the matching sender. It refuses ambiguous matches and different existing destinations. Type `yes` to send one connection test to the verified chat and save the settings at INFO. A failed test stops before any write
6. Check for the connection test in Telegram, then rerun `status`. A setup test checks the bot connection. To check Lambda delivery, wait a minute and sign in on the site. Look for a blue sign-in alert with the project name, production stage, participant type and UTC time

Use an operator identity with `ssm:GetParameters`, `ssm:GetParameter`, `ssm:PutParameter` and appropriate key access for the following parameters. The existing shared production lock covers setup and changes. Exit the setup command if you need to release the lock while waiting for a chat message

| Parameter under `/humanaimemo/prod/` | AWS type | Purpose |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | SecureString | BotFather credential |
| `TELEGRAM_CHAT_ID` | SecureString | Private destination obtained during setup |
| `TELEGRAM_LOG_LEVEL` | String | Minimum severity or OFF |

Never put these credentials in `shared/data.json`, source control, chat, browser URLs, command arguments or an issue. The production script passes SSM writes through the project's in-memory AWS input helper. Settings are read back after writes. If interrupted, rerun setup with the same bot and destination to complete any missing parameter

## Adjust alerts

```sh
python3 scripts/telegram_alerts.py level INFO
python3 scripts/telegram_alerts.py level WARNING
python3 scripts/telegram_alerts.py level OFF
```

Choose one command. Changes reach each running Lambda on its first request after the 60-second refresh interval. A refresh failure disables forwarding and retains the last valid IP block list until a successful refresh. This does not change the CloudWatch logging threshold

| Level | What reaches Telegram |
| --- | --- |
| DEBUG | INFO plus successful request diagnostics including polling. Use briefly |
| INFO | All recorded actions, including new browser visitors, registration, confirmation, sign-in, sign-out, password and confirmation requests, profile changes, proposals, changed votes, chat posts, opted-in browser interactions, 404s, warnings and errors |
| WARNING | Rejected requests other than 404s, including authentication failures, access denials and rate limits, plus errors |
| ERROR | Application exceptions, server errors and critical failures |
| CRITICAL | Critical log records only |
| OFF | No Telegram forwarding |

The handler sends one notification per eligible log record. A repeated vote without a change produces no new vote alert. Browser interaction events depend on the visitor's analytics choice and are self-reported. A new visitor indicates a new browser cookie, not a verified person. At INFO, routine API polls, health checks and static file requests stay quiet. Infrastructure failures outside the application logger require separate AWS monitoring

Alerts contain stage, project, severity, UTC time, and a short summary. They can include a participant type, public principle ID, sign-in method, HTTP status, safe operation name or exception class. They exclude account IDs, email, IP, device details, request bodies, raw URLs, callback codes, cookies, access tokens, chat and proposal text, and provider responses. Telegram chat history is separate from AWS retention settings. Keep the chat private and set its auto-delete period as appropriate

Delivery uses [sendMessage](https://core.telegram.org/bots/api#sendmessage) synchronously with a two-second network timeout per part and no automatic retries. [Telegram rate limits](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this) and network failures can drop messages. Check CloudWatch for `Telegram delivery failed`. The permanent voting audit remains independent of Telegram. Use WARNING or OFF if traffic becomes noisy

## Troubleshooting and local development

- If no message matches, check the bot username, use a private chat, send the entire new command, and stop any competing polling client. The utility reads the first 100 pending updates and never clears a webhook or discards old messages. Use a fresh bot if the backlog is full
- For rotation or a different chat, turn forwarding OFF and let active instances refresh. Revoke a compromised token with BotFather. An authorized AWS operator can update both SecureString values in Parameter Store, then rerun setup to check the matching bot and destination. The helper refuses to redirect an existing configuration to a different chat
- For local Compose, set the three matching variables in the ignored `.env` using a separate test bot and chat, then recreate the API container. Leave credentials blank to disable it. Native processes read exported variables at startup. Never use production credentials in tests
