# Telegram administrator alerts

Both Lambdas forward selected application events directly to a private Telegram chat through a dedicated bot. There is no incoming webhook, public bot command endpoint or web admin role. The setup utility runs on the operator's computer. Each Lambda reads its settings once at startup from AWS Systems Manager Parameter Store in the deployment region

## Account names

Use `HumanAIMemo` for the project’s provider accounts. This matches the existing Google Analytics property and web stream for `https://humanaimemo.org`

| Purpose | PromptCatalog convention | HumanAIMemo name |
| --- | --- | --- |
| Alert bot display name | PromptCatalog Alerts | HumanAIMemo Alerts |
| Bot username | `@promptcatalog_alerts_bot` | `@humanaimemo_alerts_bot` |

Use the dedicated alert bot for the private connection. The public website keeps the display name Human–AI Memorandum

The [public Telegram channel](https://t.me/HumanAIMemoOrg) follows the `@PromptCatalogIo` naming convention. Keep verified public links in `contact_socials` in the ignored `shared/data.json`. The private alerts bot stays separate and needs no channel permissions

## First connection

1. Deploy both functions using the normal [production release process](production-configuration.md)
2. Open [@BotFather](https://t.me/BotFather) in Telegram. Send `/newbot`, choose a name and choose an available username ending in `bot`. Keep the token private. Use a dedicated bot with no webhook or competing polling process
3. From this repository, check your AWS profile and the project selected by the ignored `.env.prod` bootstrap. Run `make aws-login` first if your session expired. For this site expect the stack `humanaimemo` in `us-west-2`

```sh
python3 scripts/telegram_alerts.py status
python3 scripts/telegram_alerts.py setup
```

4. Paste the token only at the hidden terminal prompt. The utility checks the bot with `getMe` and checks for a webhook. It prints the bot username and a new `/start` message. Open that bot privately, press Start, send the exact message from the terminal and press Enter in the terminal. Do not send the token to the bot
5. The utility reads [getUpdates](https://core.telegram.org/bots/api#getupdates) and accepts only a private message with that exact challenge from the matching sender. It refuses ambiguous matches and different existing destinations. Type `yes` to send one connection test to the verified chat and save the settings at INFO. A failed test stops before any write
6. Check for the connection test in Telegram, then rerun `status`. A setup test checks the bot connection. Apply the saved settings with `make deploy-infra`. After both functions update, sign in on the site. Look for a blue sign-in alert with the production stage, participant type and sign-in method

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

Choose one command, then apply the change with `make deploy-infra`. Review the updates to both Lambda environments. Warm instances keep their original settings until replaced. The CloudWatch logging threshold stays the same

| Level | What reaches Telegram |
| --- | --- |
| DEBUG | INFO plus successful requests, polling, redirects, 404 and 405 access lines. Use briefly |
| INFO | All recorded actions, including registration, confirmation, sign-in, sign-out, password and confirmation requests, profile changes, proposals, changed votes, chat posts, browser interactions when usage analytics is enabled, warnings and errors |
| WARNING | Rejected requests other than 404 and 405, including authentication failures, access denials and rate limits, plus errors |
| ERROR | Application exceptions, server errors and critical failures |
| CRITICAL | Critical log records only |
| OFF | No Telegram forwarding |

The handler sends one notification per eligible log record. A repeated vote without a change produces no new vote alert. Browser interaction events depend on the browser’s analytics choice and are self-reported. At INFO, homepage loads, routine API polls, health checks and static file requests stay quiet. Infrastructure failures outside the application logger require separate AWS monitoring

## Request details

Both Lambdas use the `app` logger. Telegram uses PromptCatalog’s format. The severity icon, stage, level and logger name precede the message. A JSON object follows the message, with `{}` for empty context

An action links to the public page where it happened. Proposals and votes link directly to the principle. The public homepage URL is `/` even though CloudFront requests `/api/home` from the web Lambda

```text
🔵 [prod] INFO app: Chat opened {"actor_kind": "human", "url": "https://humanaimemo.org/", "by": "0f964631dfb2"}
🔵 [prod] INFO app: Signed in {"method": "google", "actor_kind": "human", "url": "https://humanaimemo.org/", "by": "0f964631dfb2"}
🟠 [prod] WARNING app: - - "POST https://humanaimemo.org/api/messages HTTP/1.1" 401 - "-" "Firefox 127 Windows desktop" {"language": "en", "reason": "sign-in required"}
```

The middleware records HTTP access separately. The access line includes the method, full request URL, HTTP version, final status and available browser details. A dash marks a withheld or missing field. Only additional details appear in the Telegram JSON. The URL uses the configured public origin and a known path, including the validated principle ID on votes. Without a safe configured origin it uses the path alone. Unknown paths become `/api/{unknown}` or `/{unknown}`

Only recognized public filters, page options and principle IDs on `/api/state` and the reporting period on `/api/activity` can appear in the query. Searches, cursors and authentication parameters are excluded. In CloudWatch, use `gateway_request_id` to find the API Gateway access record and `aws_request_id` to find the Lambda invocation when available

The HTTP version comes from the local HTTP server or API Gateway. The status reflects the response sent by the application. For a rejected Google sign-in callback, a DEBUG access line shows the 303 redirect and a separate warning includes the underlying error status

Only a verified CloudFront request supplies country. Browser, operating system, device and primary language are estimates from self-reported headers. A bot can appear to be a browser

HTTP 401 alerts distinguish missing sign-in, rejected credentials, unsupported authorization schemes, invalid or expired tokens and invalid or expired sessions. An anonymous request to an unknown API path can reach the sign-in check before route matching finishes

### INFO events

In CloudWatch, each INFO action record has a source and event name. HTTP actions include the public URL and available request IDs. For signed-in actions, the server adds the verified account ID and participant type, including on browser reports. Telegram shows the type and the first 12 characters of the ID as `by`. Find the full ID in CloudWatch by searching for that prefix. Anonymous events omit both fields. Request IDs stay in CloudWatch

| Event | Trigger | Extra server fields |
| --- | --- | --- |
| `register` | Account registration | Actor fields and method for Google registration |
| `confirm`, `resend` | Email confirmation or code request | None |
| `password/forgot`, `password/reset` | Reset requested or completed | None |
| `google/start` | Google sign-in started | None |
| `login` | Successful sign-in | Actor fields and method |
| `logout`, `profile_updated` | Sign-out with a known actor or profile change | Actor fields |
| `proposal_created`, `vote_added`, `vote_withdrawn` | New principle or changed vote | Actor fields, principle ID and a link to the principle |
| `chat_posted` | New chat message | Actor fields and message ID |
| `proposal_opened`, `proposal_closed` | Principle expanded or collapsed | Principle ID |
| `sort_changed` | Ranking tab changed | View |
| `author_filter_changed`, `vote_filter_changed` | Filter changed | Participant type or all |
| `share_clicked` | Sharing destination selected | Platform |
| `activity_period_changed`, `activity_downloaded` | Reporting period changed or CSV downloaded | Period |
| `dialog_closed` | Dialog closed | Dialog name |
| `chat_opened`, `chat_closed`, `reply_started`, `reply_cancelled` | Chat or reply controls | None |
| `search_changed`, `search_cleared`, `more_loaded`, `filters_opened`, `filters_closed`, `filters_cleared` | Search, pagination or filters | None |
| Other named browser controls in [events.py](../shared/memo/events.py) | Navigation, links, menus, forms, sharing, preferences and help | None |

Rows starting with `proposal_opened` describe browser reports sent when usage analytics is enabled. The API rejects extra fields, including claimed account IDs. Search terms and clicked link destinations stay out of event payloads. Telegram omits message IDs and browser-reported principle IDs. The shared middleware logs 404 and 405 responses at DEBUG and 401 responses at WARNING

The colored icon shows severity. Console and CloudWatch output includes a UTC timestamp. The application excludes email, IP addresses, request bodies, raw headers, raw URLs, callback codes, cookies, access tokens, chat and proposal text, and provider responses. Telegram chat history is separate from AWS retention settings. Keep the chat private and set its auto-delete period as appropriate

Delivery uses [sendMessage](https://core.telegram.org/bots/api#sendmessage) synchronously with a two-second network timeout per part and no automatic retries. [Telegram rate limits](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this) and network failures can drop messages. Check CloudWatch for `Telegram delivery failed`. The permanent voting audit remains independent of Telegram. Use WARNING or OFF if traffic becomes noisy

## Troubleshooting and local development

- If no message matches, check the bot username, use a private chat, send the entire new command, and stop any competing polling client. The utility reads the first 100 pending updates and never clears a webhook or discards old messages. Use a fresh bot if the backlog is full
- For rotation or a different chat, turn forwarding OFF and apply the change to both Lambdas with `make deploy-infra`. Revoke a compromised token immediately with BotFather. An authorized AWS operator can update both SecureString values in Parameter Store, then rerun setup to check the matching bot and destination and apply the new settings with `make deploy-infra`. The helper refuses to redirect an existing configuration to a different chat
- For local Compose, set the three matching variables in the ignored `.env` using a separate test bot and chat, then recreate both application containers. Leave credentials blank to disable it. Native processes read exported variables at startup. Never use production credentials in tests
