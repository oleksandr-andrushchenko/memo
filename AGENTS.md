# Repository Guidelines

## Project Structure & Module Organization

This workspace currently contains no application source, tests, assets, or build configuration. Establish the layout when adding the first implementation, and update this guide alongside it.

- Place application code in `src/` and automated tests in `tests/` unless the chosen framework requires another layout.
- Keep static resources in `assets/` and supporting documentation in `docs/` when needed.
- Treat `.agents/`, `.codex/`, `.aws/`, and `.git/` as environment metadata; do not store application code there.

## Build, Test, and Development Commands

No build, test, or development commands are configured yet. When introducing a toolchain, document its installation requirements and exact commands in `README.md`. Include commands for running locally, building, testing, and checking formatting. Do not assume commands such as `npm test` or `make build` are available before their configuration exists.

## Coding Style & Naming Conventions

Follow the conventions of the language and framework introduced by the first implementation. Configure a formatter and linter early, and use them consistently. Prefer descriptive names, small modules, and explicit interfaces. Keep filename casing and indentation consistent within each language; avoid unrelated formatting changes.

## Testing Guidelines

No testing framework or coverage threshold is configured. Add automated tests with new behavior and regression tests for bug fixes. Use descriptive test names that identify the behavior and expected outcome. Document the test runner and any required fixtures or services when adding the first tests.

## Commit & Pull Request Guidelines

Git history is unavailable in this workspace, so no existing commit convention can be verified. Use concise, imperative commit subjects, such as `Add initial application structure`. Keep commits focused. Pull requests should explain the change, list validation performed, link relevant issues, and include screenshots for visible interface changes.

## Security & Configuration

Never commit credentials, tokens, or private configuration. Document required environment variables using placeholder values and keep local secrets outside tracked files.
