# mermaid-sync

Bidirectional sync between local `.mmd` files and your [Mermaid Chart](https://www.mermaidchart.com) account, with optional SVG/PNG rendering via [`@mermaid-js/mermaid-cli`](https://github.com/mermaid-js/mermaid-cli).

- Download remote diagrams that don't exist locally
- Upload local `.mmd` files that don't exist remotely (creating projects as needed)
- Resolve conflicts by comparing timestamps (last-modified-wins)
- Track sync state in `diagrams/.sync-meta.json`
- Optionally render `.svg` and `.png` previews alongside each `.mmd`

## Quick start

```bash
git clone https://github.com/effektiv-ai/mermaid-sync
cd mermaid-sync
make init                          # uv sync --all-extras
cp .env.example .env               # then paste your token into .env
uv run python sync.py              # or: make sync
```

Your API token comes from [Mermaid Chart → User Settings](https://www.mermaidchart.com/app/user/settings).

## Configuration

Every option can be set three ways. Precedence is **CLI flag > environment variable > default**.

| Option           | CLI flag          | Env var                 | Default                                     |
|------------------|-------------------|-------------------------|---------------------------------------------|
| API token        | `--token`         | `MERMAID_API_TOKEN`     | *(required)*                                |
| Diagrams dir     | `--backup-dir`    | `MERMAID_BACKUP_DIR`    | `./diagrams`                                |
| Sync mode        | `--sync-mode`     | `MERMAID_SYNC_MODE`     | `sync`                                      |
| Base URL         | `--base-url`      | `MERMAID_BASE_URL`      | `https://www.mermaidchart.com/rest-api`     |
| SVG export       | `--svg/--no-svg`  | `MERMAID_EXPORT_SVG`    | `true`                                      |
| PNG export       | `--png/--no-png`  | `MERMAID_EXPORT_PNG`    | `true`                                      |
| `.env` file path | `--env-file PATH` | —                       | `./.env`, falling back to `.env` next to `sync.py` |

Sync modes:

- `sync` — bidirectional, last-modified-wins (default)
- `download` — one-way pull from remote
- `upload` — one-way push to remote

## CLI

```
uv run python sync.py [--token TOKEN] [--backup-dir DIR] [--sync-mode MODE]
                      [--base-url URL] [--env-file PATH]
                      [--svg | --no-svg] [--png | --no-png]
                      [--version] [-h]
```

Examples:

```bash
# One-way pull, no SVG rendering
uv run python sync.py --sync-mode download --no-svg

# Custom diagrams directory
uv run python sync.py --backup-dir ~/diagrams

# Override the .env file location
uv run python sync.py --env-file /etc/mermaid-sync.env
```

Run `uv run python sync.py --help` for the full list.

## SVG / PNG rendering

SVG and PNG export requires [`@mermaid-js/mermaid-cli`](https://github.com/mermaid-js/mermaid-cli) (`mmdc`) on your `PATH`. `sync.py` will detect it automatically and prompt you to install it via `npm install -g @mermaid-js/mermaid-cli` on first run. Use `--no-svg` / `--no-png` to skip rendering.

On Linux, rendering may need Chromium system libraries: `libatk1.0-0t64`, `libatk-bridge2.0-0t64`, `libcups2t64`, `libgbm1`, `libasound2t64`, `libatspi2.0-0t64`, `libnss3`, `libxkbcommon0`, `libxss1`.

## Testing

This project uses [`uv`](https://docs.astral.sh/uv/) + `pytest` + `ruff`.

```bash
make init    # install dev deps into .venv
make test    # pytest --cov=. --cov-report=term-missing tests/
make lint    # ruff check . && ruff format --check .
```

Or directly:

```bash
uv run pytest --cov=. --cov-report=term-missing tests/
uv run ruff check .
uv run ruff format --check .
```

Coverage must stay **≥ 90 %** (current baseline: 99 %+). New features must include tests.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow, commit conventions, and release steps.

## API reference

The script uses the Mermaid Chart REST API:

- `GET  /rest-api/projects` — list all projects
- `POST /rest-api/projects` — create a project
- `GET  /rest-api/projects/{id}/documents` — list documents in a project
- `POST /rest-api/projects/{id}/documents` — create a document
- `GET  /rest-api/documents/{id}` — fetch full document details
- `PATCH /rest-api/documents/{id}` — update a document's code
- `GET  /rest-api/users/me` — current user info

Authentication is `Authorization: Bearer <token>`.

## Troubleshooting

### `MERMAID_API_TOKEN not found`

Ensure `.env` exists in the directory you're running from (or pass `--env-file PATH` / `--token TOKEN`).

### `401 Unauthorized`

Your token may be expired or lack the required scopes. Regenerate from [User Settings](https://www.mermaidchart.com/app/user/settings).

### Sync keeps re-syncing files

Delete `diagrams/.sync-meta.json` to reset the sync ledger; the next run re-establishes a baseline.

### `mmdc` isn't found

Install with `npm install -g @mermaid-js/mermaid-cli`, or run with `--no-svg --no-png` to skip preview rendering.

## License

[Apache 2.0](LICENSE).
