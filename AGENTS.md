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

- `shared/memo/` contains storage, authentication, presentation, and the common HTTP handler
- `api-lambda/` adapts that handler to API Gateway. `web-lambda/index.html` is the frontend template; `static/` holds browser code and styles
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
- CDN invalidation requires exact changed-file paths; never use `/*` or directory wildcards. Uploading/deploying does not authorize cache invalidation

## Review and delivery

- Leave changes unstaged and uncommitted for review unless explicitly instructed otherwise
- Commits, pushes, merges, deployments, and publishing require explicit instructions for that action. Implementation requests and passing checks do not authorize them
- When commits are requested, use concise imperative subjects and keep each focused on a logical concern. Describe behavior, validation, and any material limitations in pull requests
