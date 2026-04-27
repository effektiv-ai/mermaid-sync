"""
Mermaid Chart Sync — bidirectional sync between local .mmd files and Mermaid Chart.

Supports three modes:
  - "sync"     (default) — bidirectional, last-modified-wins
  - "download" — one-way pull from remote
  - "upload"   — one-way push to remote
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

__version__ = "0.3.0"

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass
class SyncConfig:
    """All tuneable knobs for the sync process."""

    api_token: str = ""
    base_url: str = "https://www.mermaidchart.com/rest-api"
    backup_dir: str = "./diagrams"
    sync_mode: str = "sync"  # "sync" | "download" | "upload"
    export_svg: bool = True
    export_png: bool = True
    sync_meta_file: str = ""  # derived from backup_dir if empty

    _VALID_SYNC_MODES = ("sync", "download", "upload")

    def __post_init__(self) -> None:
        if self.sync_mode not in self._VALID_SYNC_MODES:
            raise ValueError(
                f"Invalid sync_mode {self.sync_mode!r}; expected one of {self._VALID_SYNC_MODES}"
            )
        if not self.sync_meta_file:
            self.sync_meta_file = os.path.join(self.backup_dir, ".sync-meta.json")


@dataclass
class SyncStats:
    """Counters for each action type."""

    downloaded: int = 0
    uploaded: int = 0
    pushed: int = 0
    pulled: int = 0
    up_to_date: int = 0
    failed: int = 0
    svg_ok: int = 0
    svg_fail: int = 0
    png_ok: int = 0
    png_fail: int = 0


@dataclass
class SyncResult:
    """Return value from a sync run — stats + per-file actions."""

    stats: SyncStats = field(default_factory=SyncStats)
    actions: list[tuple[str, str, str]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*]')
_MAX_HIERARCHY_DEPTH = 50  # guard against cycles in parentID chains


def sanitize_filename(name: str) -> str:
    """Strip characters that are invalid in filenames."""
    if not name:
        return "Untitled"
    clean = _UNSAFE_FILENAME_RE.sub("", name).strip()
    return clean if clean else "Untitled"


def parse_iso(ts_str: str | None) -> datetime | None:
    """Parse an ISO 8601 timestamp string to a timezone-aware datetime."""
    if not ts_str:
        return None
    if ts_str.endswith("Z"):
        ts_str = ts_str[:-1] + "+00:00"
    return datetime.fromisoformat(ts_str)


def get_local_mtime(file_path: str) -> datetime:
    """Return the modification time of *file_path* as a UTC datetime."""
    return datetime.fromtimestamp(os.path.getmtime(file_path), tz=UTC)


def build_project_path(project: dict, projects_by_id: dict[str, dict]) -> list[str]:
    """Walk *parentID* links to build the full path from root to *project*.

    Returns a list of sanitised project titles, root-first.
    Caps traversal at ``_MAX_HIERARCHY_DEPTH`` to guard against cycles.
    """
    parts: list[str] = []
    current: dict | None = project
    seen: set[str] = set()

    while current:
        pid = current.get("id", "")
        if pid in seen or len(parts) >= _MAX_HIERARCHY_DEPTH:
            break
        seen.add(pid)

        parts.insert(0, sanitize_filename(current.get("title", "Untitled Project")))

        parent_id = current.get("parentID")
        current = projects_by_id.get(parent_id) if parent_id else None

    return parts


# ---------------------------------------------------------------------------
# Sync-metadata persistence
# ---------------------------------------------------------------------------


def load_sync_meta(path: str) -> dict:
    """Load the JSON sync-metadata file. Returns ``{}`` on missing/corrupt file."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("Sync metadata is not a dict — resetting.")
            return {}
        return data
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Could not read sync metadata (%s) — resetting.", exc)
        return {}


