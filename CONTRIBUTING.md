# Contributing to mermaid-sync

Thanks for your interest! This project is small and easy to get started with.

## Development setup

```bash
git clone https://github.com/effektiv-ai/mermaid-sync
cd mermaid-sync
make init    # uv sync --all-extras
```

You will need [`uv`](https://docs.astral.sh/uv/) on your `PATH`.

## Before opening a PR

```bash
make lint   # ruff check + ruff format --check
make test   # pytest with coverage
```

Coverage must remain at or above **90%** (current baseline: 99%+). New features must include tests.

## Commit style

Conventional-ish: `feat:`, `fix:`, `docs:`, `test:`, `chore:`. Keep commits focused and the summary line under 72 characters.

## Releasing

1. Bump `version` in `pyproject.toml` and `__version__` in `sync.py`.
2. Add a section to `CHANGELOG.md`.
3. Tag `vX.Y.Z` and push the tag.

CI runs lint + tests on Python 3.11, 3.12, and 3.13 for every PR and every push to `main`.
