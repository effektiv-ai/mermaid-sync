"""Shared fixtures for mermaid sync tests."""

from __future__ import annotations

import json

import pytest
import responses

from sync import SyncConfig

BASE_URL = "https://www.mermaidchart.com/rest-api"


@pytest.fixture()
def cfg(tmp_path):
    """A SyncConfig wired to a temporary backup directory."""
    return SyncConfig(
        api_token="test-token-abc123",
        base_url=BASE_URL,
        backup_dir=str(tmp_path / "diagrams"),
        sync_mode="sync",
        export_svg=False,
    )


@pytest.fixture()
def projects():
    """Minimal project hierarchy: Root > Child."""
    return [
        {"id": "root-1", "title": "Root", "parentID": None},
        {"id": "child-1", "title": "Child", "parentID": "root-1"},
    ]


@pytest.fixture()
def projects_by_id(projects):
    return {p["id"]: p for p in projects}


def make_doc(
    title="diagram-a",
    code="graph LR; A-->B",
    project_id="child-1",
    doc_id="doc-1",
    updated_at="2026-01-15T10:00:00Z",
):
    """Factory for a remote document dict."""
    return {
        "title": title,
        "code": code,
        "documentID": doc_id,
        "projectID": project_id,
        "updatedAt": updated_at,
    }


@pytest.fixture()
def mock_api():
    """Activate responses mock and return the RequestsMock context."""
    with responses.RequestsMock() as rsps:
        yield rsps


def seed_remote(rsps, projects, docs_by_project=None):
    """Register standard GET /projects and GET /projects/{id}/documents responses."""
    rsps.add(
        responses.GET,
        f"{BASE_URL}/projects",
        json=projects,
        status=200,
    )
    docs_by_project = docs_by_project or {}
    for proj in projects:
        pid = proj["id"]
        rsps.add(
            responses.GET,
            f"{BASE_URL}/projects/{pid}/documents",
            json=docs_by_project.get(pid, []),
            status=200,
        )


def write_local_mmd(backup_dir, rel_path, content="graph LR; X-->Y"):
    """Write a local .mmd file at *backup_dir/rel_path*."""
    from pathlib import Path

    full = Path(backup_dir) / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    return full


def seed_sync_meta(cfg, data):
    """Write sync metadata directly."""
    import os

    os.makedirs(os.path.dirname(cfg.sync_meta_file), exist_ok=True)
    with open(cfg.sync_meta_file, "w") as f:
        json.dump(data, f)
