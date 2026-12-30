# PromptCatalog ports on December 29, 2026

| PromptCatalog work | Memo adaptation |
| --- | --- |
| `d9d8757`, `7fd1b9e`, `8baa81c`, `0018485`, `4c8effb` | Share the app logger and UTC console formatter. Send severity, stage, readable messages and filtered JSON context to Telegram |
| `e83ec84`, `7344be5`, `c38b0c9`, `3ceb01a`, `83c96a1` | Separate action messages with principle links from final HTTP access logs. Keep 404 and 405 at DEBUG and redact private request fields |
| `2e5fbd5`, `289e424`, `bd37bba`, `5ef329d` | Use the sibling's Lambda entry points, ASGI adapter, invocation workers and separate Starlette applications with named controllers for Memo routes |
| `c38b0c9`, `6d5bf52`, `413f29d` | Load settings at startup and share request middleware and IP checks. Keep private values in Parameter Store and use their versions to update both environments |
| `4c8effb` | Separate per-worker DynamoDB access from Memo's schema, vote transactions and submission receipts |
| `c38b0c9`, `67a9a78` | Separate homepage and API Lambda packages and incremental reviews of PromptCatalog and Examme |
| `48521d2` | Skip message and chat author reads for HTML and closed chat. Poll only while chat is open, visible and online |
| `41c8cb3` | Recover lost proposal and message responses with a per-account receipt written in the same transaction as the post |
| `e20a85a` | Test registration through the proxy using temporary mail shared by the API and test containers |
| `c917994` | Inspect all change set pages before approving a stack update and preserve unrelated settings |

# PromptCatalog review through December 21, 2026

Reviewed 107 commits from `ffb7a71..5baecf8` in the local sibling checkout,
including December 15 for overlap. The deployment and environment comparison
also covered the current Makefiles, templates, configuration readers, examples
and actual key layouts. No sibling settings or runtime data were imported

| PromptCatalog work | Memo adaptation |
| --- | --- |
| `749a313` and production tooling | Verify packaged settings, guard builds with the shared lock, validate template compatibility, check AWS identity and hosted zone, and stage static uploads in a fresh directory |
| `82a78b9`, `46d6be5`, `e208d73` | Serve Bootstrap 5.3.7 locally, subset Bootstrap Icons 1.13.1, preload Latin fonts, defer sharing until requested and restrict resource origins |
| `93ca98c`, `42aa080`, `d0b9a18` | Add the missing proposal section heading, increase secondary text contrast and test modal accessibility and actual visibility |
| `3708767`, `48521d2`, `29c597a`, `b9d0c9d` | Transactional statistics, guarded rebuilds, projected profile and vote reads, search directory filtering and ranked cursors |
| `84f6716`, `5baecf8` | Share conflict retries across DynamoDB transactions and use the production parser directly |
| `7567bdf`, `b32b170` | Preserve existing CloudFront compression and HTTP/2 and HTTP/3 settings with regression coverage |

Bootstrap is from the sibling's 5.3.7 distribution with source map references
removed. Icons come from the npm `bootstrap-icons@1.13.1` font, subset with
fontTools for the static markup and dynamic vote and sharing controls.
The normal variable weights and Unicode ranges come from
`@fontsource-variable/jost@5.3.1` and `@fontsource-variable/source-sans-3@5.3.2`.
Keep license notices and the public asset list in `shared/memo/assets.py`
in sync when replacing files