def save_sync_meta(meta: dict, path: str) -> None:
    """Persist *meta* as pretty-printed JSON."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, sort_keys=True)


def record_sync(
    sync_meta: dict,
    rel_path: str,
    remote_updated_at: str | None,
    local_path: str,
) -> None:
    """Store both remote *updatedAt* and local mtime for *rel_path*."""
    entry: dict[str, str | None] = {"remote_updatedAt": remote_updated_at}
    if local_path and os.path.exists(local_path):
        entry["local_mtime"] = get_local_mtime(local_path).isoformat()
    sync_meta[rel_path] = entry


# ---------------------------------------------------------------------------
# HTTP session factory
# ---------------------------------------------------------------------------


def get_session(api_token: str) -> requests.Session:
    """Create a ``requests.Session`` with retry logic and auth headers."""
    session = requests.Session()
    retries = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=["GET", "POST", "PATCH"],
    )
    session.mount("https://", HTTPAdapter(max_retries=retries))
    session.headers.update(
        {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}
    )
    return session


# ---------------------------------------------------------------------------
# SVG tooling
# ---------------------------------------------------------------------------


def check_mermaid_cli() -> bool:
    """Return ``True`` if ``mmdc`` is on PATH and runnable."""
    try:
        result = subprocess.run(["mmdc", "--version"], capture_output=True, text=True, timeout=5)
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


def install_mermaid_cli() -> bool:
    """Install ``@mermaid-js/mermaid-cli`` globally via npm."""
    try:
        logger.info("Installing @mermaid-js/mermaid-cli...")
        result = subprocess.run(
            ["npm", "install", "-g", "@mermaid-js/mermaid-cli"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode == 0:
            logger.info("Mermaid CLI installed successfully!")
            return True
        logger.error("Installation failed: %s", result.stderr)
        return False
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        logger.error("Installation error: %s", exc)
        return False


def render_svg(mmd_path: str, svg_path: str) -> bool:
    """Render *mmd_path* to SVG via ``mmdc``.  Returns success flag."""
    try:
        result = subprocess.run(
            ["mmdc", "-i", mmd_path, "-o", svg_path, "-b", "transparent"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


def render_png(mmd_path: str, png_path: str) -> bool:
    """Render *mmd_path* to high-quality PNG via ``mmdc``.  Returns success flag."""
    try:
        result = subprocess.run(
            [
                "mmdc",
                "-i",
                mmd_path,
                "-o",
                png_path,
                "-b",
                "transparent",
                "-s",
                "4",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.returncode == 0
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


# ---------------------------------------------------------------------------
# Remote index building
# ---------------------------------------------------------------------------


def build_remote_index(
    session: requests.Session,
    projects: list[dict],
    projects_by_id: dict[str, dict],
    base_url: str,
) -> tuple[dict[str, dict], dict[str, str]]:
    """Build maps of *rel_path → doc-info* and *folder_path → project_id*."""
    remote_docs: dict[str, dict] = {}
    project_paths: dict[str, str] = {}

    for project in projects:
        p_id = project.get("id")
        path_parts = build_project_path(project, projects_by_id)
        folder_path = os.path.join(*path_parts)
        project_paths[folder_path] = p_id

        try:
            resp = session.get(f"{base_url}/projects/{p_id}/documents")
            resp.raise_for_status()
            documents = resp.json()
        except requests.exceptions.RequestException:
            continue

        for doc in documents:
            d_title = sanitize_filename(doc.get("title", "Untitled Diagram"))
            rel_path = os.path.join(folder_path, f"{d_title}.mmd")
            remote_docs[rel_path] = {
                "documentID": doc.get("documentID"),
                "projectID": p_id,
                "title": d_title,
                "updatedAt": doc.get("updatedAt"),
                "code": doc.get("code") or doc.get("content"),
            }

    return remote_docs, project_paths


def find_or_create_project(
    session: requests.Session,
    folder_path: str,
    project_paths: dict[str, str],
    projects_by_id: dict[str, dict],
    base_url: str,
) -> str | None:
    """Ensure the full project hierarchy exists for *folder_path*.

    Returns the project ID of the leaf, or ``None`` on failure.
    """
    if folder_path in project_paths:
        return project_paths[folder_path]

    parts = Path(folder_path).parts
    current_path = ""
    parent_id: str | None = None

    for part in parts:
        current_path = os.path.join(current_path, part) if current_path else part

        if current_path in project_paths:
            parent_id = project_paths[current_path]
            continue

        payload: dict[str, str] = {"title": part}
        if parent_id:
            payload["parentID"] = parent_id

        try:
            resp = session.post(f"{base_url}/projects", json=payload)
            resp.raise_for_status()
            new_project = resp.json()
            new_id = new_project["id"]
            project_paths[current_path] = new_id
            projects_by_id[new_id] = new_project
            parent_id = new_id
            logger.info("      Created project: %s", current_path)
        except requests.exceptions.RequestException as exc:
            logger.error("      Failed to create project '%s': %s", current_path, exc)
            return None

    return parent_id


# ---------------------------------------------------------------------------
# Core sync actions
# ---------------------------------------------------------------------------


def fetch_full_code(session: requests.Session, doc_info: dict, base_url: str) -> str | None:
    """Return the mermaid code for a document, fetching if needed."""
    if doc_info.get("code"):
        return doc_info["code"]
    doc_id = doc_info.get("documentID")
    if not doc_id:
        return None
    try:
        resp = session.get(f"{base_url}/documents/{doc_id}")
        resp.raise_for_status()
        return resp.json().get("code")
    except requests.exceptions.RequestException:
        return None


def download_diagram(
    code: str,
    file_path: str,
    svg_available: bool,
    export_svg: bool,
    export_png: bool = False,
) -> tuple[bool, bool, bool]:
    """Write *code* to *file_path* and optionally render SVG and PNG.

    Returns ``(mmd_ok, svg_ok, png_ok)``.
    """
    os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(code)

    base = file_path.rsplit(".", 1)[0]

    svg_ok = False
    if export_svg and svg_available:
        svg_ok = render_svg(file_path, base + ".svg")

    png_ok = False
    if export_png and svg_available:
        png_ok = render_png(file_path, base + ".png")

    return True, svg_ok, png_ok


def upload_diagram(
    session: requests.Session,
    file_path: str,
    project_id: str,
    title: str,
    base_url: str,
) -> tuple[str | None, str | None]:
    """Create a new remote document with the local file's code.

    Returns ``(documentID, updatedAt)`` or ``(None, None)`` for empty files.
    """
    code = Path(file_path).read_text(encoding="utf-8")
    if not code.strip():
        return None, None

    resp = session.post(
        f"{base_url}/projects/{project_id}/documents",
        json={"title": title},
    )
    resp.raise_for_status()
    doc_id = resp.json()["documentID"]

    updated_at = push_code_to_remote(session, doc_id, code, base_url)
    return doc_id, updated_at


def push_code_to_remote(
    session: requests.Session, doc_id: str, code: str, base_url: str
) -> str | None:
    """PATCH *code* to an existing remote document.  Returns server ``updatedAt``."""
    resp = session.patch(
        f"{base_url}/documents/{doc_id}",
        json={"code": code},
    )
    resp.raise_for_status()
    return resp.json().get("updatedAt")


# ---------------------------------------------------------------------------
# Summary output
# ---------------------------------------------------------------------------


def print_summary_table(
    sync_actions: list[tuple[str, str, str]],
    stats: SyncStats,
    backup_dir: str = ".",
) -> None:
    """Log a grouped summary table of every action taken during sync."""
    total = (
        stats.downloaded
        + stats.uploaded
        + stats.pushed
        + stats.pulled
        + stats.up_to_date
        + stats.failed
    )
    changed = total - stats.up_to_date

    logger.info("")
    logger.info("=" * 72)
    logger.info("  SYNC SUMMARY")
    logger.info("=" * 72)

    if sync_actions:
        col_file = max(len(Path(a[0]).name) for a in sync_actions)
        col_file = max(col_file, 8)
        col_action = max(len(a[1]) for a in sync_actions)
        col_action = max(col_action, 6)
        col_source = max(len(a[2]) for a in sync_actions)
        col_source = max(col_source, 6)

        hdr = f"  {'Diagram':<{col_file}}   {'Action':<{col_action}}   {'Source':<{col_source}}"
        logger.info(hdr)
        logger.info(
            "  %s   %s   %s",
            "-" * col_file,
            "-" * col_action,
            "-" * col_source,
        )

        current_folder: str | None = None
        for rel_path, action, source in sync_actions:
            folder = str(Path(rel_path).parent)
            filename = Path(rel_path).name

            if folder != current_folder:
                current_folder = folder
                logger.info("  [%s]", folder)

            logger.info(
                "    %s   %s   %s",
                filename.ljust(col_file),
                action.ljust(col_action),
                source.ljust(col_source),
            )

        logger.info("")

    logger.info("  Totals:")
    logger.info(
        "    Changed:    %3d  (Downloaded: %d, Pulled: %d, Uploaded: %d, Pushed: %d)",
        changed,
        stats.downloaded,
        stats.pulled,
        stats.uploaded,
        stats.pushed,
    )
    logger.info("    Up to date: %3d", stats.up_to_date)
    if stats.failed:
        logger.info("    Failed:     %3d", stats.failed)
    if stats.svg_ok:
        logger.info("    SVGs:       %3d", stats.svg_ok)
    if stats.png_ok:
        logger.info("    PNGs:       %3d", stats.png_ok)
    logger.info("    Location:   %s", os.path.abspath(backup_dir))
    logger.info("=" * 72)


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def resolve_mmdc(cfg: SyncConfig) -> bool:
    """Check for mmdc, optionally prompting to install.  Returns availability."""
    if not cfg.export_svg and not cfg.export_png:
        return False
    available = check_mermaid_cli()
    if available:
        logger.info("Mermaid CLI (mmdc) found - SVG export enabled")
        return True
    logger.warning("Mermaid CLI (mmdc) not found")
    try:
        response = input("\n   Would you like to install it now? (y/N): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        response = "n"
    if response in ("y", "yes") and install_mermaid_cli():
        available = check_mermaid_cli()
    if not available:
        logger.info("   SVG export will be skipped")
    return available


def _parse_prev_sync(sync_meta: dict, rel_path: str) -> tuple[datetime | None, datetime | None]:
    """Extract previous remote and local timestamps from metadata.

    Handles both the current two-field dict format and the legacy single-string format.
    """
    prev = sync_meta.get(rel_path)
    if isinstance(prev, dict):
        return parse_iso(prev.get("remote_updatedAt")), parse_iso(prev.get("local_mtime"))
    if isinstance(prev, str):
        ts = parse_iso(prev)
        return ts, ts
    return None, None


def sync(cfg: SyncConfig) -> SyncResult:
    """Run the full sync process.  Returns a ``SyncResult``."""
    result = SyncResult()
    stats = result.stats
    actions = result.actions

    if not cfg.api_token:
        logger.error(
            "MERMAID_API_TOKEN not found.\n"
            "   Add it to a .env file in the current directory, pass --token, "
            "or set the environment variable.\n"
            "   Get your token from: https://www.mermaidchart.com/app/user/settings"
        )
        return result

    session = get_session(cfg.api_token)
    logger.info("Starting Mermaid Chart Sync (mode: %s)...", cfg.sync_mode)

    svg_available = resolve_mmdc(cfg)

    # --- Fetch projects ---
    try:
        logger.info("Fetching project list...")
        resp = session.get(f"{cfg.base_url}/projects")
        if resp.status_code == 401:
            logger.critical("Authentication Failed! Check your API Token.")
            return result
        resp.raise_for_status()
        projects: list[dict] = resp.json()
        logger.info("Found %d projects.", len(projects))
    except requests.exceptions.RequestException as exc:
        logger.critical("Critical Error fetching projects: %s", exc)
        return result

    projects_by_id = {p["id"]: p for p in projects}

    # --- Build remote index ---
    logger.info("Building remote document index...")
    remote_docs, project_paths = build_remote_index(session, projects, projects_by_id, cfg.base_url)
    logger.info("Found %d remote diagrams.", len(remote_docs))

    # --- Build local index ---
    diagrams_dir = Path(cfg.backup_dir)
    diagrams_dir.mkdir(parents=True, exist_ok=True)
    local_files: dict[str, Path] = {}
    for mmd_file in diagrams_dir.rglob("*.mmd"):
        rel_path = str(mmd_file.relative_to(diagrams_dir))
        local_files[rel_path] = mmd_file

    # --- Load sync metadata ---
    sync_meta = load_sync_meta(cfg.sync_meta_file)

    # --- Process each diagram ---
    all_paths = sorted(set(remote_docs.keys()) | set(local_files.keys()))

    for rel_path in all_paths:
        in_remote = rel_path in remote_docs
        in_local = rel_path in local_files
        local_path = os.path.join(cfg.backup_dir, rel_path)
        title = Path(rel_path).stem

        try:
            if in_remote and not in_local:
                if cfg.sync_mode in ("download", "sync"):
                    code = fetch_full_code(session, remote_docs[rel_path], cfg.base_url)
                    if not code:
                        logger.warning("   Skip (empty remote): %s", rel_path)
                        stats.failed += 1
                        continue
                    mmd_ok, svg_ok, png_ok = download_diagram(
                        code, local_path, svg_available, cfg.export_svg, cfg.export_png
                    )
                    if mmd_ok:
                        logger.info("   Downloaded: %s", rel_path)
                        stats.downloaded += 1
                        actions.append((rel_path, "Downloaded (new)", "Remote"))
                        record_sync(
                            sync_meta,
                            rel_path,
                            remote_docs[rel_path]["updatedAt"],
                            local_path,
                        )
                        if svg_ok:
                            stats.svg_ok += 1
                        if png_ok:
                            stats.png_ok += 1

            elif in_local and not in_remote:
                if cfg.sync_mode in ("upload", "sync"):
                    folder_path = str(Path(rel_path).parent)
                    project_id = find_or_create_project(
                        session,
                        folder_path,
                        project_paths,
                        projects_by_id,
                        cfg.base_url,
                    )
                    if not project_id:
                        logger.error("   Could not resolve project for: %s", rel_path)
                        stats.failed += 1
                        continue
                    doc_id, updated_at = upload_diagram(
                        session, local_path, project_id, title, cfg.base_url
                    )
                    if doc_id:
                        logger.info("   Uploaded: %s", rel_path)
                        stats.uploaded += 1
                        actions.append((rel_path, "Uploaded (new)", "Local"))
                        record_sync(
                            sync_meta,
                            rel_path,
                            updated_at or datetime.now(UTC).isoformat(),
                            local_path,
                        )
                    else:
                        logger.warning("   Skip (empty local): %s", rel_path)
                        stats.failed += 1
                        actions.append((rel_path, "Skipped", "Empty"))

            else:
                # Exists in both — apply mode-specific logic
                if cfg.sync_mode == "download":
                    code = fetch_full_code(session, remote_docs[rel_path], cfg.base_url)
                    if code:
                        download_diagram(
                            code, local_path, svg_available, cfg.export_svg, cfg.export_png
                        )
                        logger.info("   Downloaded: %s", rel_path)
                        stats.downloaded += 1
                        actions.append((rel_path, "Downloaded", "Remote"))
                        record_sync(
                            sync_meta,
                            rel_path,
                            remote_docs[rel_path]["updatedAt"],
                            local_path,
                        )
                    continue

                if cfg.sync_mode == "upload":
                    code = Path(local_path).read_text(encoding="utf-8")
                    if code.strip():
                        doc_id = remote_docs[rel_path]["documentID"]
                        updated_at = push_code_to_remote(session, doc_id, code, cfg.base_url)
                        logger.info("   Pushed: %s", rel_path)
                        stats.pushed += 1
                        actions.append((rel_path, "Pushed", "Local"))
                        record_sync(
                            sync_meta,
                            rel_path,
                            updated_at or datetime.now(UTC).isoformat(),
                            local_path,
                        )
                    continue

                # Bidirectional sync — last-modified-wins
                remote_updated = parse_iso(remote_docs[rel_path].get("updatedAt"))
                local_mtime = get_local_mtime(local_path)
                prev_remote, prev_local = _parse_prev_sync(sync_meta, rel_path)

                remote_changed = prev_remote is None or (
                    remote_updated is not None and remote_updated > prev_remote
                )
                local_changed = prev_local is None or local_mtime > prev_local

                if remote_changed and local_changed:
                    if remote_updated and local_mtime and remote_updated > local_mtime:
                        code = fetch_full_code(session, remote_docs[rel_path], cfg.base_url)
                        if code:
                            download_diagram(
                                code, local_path, svg_available, cfg.export_svg, cfg.export_png
                            )
                            logger.info("   Pulled (conflict, remote newer): %s", rel_path)
                            stats.pulled += 1
                            actions.append((rel_path, "Pulled (conflict)", "Remote"))
                            record_sync(
                                sync_meta,
                                rel_path,
                                remote_docs[rel_path]["updatedAt"],
                                local_path,
                            )
                    else:
                        code = Path(local_path).read_text(encoding="utf-8")
                        if code.strip():
                            doc_id = remote_docs[rel_path]["documentID"]
                            updated_at = push_code_to_remote(session, doc_id, code, cfg.base_url)
                            logger.info("   Pushed (conflict, local newer): %s", rel_path)
                            stats.pushed += 1
                            actions.append((rel_path, "Pushed (conflict)", "Local"))
                            record_sync(
                                sync_meta,
                                rel_path,
                                updated_at or datetime.now(UTC).isoformat(),
                                local_path,
                            )

                elif remote_changed:
                    code = fetch_full_code(session, remote_docs[rel_path], cfg.base_url)
                    if code:
                        download_diagram(
                            code, local_path, svg_available, cfg.export_svg, cfg.export_png
                        )
                        logger.info("   Pulled: %s", rel_path)
                        stats.pulled += 1
                        actions.append((rel_path, "Pulled", "Remote"))
                        record_sync(
                            sync_meta,
                            rel_path,
                            remote_docs[rel_path]["updatedAt"],
                            local_path,
                        )

                elif local_changed:
                    code = Path(local_path).read_text(encoding="utf-8")
                    if code.strip():
                        doc_id = remote_docs[rel_path]["documentID"]
                        updated_at = push_code_to_remote(session, doc_id, code, cfg.base_url)
                        logger.info("   Pushed: %s", rel_path)
                        stats.pushed += 1
                        actions.append((rel_path, "Pushed", "Local"))
                        record_sync(
                            sync_meta,
                            rel_path,
                            updated_at or datetime.now(UTC).isoformat(),
                            local_path,
                        )

                else:
                    stats.up_to_date += 1

        except Exception as exc:
            logger.error("   Failed [%s]: %s", rel_path, exc)
            stats.failed += 1
            actions.append((rel_path, "Failed", str(exc)[:40]))

    # --- Persist metadata & print summary ---
    save_sync_meta(sync_meta, cfg.sync_meta_file)
    print_summary_table(actions, stats, cfg.backup_dir)
    return result


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _load_config_from_env(env_file: str | Path | None = None) -> SyncConfig:
    """Build a ``SyncConfig`` from environment variables and defaults.

    Loads a ``.env`` file in this order (first hit wins):

      1. An explicit ``env_file`` argument (e.g. from ``--env-file``).
      2. ``./.env`` in the current working directory.
      3. ``.env`` next to ``sync.py`` (covers ``uv run`` from elsewhere).

    No monorepo-relative paths are consulted.
    """
    from dotenv import load_dotenv

    candidates: list[Path] = []
    if env_file:
        candidates.append(Path(env_file))
    candidates.append(Path.cwd() / ".env")
    candidates.append(Path(__file__).parent / ".env")
    for path in candidates:
        if path.is_file():
            load_dotenv(path, override=False)
            break

    return SyncConfig(
        api_token=os.getenv("MERMAID_API_TOKEN", ""),
        base_url=os.getenv("MERMAID_BASE_URL", "https://www.mermaidchart.com/rest-api"),
        backup_dir=os.getenv("MERMAID_BACKUP_DIR", "./diagrams"),
        sync_mode=os.getenv("MERMAID_SYNC_MODE", "sync"),
        export_svg=os.getenv("MERMAID_EXPORT_SVG", "true").lower() in ("1", "true", "yes"),
        export_png=os.getenv("MERMAID_EXPORT_PNG", "true").lower() in ("1", "true", "yes"),
    )


def _setup_logging() -> None:
    """Configure root logger once.  Safe to call multiple times in the same process."""
    root = logging.getLogger()
    if getattr(root, "_mermaid_sync_configured", False):
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler("backup.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    root._mermaid_sync_configured = True  # type: ignore[attr-defined]


def _build_parser() -> argparse.ArgumentParser:
    """Build the argparse parser for the CLI."""
    p = argparse.ArgumentParser(
        prog="mermaid-sync",
        description="Bidirectional sync between local .mmd files and Mermaid Chart.",
    )
    p.add_argument("--token", help="API token (overrides MERMAID_API_TOKEN)")
    p.add_argument(
        "--backup-dir",
        help="Local diagrams directory (overrides MERMAID_BACKUP_DIR)",
    )
    p.add_argument(
        "--sync-mode",
        choices=("sync", "download", "upload"),
        help="Sync direction (overrides MERMAID_SYNC_MODE)",
    )
    p.add_argument("--base-url", help="Override the Mermaid Chart API base URL")
    p.add_argument("--env-file", help="Path to a .env file (defaults to ./.env)")
    svg_group = p.add_mutually_exclusive_group()
    svg_group.add_argument("--svg", dest="export_svg", action="store_true", default=None)
    svg_group.add_argument("--no-svg", dest="export_svg", action="store_false")
    png_group = p.add_mutually_exclusive_group()
    png_group.add_argument("--png", dest="export_png", action="store_true", default=None)
    png_group.add_argument("--no-png", dest="export_png", action="store_false")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _apply_cli_overrides(cfg: SyncConfig, args: argparse.Namespace) -> SyncConfig:
    """Apply non-None CLI arg values to *cfg* in place.  CLI > env > default."""
    if args.token:
        cfg.api_token = args.token
    if args.backup_dir:
        cfg.backup_dir = args.backup_dir
        cfg.sync_meta_file = os.path.join(cfg.backup_dir, ".sync-meta.json")
    if args.sync_mode:
        cfg.sync_mode = args.sync_mode
    if args.base_url:
        cfg.base_url = args.base_url
    if args.export_svg is not None:
        cfg.export_svg = args.export_svg
    if args.export_png is not None:
        cfg.export_png = args.export_png
    return cfg


def main(argv: list[str] | None = None) -> int:
    """CLI entry point.  Returns exit code (0 on success, 2 on invalid config)."""
    _setup_logging()
    args = _build_parser().parse_args(argv)
    cfg = _load_config_from_env(env_file=args.env_file)
    cfg = _apply_cli_overrides(cfg, args)
    try:
        cfg.__post_init__()  # re-validate after overrides
    except ValueError as exc:
        logger.critical("%s", exc)
        return 2
    sync(cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
