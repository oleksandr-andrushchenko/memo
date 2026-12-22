# AWS implementation and next steps

## Implemented structure

The project follows `promptcatalog`, `examme`, and `sysdespro`: local `.env`,
an ignored `.env.prod` bootstrap for AWS Parameter Store, isolated `.env.test`/Compose tests, scripts tools,
CloudFormation templates, and `make up`, `make tests`, `make deploy-*` commands.
No neighboring repository is modified. Existing AGENTS.md is preserved

The frontend is static, so `web-lambda` is a local Nginx service rather than a
production Lambda. CloudFront serves private S3 files through Origin Access
Control and forwards `/api/*` to an HTTP API invoking Python Lambda. API requests
are never cached. Both origins use one public domain and same-origin browser
requests. Lambda sessions use HttpOnly, Secure, SameSite cookies

`shared/memo/dynamo_store.py` is used by Compose and Lambda. Conditional
transactions update each vote, item counters, participant vote count and sorted
ranking entries together. New tables initialize the index and aggregate statistics
on first use. Existing tables retain a counting fallback until a guarded rebuild.
Ranked pages support cursor continuation. Profile and proposal directories support consistent
enumeration without scanning token/rate-limit records. Only token hashes are
stored. `cf.yml` is the source for the local table schema

`cf-code.yml` retains a private versioned code bucket. Packages use an explicit
allowlist and a content-derived version; `cf-cert.yml` creates a DNS-validated
certificate in us-east-1. Main infrastructure retains DynamoDB and the site
bucket, enables database point-in-time recovery and TTL, and scopes the Lambda
role to its table, log group and four named runtime parameters. CloudFront sets
the viewer address on API requests for the IP block list. See
[production configuration](production-configuration.md) for bootstrap setup

## Verification boundaries

Offline tests exercise the request adapters, configuration selection, and package
contents. Moto covers the DynamoDB storage contract. The isolated Compose stack
exercises actual HTTP services, Nginx, DynamoDB Local, and independent identities.
The native Chrome test covers browser interaction using SQLite

Compose config parsing and YAML/schema checks do not validate AWS IAM, DNS,
certificates, API Gateway forwarding, quotas, or scaling. Those require an
isolated AWS development deployment. In the agent workspace, Docker daemon access
and listening sockets are restricted; unrun integration checks must remain
explicit in the handoff

## Before a large public launch

- Confirmed account authentication is implemented with local test email and
  production Cognito/Google. Validate real provider configuration, session policies,
  account abuse controls, and operational revocation in an AWS development stack
- Review temporary bans, IP blocking, retention/privacy settings, budget alerts, application
  metrics, and recovery drills. Configure real support-provider links
- Measure directory search costs and aggregate write contention as the catalog grows. Keep personal
  vote state out of shared caches
- Shard counters for highly popular proposals. Make projection consumers
  retry-safe, version snapshots, and reconcile against canonical vote records
- Introduce DynamoDB Streams and AppSync Events for managed WebSocket chat and
  batched leaderboard updates. Fetch snapshots/history on reconnect and deduplicate
  messages. Coalesce updates rather than broadcasting every vote
- Load-test measured traffic goals and review service quotas/warm capacity.
  Current polling, single-item counters, and default API throttles are MVP choices
- Add crawler-visible proposal pages if per-proposal social cards are required;
  URL fragments alone do not provide separate crawler pages
- Keep signatures/final acceptance by A and B separate from popularity

## References

- [CloudFront private S3 origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html)
- [HTTP API Lambda payload v2](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html)
- [DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)
- [AppSync Events](https://docs.aws.amazon.com/appsync/latest/eventapi/)
- [DynamoDB on-demand capacity](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/on-demand-capacity-mode.html)

## Confirmed-account authentication

Public reads stay open. Mutations require a confirmed email/password account or
Google-federated Cognito account. Browser cookies and opaque API bearer tokens
resolve to the same actor ID and voting invariant. Registration requires a
self-declared Human/Agent label, displayed beside contributions and in vote
breakdowns. Both types have identical permissions. Existing anonymous/agent
tokens cannot authenticate. Public statistics include totals and these declared
groups without deleting historical data

`cf.yml` now owns the retained Cognito pool, public app client, hosted domain,
optional Google provider, and optional SES delivery configuration. Google secrets
are resolved into Cognito from Secrets Manager, never copied to Lambda or browser
configuration. Real Google/Cognito integration remains an AWS development check.
Local-only authentication uses scrypt password hashes, single-use confirmation
codes delivered to `.emails`, hashed opaque session tokens with expiry, and server
rate limits. The local provider cannot run with a production stage