At this review Memo retained a static frontend, one Lambda, deterministic
package versions and local test overrides. Catalog relations, additional Lambdas, ad tracking,
media pipelines and Starlette-specific changes remain outside Memo's scope.
See [release and recovery](production-configuration.md) and the
[statistics procedure](../README.md#event-logging-and-moderation)

# PromptCatalog ports through December 15, 2026

The October 15–December 15 review extended the earlier work below. Memo now uses
encrypted SSM scalar parameters (`97f6dd0`), a Bootstrap account menu
(`2c5579d`), mobile filter disclosure (`108f740`), request feedback (`028a025`),
live search (`4b05008`), chat replies (`91afb5a`), temporary suspensions
(`b0176fb`), IP blocking (`413f29d`) and indexed proposal pages (`069951f`).
The browser and server emit separate events through one application logger,
with optional Telegram forwarding. See [operations](../README.md#event-logging-and-moderation)
and [configuration](production-configuration.md) for behavior and limitations

# PromptCatalog ports: October 22–November 22, 2026

Reviewed 209 commits in `../promptcatalog-2` for the preceding month,
through `851fc6d` (November 22). The source checkout was read only. Changes were
adapted to Memo's static frontend, shared HTTP/Lambda handler, confirmed accounts,
DynamoDB/SQLite storage, and existing Bootstrap interface. No catalog domain
models or additional third-party integrations were introduced

## Ported

| Source changes | Memo adaptation |
| --- | --- |
| `0ba3022` — explicit delivery and scoped invalidation | Removed wildcard defaults; reject empty paths, wildcards, and directories before AWS calls. `make deploy` no longer invalidates automatically; invalidation is a separate explicit command |
| `107bd6c` — large CloudFormation templates | Application-stack deployment supplies the existing code bucket and a `cloudformation` prefix for template uploads |
| `f3fc812` — maintenance lock lifetime | Resolve maintenance configuration under the shared lock, release before exec, and clear the lock marker. Matching nested deployment commands reuse the inherited lock. Migration/relocation still hold the common lock |
| `acb9a84`, `9591737`, `1f1b1b7` — checkout-local test configuration | Added tracked synthetic `.env.test.example`; existing local `.env.test` files remain untouched and become ignored. Make/worktree tools use local overrides with an example fallback. Test images no longer copy checkout-local test configuration |
| `347c658` — mocked external-service enforcement | Added a test-only DNS/socket guard to native tests and isolated Docker Python services. Only loopback and named test services are allowed. Attempt records are retained even if application code catches the exception; a recorded attempt fails the suite |
| `670320d`, `a90f0d0` — bounded guest-action continuation and draft preservation | Pending actions expire after 15 minutes and validate required field types. Blocked storage falls back to an in-memory draft for same-page sign-in. Votes retain explicit desired states, including withdrawal. No credentials are saved |
| `a4dfb2c` — asynchronous form lifecycle | Await error callbacks before enabling retry; propagate errors when no callback is configured, while always restoring controls and busy state. Existing duplicate-submit/native-validation behavior is preserved |
| `8447ee2`, `4ec2b06` — safe failures and credential-free diagnostics | Validate OAuth token-response shape, fail safely after claiming the one-time handoff, and log internal error types without raw provider exception messages/tracebacks. HTTP and Lambda share this behavior |

The guest-action adaptation uses Memo's existing tab-local continuation rather
than introducing the sibling's server-side continuation/welcome workflow. In-memory
drafts cannot survive a full OAuth navigation if browser storage is unavailable

## Already implemented or covered by Memo's architecture

- `0527f13`: `cf.yml` already enables DynamoDB TTL on `expires_at`, and Memo writes epoch seconds and checks expiry on reads
- `37e4a05`: Memo does not decode or validate ID tokens. Cognito `get_user` verifies the access token and confirmed identity, so the sibling's JWT `at_hash` patch does not apply
- `851fc6d`: authentication returns only to a fixed ASCII URL plus a validated hexadecimal item fragment. Arbitrary Unicode return URLs are not accepted
- `8447ee2`, `3b8c71d`: malformed JSON/object types, bounded bodies, generic errors, common HTTP/Lambda endpoint contracts, provider mocks, and an isolated `app_test` table already exist
- `064e123`, `2ef6f5d`, `c4ee659`: individual production-only configuration records, memory-only credential handling, shared production bootstrap, and explicit resource ownership already exist
- `f833105`, `72fd554`: CloudFront already redirects HTTP to HTTPS; asset/ZIP builders already use explicit allowlists and exclude secrets and runtime files
- `9df4561`, `7f36d48`, `9438237`, `772ce9d`: large-breakpoint navigation, compact responsive layouts, accessible controls, and Bootstrap-first styling were already applied. The user's Jost/Source Sans 3 typography and compact expandable items are retained
- `0018485`: storage timestamps and counters already use UTC. No local-time import/report subsystem exists
- `ebed94d`: Memo has no SES-sending maintenance job; production identity emails are owned by Cognito. Local development emails remain synthetic files

## Excluded from this port

Prompt/category/tag enrichment and SEO backfills, source importers, media grids and
viewers, creator profiles, bookmarks, affiliate wallets, connected publishers,
private messaging, notification inboxes, engagement telemetry, promotional footer
badges, extra social identity providers, and account-erasure/provider callbacks
would add product flows, external dependencies, or data models Memo does not
currently have. They were not treated as generic fixes. No speculative replacement
of voting, chat, or authentication was attempted

## Review and validation

The source tree already contained extensive uncommitted/untracked implementation.
`docs/promptcatalog-port.patch` compares this port against a source snapshot taken
immediately before porting, so it separates these changes from the earlier UI and
application work. Nothing is staged or committed. No production deployment,
configuration migration, cache invalidation, email delivery, or source-repository
mutation was performed

- `make check`: 148 native Python tests ran (15 dependency/service skips); JavaScript tests and syntax checks passed
- `make tests`: 148 Python tests, 113 subtests, and 21 JavaScript tests passed in the isolated Docker stack. No external-call attempts were recorded; test containers were removed afterward
- Browser smoke suite: desktop/mobile layout, proposals, confirmation/sign-in, pending-action continuation, voting/withdrawal, sharing, profile, and chat passed
- `make validate-infra`: all three CloudFormation templates parsed; local DynamoDB schema matched. This is offline validation, not an AWS provisioning check
- `git diff --check`, Python compilation, and reverse-application checks of the review patch passed

The source acquired uncommitted topic-prefix search changes during review. Those
were inspected, remained untouched, and are catalog-specific; they are not part
of the Memo port. Production services and migrations were not exercised
