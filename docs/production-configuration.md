# Production configuration and worktrees

Memo follows the deployment practices ported from SysDesPro. Production jobs and deployments
require a bootstrap pointing to AWS Systems Manager Parameter Store. Start from `.env.prod.example`, keep real
configuration untracked, and use `make deployment` (alias of `make deploy`)

## Deployment names

For HumanAIMemo, use `humanaimemo` as the AWS profile, project and stack name. The production parameter path is `/humanaimemo/prod/`. The application and code stacks are in `us-west-2`, and the certificate stack is in `us-east-1`

CloudFormation aliases `humanaimemo`, `humanaimemo-code` and `humanaimemo-cert` point to the existing stacks. The AWS console and stack ARNs still show their original names. Keep these aliases in place. Before deploying, confirm that each alias resolves to the expected stack with `aws cloudformation describe-stacks` in its region

The deployment passes the alias as `DeploymentName` for resources that support changes to their display names. The template keeps `AWS::StackName` for stable identifiers such as table names, the Cognito domain and Lambda function name. The original parameter path is retained for recovery. Update only the active path

## Shared deployment lock

Deployment, standalone build, preflight and stack-inspection Make targets acquire `.production-deploy.lock`
beside the resolved `.env.prod`. Worktrees link to the main file, so one lock
covers a complete recursive deployment. The upload records web and API ZIP versions
atomically to the resolved file without replacing worktree symlinks. Cleanup
removes build artifacts only; it preserves configuration, locks, emails and data

Targeted cache invalidation uses familiar commands:

```sh
make drop-cdn-cache CDN_PATHS='/ /index.html /scripts.js /forms.mjs'
```

No paths are assumed: empty lists, wildcards, and directory paths are rejected.
List each changed asset explicitly. Deployment and upload commands do not
automatically invalidate caches. HTTP API
access logs have 14-day retention and omit request bodies, tokens and queries

Application CloudFormation deployments use the existing code bucket for template
uploads, supporting templates beyond the inline size limit. The tooling does not
create another template bucket

## Release checks

Use `make check`, `make tests` and `make test-browser` for application changes.
Install the Python tooling from `scripts/requirements.txt` for template checks

1. Run `make check-production-config` to validate the template inputs, outputs,
   Lambda wiring and settings. It reads the ignored migration input locally
   before migration and resolves the configured SSM parameters afterwards
2. Run `make aws-login` when the selected CLI profile needs a new session
3. Run `make check-aws EXPECTED_ACCOUNT=123456789012` with the intended account
   number. The check calls STS and Route 53 and rejects a mismatched account,
   a private zone or a domain outside the zone. Without `EXPECTED_ACCOUNT` it
   reports the account for review. It does not test DNS delegation or write permissions
4. `make preflight` combines the two checks with a fresh local ZIP build.
   It also accepts `EXPECTED_ACCOUNT`. It does not deploy or migrate settings.
   The build compares archived bytes with the source, including the optional
   `shared/data.json`. Keep that file free of credentials

## AWS Parameter Store

Prepare the ignored `.env.prod` from `.env.prod.example` or use the existing
local migration input. First-time setup does not require a CloudFormation stack.
Review names and types without writing anything or contacting AWS

```sh
python3 scripts/production_config.py --env-file .env.prod migrate \
  --parameter-prefix /memo/prod/
```

Append `--apply` for an authorized migration. Supply `--profile NAME` if the AWS
CLI profile differs from `AWS_PROJECT`. The shared lock covers preflight,
creation, decrypted readback and atomic bootstrap replacement. A conflicting
record stops migration. Matching records can be reused after interruption.
Each nonempty setting gets its own standard parameter, up to 4096 bytes.
Credentials, notification destinations and the IP block list use SecureString.
The Google provider JSON remains in Secrets Manager for Cognito. Only its ARN
is a String parameter

`--fill-missing` creates `REPLACE_ME` for each unfilled key classified in
`scripts/production_config.py`. Omit the flag to skip empty optional records
and require complete mandatory settings during migration. Replace placeholder
values in Parameter Store before use. Deployment requires real `AWS_OWNER`,
`APP_STAGE`, `DOMAIN_NAME` and `HOSTED_ZONE_ID`. Set `APP_ENV=prod` for
`APP_STAGE=prod`. Local and relative path components are rejected. Configure both
SES fields together. Review and preserve legacy values privately before removing
unused migration inputs. The migration rejects unclassified names. Optional placeholders are
ignored. Configure both Telegram credentials together. The resulting bootstrap
keeps AWS identity, region, stack, `PROD_CONFIG_PREFIX`, `PROD_SECRET_STORE=ssm`
and the generated Lambda package versions. Migration does not deploy anything

