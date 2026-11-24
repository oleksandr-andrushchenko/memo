# Production configuration and worktrees

Memo follows the deployment practices ported from SysDesPro. Current local
`.env.prod` settings remain supported. Start from `.env.prod.example`, keep real
configuration untracked, and use `make deployment` (alias of `make deploy`).

## Shared deployment lock

Deployment and stack-inspection Make targets acquire `.production-deploy.lock`
beside the resolved `.env.prod`. Worktrees link to the main file, so one lock
covers a complete recursive deployment. Generated API ZIP versions are written
atomically to the resolved file without replacing worktree symlinks. Cleanup
removes build artifacts only; it preserves configuration, locks, emails and data.

Targeted cache invalidation uses familiar commands:

```sh
make drop-cdn-cache CDN_PATHS='/ /index.html /scripts.js /forms.mjs'
```

No paths are assumed: empty lists, wildcards, and directory paths are rejected.
List each changed asset explicitly. Deployment and upload commands do not
automatically invalidate caches. HTTP API
access logs have 14-day retention and omit request bodies, tokens and queries.

Application CloudFormation deployments use the existing code bucket for template
uploads, supporting templates beyond the inline size limit. The tooling does not
create another template bucket.

## Optional AWS configuration records

By default, all deployment settings come from the explicit `.env.prod` file.
Optionally migrate nonempty settings to individual SSM String parameters such as
`/memo/prod/DOMAIN_NAME`. No manifest or aggregate JSON record is used. Existing
Google secret ARNs remain references; raw credentials are not copied. Memo
currently needs no new Secrets Manager records; the sibling's secret-prefix
convention is retained for compatibility.

Review without changing local or AWS configuration:

```sh
python3 scripts/production_config.py --env-file .env.prod migrate \
  --parameter-prefix /memo/prod/ --secret-prefix memo/prod/
```

An explicitly requested application of that migration adds `--apply`. It creates
records without overwriting existing values, verifies readback, then atomically
replaces `.env.prod` with AWS profile/region/stack, namespace pointers and the
existing generated API ZIP version. Conflicting records preserve the original
file; an interrupted operation can be retried with matching records. Unknown keys
require explicit classification in `scripts/production_config.py`.

Migration alone never deploys. Subsequent deployments read the current records;
application requests do not. The deployment identity needs scoped SSM
`GetParameters`; migration additionally needs `PutParameter` and `GetParameter`.
Legacy configuration requires no new permissions. No record migration has been
performed as part of this code change.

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
browser profiles because localhost cookies are shared across ports.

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
  scripts-production python3 -c 'from app_config import create_store; print(type(create_store()).__name__)'
```

From worktrees, set `PROD_CONFIG_DIR` to the main production-file directory
(recorded in the worktree `.env`). The service mounts that directory, rather than
the file, so atomic bootstrap updates and the common lock remain visible.
