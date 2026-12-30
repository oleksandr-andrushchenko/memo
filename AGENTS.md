# Repository guidelines

## Working principles

- Think before coding. State your assumptions, map the blast radius, and ask when the task is ambiguous. Read the surrounding code before changing it
- Simplicity first. Prefer the smallest change that solves the problem. No new abstractions or patterns unless the task needs them
- Surgical changes. Touch only what the task requires. Match the surrounding code style; don't reformat or refactor unrelated code
- Goal-driven. Define a verifiable success check up front, then loop until it passes

## Writing style

- Omit the final period from the last sentence of each standalone piece of project copy, including headings, paragraphs, list items, site settings, messages, metadata and documentation
- Keep periods between sentences and preserve question marks, exclamation marks, ellipses, abbreviations, URLs, code syntax and user submissions

## Layout

- Each Lambda has a thin `handler.py` and its own Starlette application and controllers in `app.py`. `web-lambda/` owns the homepage and template. `api-lambda/` handles other API requests. `static/` holds browser code and styles
- `shared/` contains the API Gateway adapter, routing, middleware, startup settings and database access. `shared/memo/` contains Memo's storage operations, authentication, events and presentation
- `scripts/` contains builds, local databases, worktree setup, and production tooling. `tests/` contains native, browser, and isolated-service tests; supporting notes live in `docs/`
- Treat `.agents/`, `.codex/`, `.aws/`, and `.git/` as environment metadata

## Implementation and verification

- Follow `.editorconfig`. Prefer small modules, explicit imports, and existing primitives; avoid unnecessary dependencies
- Prefer Bootstrap components/utilities. Keep custom CSS for typography, responsive geometry, and disclosure behavior
- Keep initial item markup in `shared/memo/presentation.py` consistent with live rendering in `static/scripts.js`
- Run `make check` for native Python/JavaScript checks and `make tests` for functional changes. The latter uses dummy credentials and its own temporary DynamoDB stack. Run `make test-browser` for browser behavior changes
- External services must be mocked in Python tests. The test-only network guard permits loopback and declared Docker services; even swallowed external-call attempts fail the suite. Never disable the guard to make a test pass
- Add regression tests for behavior changes. Preserve user data and existing unrelated edits
- Review `git diff --check` and relevant diffs. Most application files may still be untracked; use a task-specific comparison against their starting contents when needed

## Configuration and production tooling

- Never commit credentials, tokens, local configuration, or runtime data
- Keep local `.env`, `.env.test`, and `.env.test.local` ignored. Track generic `.env.example` and `.env.test.example`; never copy production values into tests
- Optional site settings belong in ignored `shared/data.json`, over `shared/data.default.json`
- Worktrees have independent local/test ports and share production configuration through a symlink. Use the existing worktree helper when asked to create one
- Hold the shared production lock during configuration resolution and deployment; maintenance jobs release it after capturing their environment snapshot and must not claim the released lock
- Never print raw provider exception details, request bodies, credentials, callback codes, or credential-bearing URLs. Log safe error types and return generic public failures
- Before executing a CloudFormation change set, review all pages with property values, check removals, replacements and resolved references, and preserve unrelated parameters and stack tags. Keep sensitive values out of logs
- CDN invalidation requires exact changed-file paths; never use `/*` or directory wildcards. Uploading/deploying does not authorize cache invalidation

## Review and delivery

- Leave changes unstaged and uncommitted for review unless explicitly instructed otherwise
- Commits, pushes, merges, deployments, and publishing require explicit instructions for that action. Implementation requests and passing checks do not authorize them
- When commits are requested, use concise imperative subjects and keep each focused on a logical concern. Describe behavior, validation, and any material limitations in pull requests

## Syncing changes from sibling projects

- For cross-project checks, syncs and ports, run `python3 scripts/sibling_sync.py`
  for all siblings in the script's `SOURCES` by default. When the user names
  a source, append only that sibling's directory name. Each project maintains
  its own `SOURCES` list of directories relative to its parent. When porting
  this workflow, preserve the destination's stack and local conventions.
  Read committed changes from local `main` and leave sibling checkouts untouched.
  Use the last 30 days for each first review unless a different window is
  requested with `--since`. Then review changes since each source's last
  successful port plus deferred items.
  Keep all snapshots, proposals and checkpoints in ignored `.tmp/sibling-sync/`.
  If a source or its history is unavailable, report it without resetting state
- The script groups matching patches. Review the actual behavior across the
  selected sources and HumanAIMemo, including follow-up fixes and reversions.
  Group equivalent changes once and retain all relevant source references.
  Use `Ported-from` trailers to trace earlier ports and changes returning to
  their original project. Inspect the diff for new work even when a reference
  matches. Never skip or combine changes solely because they share a reference
- Apply all three checks before proposing a change and again before porting it
  - **No regression.** Preserve stronger local behavior, safeguards, usability,
    performance and maintainability. Adapt only the parts that improve quality.
    Skip changes with unresolved regression risks
  - **A real gap.** Exclude behavior already implemented here, even when the
    code differs. For partial overlaps, consider only the missing improvement
  - **Concrete value to HumanAIMemo.** Identify an existing project need,
    how the change addresses it and how to verify the benefit. Skip speculative
    features, cosmetic churn and changes whose benefits do not justify the cost.
  Apply these checks to deferred items too. If nothing qualifies, say so
- Present a numbered proposal of unique applicable changes with priority,
  description, benefit, risks or dependencies and source commits. Wait for the
  user's approval before editing. Adapt only approved changes to HumanAIMemo.
  Leave them unstaged and uncommitted unless separately instructed
- After an approved port succeeds, run `python3 scripts/sibling_sync.py SOURCE
  --complete SHA` for each successfully ported source. Use the full `through`
  SHA from its reviewed snapshot, never a newly resolved tip. Include
  `--defer SHA` for each still-pending source commit, including partially
  ported commits. Do not advance a source on a check, a proposal, an unsuccessful
  port or a run with no approved changes from that source
- When explicitly asked to commit ports, make one focused commit per independent
  improvement, including its tests and documentation. Combine overlapping
  implementations of the same improvement. Preserve the source subject and
  description when accurate. For partial, adapted or combined ports, describe
  the resulting local behavior, relevant adaptations and scope in the commit
  message. Avoid generic sync titles
- End each port commit message with a Git trailer block separated by a blank
  line. Use one `Ported-from: Project@SHA` per contributing source commit,
  with the stable project name and full reviewed commit ID. Retain distinct
  upstream trailers relevant to the ported changes, including across multiple
  hops. Exclude unrelated references from partial ports. Verify the trailers
  against the reviewed sources before committing. Original work has no such
  trailer