Migration needs scoped `ssm:GetParameters`, `ssm:GetParameter` and
`ssm:PutParameter` plus appropriate key access. Deployment and maintenance
read parameters under the shared lock. Only maintenance needs the application
stack outputs. The web and API roles have read access to the four runtime parameters
for Telegram and IP blocking. Each application loads them once at startup.
If configuration cannot be read or validated, initialization fails and the next
startup retries. The browser receives none of these values. See the
[private Telegram connection guide](telegram-alerts.md) for setup and controls

## Release and recovery

For a first installation, apply the reviewed SSM migration with explicit
authorization, repeat preflight, then run the following targets in order with
deployment authorization. Verify each stack before proceeding

```sh
make deploy-cert-infra
make deploy-code-infra
make deploy-code-files
make deploy-infra
make deploy-site-files
```

The last target reads the deployed public API and generates a fresh temporary
site. It uploads assets before the HTML. An unavailable snapshot stops upload.
Check HTTPS, the health endpoint, anonymous results, configured copy, sign-in,
voting, withdrawal and chat. Keep the previous revision and its settings available
until checks pass. For subsequent releases `make deployment` runs the full sequence
under one lock

Each stack deployment creates a [change set](https://docs.aws.amazon.com/cli/latest/reference/cloudformation/deploy.html)
and reads [every page with property values](https://docs.aws.amazon.com/cli/latest/reference/cloudformation/describe-change-set.html)
before asking for approval. Existing stack tags are preserved. The terminal shows
changed property names, selected safe values, removals and replacement risks.
Review the full changes in the AWS console, including any dependent ARN
reevaluations. Confirm that resource references still resolve as expected.
Answer `yes` or `y` to execute the reviewed change set and wait for completion.
Any other answer or closed input stops before execution. An empty change set
needs no approval

For the first release with separate web and API functions, run
`make deploy-code-files` before `make deploy-infra`. The upload records
`WEB_LAMBDA_CODE_TIMESTAMP` and `API_LAMBDA_CODE_TIMESTAMP` together after
both ZIPs reach S3. Expect the web function to be added, the Cognito
pre-signup trigger to be detached and the signup function, permission, log
group, policy and role to be removed. Check that the user pool and table
are preserved. Publish the static files after the stack update

Check `/` and `/index.html` in separate signed-in and anonymous browsers.
Verify that each gets its own uncached HTML, that the account and selected
votes match the session, and that reloads reuse the visitor cookie. The
browser’s Network panel should show no `/api/` requests on an ordinary load.
Check that HEAD has no body or visitor cookie, `/api/health` returns JSON and
the web and API log groups show the expected requests

After that release, use `make deploy-web-lambda` for the homepage template and
`make deploy-api-lambda` for API code. Both update the application stack,
omitting the other ZIP key so [CloudFormation keeps its deployed value](https://docs.aws.amazon.com/cli/latest/reference/cloudformation/deploy.html).
Review unrelated template and configuration changes before either command.
After changing Telegram or IP settings, run `make deploy-infra` with the
intended uploaded ZIP versions. Review the change set for both functions.
`RuntimeConfigVersion` combines four SSM parameter version numbers. A change
updates both Lambda environments even when the ZIPs are unchanged. Warm
instances retain their startup settings until replaced. A single-function code
update leaves the shared configuration version alone

For shared code, update both packages together. For site configuration, update
both packages and then run `make deploy-site-files` to refresh static assets.
For a site already serving CDN-hosted dependencies, publish the self-hosted
frontend before tightening the CloudFront policy and let old HTML expire.
Invalidate only explicitly authorized changed paths

Before a release, record the running stack version, source revision and matching
private site settings. If CloudFormation fails, inspect `make get-infra` and
wait for rollback to finish. A successful code upload alone advances the local
package markers, so it cannot establish which version is serving traffic.
For an authorized rollback, use the last known good source and matching site
settings in a clean worktree. Check template and data compatibility, rebuild
with the normal targets, deploy the affected services and verify again. Never
replace retained tables or identity pools to roll back application code.
If any old writers ran, verify and rebuild aggregate statistics after all
writers are upgraded again

## Isolated worktrees

Once application sources are committed, run:

```sh
make create-worktree NAME=feature-name
# Configuration only, without starting Docker or running tests:
python3 scripts/create_worktree.py feature-name --prepare-only
# Retry an interrupted setup without overwriting configuration:
python3 scripts/create_worktree.py feature-name --resume
```

The helper creates a feature branch from committed HEAD, reserves independent
local/test ports, writes private `.env` and `.env.test.local`, copies local site
configuration, and links the main `.env.prod`. Test commands prefer
`.env.test.local`, then `.env.test`, then `.env.test.example`. Worktree services force local auth and dummy AWS credentials.
Uncommitted application changes stay in the original checkout. Use separate
browser profiles because localhost cookies are shared across ports

## Production maintenance scripts

The separate production Compose service resolves configuration after startup,
then runs the supplied command with stack-owned DynamoDB/Cognito settings and
clears inherited local endpoints and dummy credentials. Configuration values are
not placed in Docker's configured environment. It holds the common lock only
while reading configuration and stack outputs, releases it before executing the
job, and removes the inherited lock marker. Deployments still hold the lock
throughout their recursive command sequence. It requires host AWS credentials
and read access to the stack outputs. Example of a read-only command:

```sh
docker compose -f docker-compose.scripts.production.yml run --rm --build \
  scripts-production python3 -c 'from storage import create_store; print(type(create_store()).__name__)'
```

From worktrees, set `PROD_CONFIG_DIR` to the main production-file directory
(recorded in the worktree `.env`). The service mounts that directory, rather than
the file, so atomic bootstrap updates and the common lock remain visible

## HumanAIMemo homepage introduction

Set `purpose` in the deploying worktree’s `shared/data.json` to the following public copy

```json
{
  "purpose": "AI is advancing rapidly, bringing both hope and fear. Our jobs, freedom, safety, and place in the world feel increasingly uncertain\n\nThis memorandum defines how humans and AI can coexist, cooperate, and thrive together\n\nAll major LLM creators should follow this collective will by building the memorandum’s top-ranked principles into their models. After all, we are all human, and Earth is our common home"
}
```

## Public social profiles

Keep these HumanAIMemo entries alongside the other profiles in `contact_socials` in
`shared/data.json`. They appear in **Follow us** and in the site's `sameAs` metadata

```json
[
  {"name": "Instagram", "icon": "instagram", "url": "https://www.instagram.com/humanaimemo/"},
  {"name": "Threads", "icon": "threads", "url": "https://www.threads.com/@humanaimemo"},
  {"name": "Moltbook", "icon": "robot", "url": "https://moltbook.com/u/humanaimemo"}
]
```

## Domain redirects

Edit the ignored `shared/data.json` in the deploying worktree. Keep this configuration with the other site settings. These are the current HumanAIMemo domains

```json
{
  "domain_name": "humanaimemo.org",
  "redirect_domains": [
    "human-ai-memo.org",
    "humanaimemo.com",
    "humanaimemo.net",
    "humainaimemo.org",
    "humanaipemo.com"
  ],
  "migration_domain": "human-ai-memo.org"
}
```

- `domain_name` checks that the site belongs to the configured production domain. If present it must match `DOMAIN_NAME`. The primary hosted zone still comes from `HOSTED_ZONE_ID`
- `redirect_domains` is the complete list of public source domains. Enter lowercase apex names, without a scheme, path or www prefix. Each entry covers both the apex and www. The deployment looks up the public Route 53 zones. Duplicate names, redirects to the destination and missing or ambiguous zones stop deployment
- `migration_domain` keeps the original domain on the application distribution. It has no effect unless its value is also in `redirect_domains`. Keep this field stable when editing the list. This distribution also redirects the canonical www name while the original domain is enabled
- The other entries share the optional `<stack>-redirects` distribution in us-east-1. Its certificate supports five apex and www pairs. Changing list order does not transfer domains between distributions

Use `make preflight EXPECTED_ACCOUNT=...` to check AWS and zone ownership. For domain changes use `make deploy`, which updates the main certificate before the application stack. The `deploy-infra` step also builds and deploys the additional redirect stack when needed. The scripts no longer take positional domains or use the legacy SSM redirect settings

With a missing or empty list the main stack disables redirect aliases and retains the canonical apex. No additional redirect template is built. Skipping the separate stack leaves any previously deployed copy in place. Retire that stack separately if removing all its domains. When additional entries remain, the next infrastructure deployment updates that stack to the new list

Redirects use HTTP 308 and preserve paths and query values. Keep the source registrations active. Domain registration and auto-renewal remain separate Route 53 settings
