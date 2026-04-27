# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] — 2026-04-24

Initial public release.

### Added

- `argparse` CLI layer with `--token`, `--backup-dir`, `--sync-mode`, `--base-url`, `--env-file`, `--svg`/`--no-svg`, `--png`/`--no-png`, `--version`. CLI flags take precedence over environment variables.
- GitHub Actions CI workflow (lint + test on Python 3.11, 3.12, 3.13).
- `CONTRIBUTING.md` with development workflow, coverage requirements, and release steps.
- `CHANGELOG.md` (this file).
- Tests for CLI arg handling (`tests/test_cli.py`) and CWD-based `.env` loading (`tests/test_env_loading.py`), including a regression guard against the old `parent.parent.parent` lookup.
- `[project.scripts] mermaid-sync = "sync:main"` console-script entry point.

### Changed

- `.env` is now loaded from the current working directory (with an explicit `--env-file` override and a fallback to `.env` next to `sync.py`), not from a hardcoded monorepo-relative path.
- `README.md` rewritten for a fresh-clone audience: quick-start, configuration table, CLI synopsis, testing, troubleshooting.
- `.env.example` no longer leaks a monorepo `PYTHONPATH`; only documented variables remain.
- `_setup_logging` is now idempotent — repeated calls in the same process do not duplicate log handlers.
- Bumped to v0.3.0; added `license = "Apache-2.0"` metadata.

### Removed

- `debug_auth.py` — developer-only diagnostic script with hardcoded paths.
- `discover_endpoint.py` — developer-only endpoint-probing script with hardcoded paths.
- `common-mermaid.ps1` — bash content masquerading as PowerShell, with hardcoded `/workspaces/effektivai/` paths.

### Fixed

- Three `E501` (line too long) lint errors in `sync.py`. `make lint` is now green.
- Misleading `MERMAID_API_TOKEN not found` error message now references `.env` in the current directory, `--token`, or the env var.
