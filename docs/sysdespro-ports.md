# SysDesPro ports: October 18–November 8, 2026

Reviewed committed changes in `../sysdespro` through `c423ad1` (November 8).
Memo retains its static S3 frontend, shared HTTP/Lambda handler, Bootstrap styling,
confirmed accounts, public browsing, and simple voting/chat interface.

## Adopted

| Source commits | Memo adaptation |
| --- | --- |
| `93f2274`, `d8cbedb`, `c423ad1` | Shared production lock, isolated worktree setup, optional individual AWS configuration records, redacted review/migration, atomic bootstrap replacement, and explicit production scripts container. |
| `1376d85`, `f0274af`, `1037a0a`, `abab806` | `make deployment` alias, compact stack-event output, worktree test settings, generated-artifact-only cleanup, and scoped `CDN_PATHS` invalidations. |
| `0b5f5e1` | API Gateway access logs with 14-day retention. Memo logs route identifiers and timings rather than credential-bearing queries or bodies. |
| `9d84fc2`, `c8bed84` | Dependency-free shared form handler: native validation, Bootstrap feedback, duplicate-submit guard, busy state, and retry after failure. |
| `8412c38` | Reject replacement characters, lone Unicode surrogates, and control characters before persistence. Valid Unicode remains supported. |
| `5d126d1` | Apple web-app title rendered from the configured discussion title, escaped before first paint. |

Memo uses existing Cognito/provider-secret references rather than SysDesPro's
JWT secrets or social-publishing credentials. The new production configuration
classification reflects that difference. Production configuration is loaded by
tooling, with no added AWS reads during application requests. Existing local
`.env.prod` files continue to work; migration is explicit and opt-in.

## Already present

HTTPS redirects, private S3 access, disabled API caching, isolated test settings,
DynamoDB Local, mocked identity providers, account verification, bounded JSON
bodies, incremental loading, responsive chat, accessible sharing, public identity
labels, and creator support links already implement the applicable practices.

## Not applicable to this MVP

Article/category/tag indexing, editorial provenance and generation, image uploads
and watermarks, sitemap workers, rich-text editing, public profile directories,
private messaging, notification inboxes, connected social publishing, and creator
wallet administration require domain models and product flows Memo does not have.
Optional custom fonts and the sibling's UI redesign were not copied: Memo uses
standard Bootstrap styling and the user's existing layout. Importer checkpoints
need no migration; `make clean` already preserves all runtime data and configuration.

## Validation and limitations

Regression tests cover AWS record review/readback/conflicts, atomic symlink-safe
updates, independent local/test configuration, production resource resolution,
locking/failure propagation, form retries/duplicates, malformed API text, and
infrastructure HTTPS/logging settings. External AWS and OAuth services are mocked.
No deployment, record migration, worktree creation, or Git commit is performed by
this port. Worktree setup requires application code in committed HEAD; it never
copies uncommitted source changes or commits them automatically.
