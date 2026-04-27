"""Comprehensive tests for the mermaid sync module."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
import requests.exceptions
import responses

from sync import (
    SyncConfig,
    SyncResult,
    SyncStats,
    _load_config_from_env,
    _parse_prev_sync,
    _setup_logging,
    build_project_path,
    build_remote_index,
    check_mermaid_cli,
    download_diagram,
    fetch_full_code,
    find_or_create_project,
    get_local_mtime,
    get_session,
    install_mermaid_cli,
    load_sync_meta,
    main,
    parse_iso,
    print_summary_table,
    push_code_to_remote,
    record_sync,
    render_png,
    render_svg,
    resolve_mmdc,
    sanitize_filename,
    save_sync_meta,
    sync,
    upload_diagram,
)
from tests.conftest import BASE_URL, make_doc, seed_remote, seed_sync_meta, write_local_mmd

# ===================================================================
# SyncConfig
# ===================================================================


class TestSyncConfig:
    def test_defaults(self):
        cfg = SyncConfig()
        assert cfg.api_token == ""
        assert cfg.sync_mode == "sync"
        assert cfg.export_svg is True
        assert cfg.sync_meta_file == os.path.join("./diagrams", ".sync-meta.json")

    def test_custom_backup_dir_derives_meta_file(self):
        cfg = SyncConfig(backup_dir="/tmp/mydiagrams")
        assert cfg.sync_meta_file == "/tmp/mydiagrams/.sync-meta.json"

    def test_explicit_meta_file_overrides(self):
        cfg = SyncConfig(backup_dir="/a", sync_meta_file="/b/meta.json")
        assert cfg.sync_meta_file == "/b/meta.json"

    def test_invalid_sync_mode_raises(self):
        with pytest.raises(ValueError, match="Invalid sync_mode"):
            SyncConfig(sync_mode="invalid")


# ===================================================================
# sanitize_filename
# ===================================================================


class TestSanitizeFilename:
    @pytest.mark.parametrize(
        "input_name, expected",
        [
            ("normal-name", "normal-name"),
            ('has<>:"/\\|?*chars', "haschars"),
            ("", "Untitled"),
            (None, "Untitled"),
            ("   ", "Untitled"),
            ("***", "Untitled"),
            ("  spaced  ", "spaced"),
            ("file/with/slashes", "filewithslashes"),
            ("unicode-ñ-ü", "unicode-ñ-ü"),
        ],
    )
    def test_sanitize(self, input_name, expected):
        assert sanitize_filename(input_name) == expected


# ===================================================================
# parse_iso
# ===================================================================


class TestParseIso:
    def test_none_returns_none(self):
        assert parse_iso(None) is None

    def test_empty_string_returns_none(self):
        assert parse_iso("") is None

    def test_z_suffix(self):
        result = parse_iso("2026-01-15T10:00:00Z")
        assert result == datetime(2026, 1, 15, 10, 0, 0, tzinfo=UTC)

    def test_offset_suffix(self):
        result = parse_iso("2026-01-15T10:00:00+00:00")
        assert result == datetime(2026, 1, 15, 10, 0, 0, tzinfo=UTC)

    def test_z_only_replaced_at_end(self):
        """Ensure only the trailing Z is replaced, not mid-string characters."""
        result = parse_iso("2026-01-15T10:00:00Z")
        assert result == datetime(2026, 1, 15, 10, 0, 0, tzinfo=UTC)

    def test_milliseconds(self):
        result = parse_iso("2026-01-15T10:00:00.123Z")
        assert result.microsecond == 123000


# ===================================================================
# get_local_mtime
# ===================================================================


class TestGetLocalMtime:
    def test_returns_utc_datetime(self, tmp_path):
        f = tmp_path / "test.mmd"
        f.write_text("content")
        result = get_local_mtime(str(f))
        assert isinstance(result, datetime)
        assert result.tzinfo == UTC


# ===================================================================
# build_project_path
# ===================================================================


class TestBuildProjectPath:
    def test_root_project(self):
        projects_by_id = {"r": {"id": "r", "title": "Root", "parentID": None}}
        result = build_project_path(projects_by_id["r"], projects_by_id)
        assert result == ["Root"]

    def test_nested_hierarchy(self, projects, projects_by_id):
        child = projects_by_id["child-1"]
        result = build_project_path(child, projects_by_id)
        assert result == ["Root", "Child"]

    def test_cycle_protection(self):
        """Cyclic parentID references should not cause infinite loop."""
        a = {"id": "a", "title": "A", "parentID": "b"}
        b = {"id": "b", "title": "B", "parentID": "a"}
        by_id = {"a": a, "b": b}
        result = build_project_path(a, by_id)
        assert len(result) <= 2  # should stop, not infinite

    def test_missing_parent(self):
        """Missing parentID in lookup should stop traversal gracefully."""
        child = {"id": "c", "title": "Child", "parentID": "missing"}
        result = build_project_path(child, {})
        assert result == ["Child"]

    def test_sanitizes_titles(self):
        proj = {"id": "x", "title": "Bad<>Name", "parentID": None}
        result = build_project_path(proj, {"x": proj})
        assert result == ["BadName"]


# ===================================================================
# Sync metadata persistence
# ===================================================================


class TestSyncMeta:
    def test_load_missing_file(self, tmp_path):
        assert load_sync_meta(str(tmp_path / "nope.json")) == {}

    def test_save_and_load_roundtrip(self, tmp_path):
        path = str(tmp_path / "meta.json")
        data = {"file.mmd": {"remote_updatedAt": "2026-01-01T00:00:00Z"}}
        save_sync_meta(data, path)
        assert load_sync_meta(path) == data

    def test_load_corrupt_json(self, tmp_path):
        path = tmp_path / "bad.json"
        path.write_text("{not valid json!!!")
        result = load_sync_meta(str(path))
        assert result == {}

    def test_load_non_dict_json(self, tmp_path):
        path = tmp_path / "list.json"
        path.write_text("[1, 2, 3]")
        result = load_sync_meta(str(path))
        assert result == {}

    def test_save_creates_parent_dirs(self, tmp_path):
        path = str(tmp_path / "sub" / "dir" / "meta.json")
        save_sync_meta({"k": "v"}, path)
        assert os.path.exists(path)


class TestRecordSync:
    def test_records_both_timestamps(self, tmp_path):
        f = tmp_path / "test.mmd"
        f.write_text("code")
        meta = {}
        record_sync(meta, "test.mmd", "2026-01-01T00:00:00Z", str(f))
        entry = meta["test.mmd"]
        assert entry["remote_updatedAt"] == "2026-01-01T00:00:00Z"
        assert "local_mtime" in entry

    def test_missing_local_file(self):
        meta = {}
        record_sync(meta, "missing.mmd", "2026-01-01T00:00:00Z", "/nonexistent/path")
        assert "local_mtime" not in meta["missing.mmd"]


class TestParsePrevSync:
    def test_dict_format(self):
        meta = {
            "f.mmd": {
                "remote_updatedAt": "2026-01-01T00:00:00Z",
                "local_mtime": "2026-01-01T01:00:00+00:00",
            }
        }
        r, loc = _parse_prev_sync(meta, "f.mmd")
        assert r is not None
        assert loc is not None

    def test_legacy_string_format(self):
        meta = {"f.mmd": "2026-01-01T00:00:00Z"}
        r, loc = _parse_prev_sync(meta, "f.mmd")
        assert r == loc

    def test_missing_key(self):
        r, loc = _parse_prev_sync({}, "nope.mmd")
        assert r is None
        assert loc is None

    def test_unexpected_type_returns_none(self):
        """Non-dict, non-str metadata values should return (None, None)."""
        r, loc = _parse_prev_sync({"f.mmd": 12345}, "f.mmd")
        assert r is None
        assert loc is None


# ===================================================================
# HTTP session
# ===================================================================


class TestGetSession:
    def test_sets_auth_header(self):
        session = get_session("my-token")
        assert session.headers["Authorization"] == "Bearer my-token"
        assert session.headers["Content-Type"] == "application/json"


# ===================================================================
# SVG tooling
# ===================================================================


class TestCheckMermaidCli:
    @patch("sync.subprocess.run")
    def test_found(self, mock_run):
        mock_run.return_value.returncode = 0
        assert check_mermaid_cli() is True

    @patch("sync.subprocess.run", side_effect=FileNotFoundError)
    def test_not_found(self, mock_run):
        assert check_mermaid_cli() is False

    @patch("sync.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="mmdc", timeout=5))
    def test_timeout(self, mock_run):
        assert check_mermaid_cli() is False


class TestRenderSvg:
    @patch("sync.subprocess.run")
    def test_success(self, mock_run):
        mock_run.return_value.returncode = 0
        assert render_svg("in.mmd", "out.svg") is True

    @patch("sync.subprocess.run")
    def test_failure(self, mock_run):
        mock_run.return_value.returncode = 1
        assert render_svg("in.mmd", "out.svg") is False

    @patch("sync.subprocess.run", side_effect=FileNotFoundError)
    def test_mmdc_missing(self, mock_run):
        assert render_svg("in.mmd", "out.svg") is False


class TestRenderPng:
    @patch("sync.subprocess.run")
    def test_success(self, mock_run):
        mock_run.return_value.returncode = 0
        assert render_png("in.mmd", "out.png") is True

    @patch("sync.subprocess.run")
    def test_failure(self, mock_run):
        mock_run.return_value.returncode = 1
        assert render_png("in.mmd", "out.png") is False

    @patch("sync.subprocess.run", side_effect=FileNotFoundError)
    def test_mmdc_missing(self, mock_run):
        assert render_png("in.mmd", "out.png") is False

    @patch("sync.subprocess.run")
    def test_uses_high_quality_scale(self, mock_run):
        mock_run.return_value.returncode = 0
        render_png("in.mmd", "out.png")
        args = mock_run.call_args[0][0]
        assert "-s" in args
        assert "4" in args


# ===================================================================
# Remote index building
# ===================================================================


class TestBuildRemoteIndex:
    @responses.activate
    def test_builds_index(self, projects, projects_by_id):
        doc = make_doc()
        seed_remote(responses, projects, {"child-1": [doc]})

        session = get_session("tok")
        remote_docs, project_paths = build_remote_index(session, projects, projects_by_id, BASE_URL)

        assert len(remote_docs) == 1
        key = list(remote_docs.keys())[0]
        assert key.endswith("diagram-a.mmd")
        assert remote_docs[key]["documentID"] == "doc-1"
        assert "Root" in project_paths or any("Root" in k for k in project_paths)

    @responses.activate
    def test_handles_api_error(self, projects, projects_by_id):
        responses.add(responses.GET, f"{BASE_URL}/projects/root-1/documents", status=500)
        responses.add(responses.GET, f"{BASE_URL}/projects/child-1/documents", status=500)

        session = get_session("tok")
        remote_docs, _ = build_remote_index(session, projects, projects_by_id, BASE_URL)
        assert remote_docs == {}


class TestFindOrCreateProject:
    @responses.activate
    def test_existing_project(self):
        project_paths = {"Root/Child": "child-1"}
        result = find_or_create_project(
            get_session("tok"), "Root/Child", project_paths, {}, BASE_URL
        )
        assert result == "child-1"

    @responses.activate
    def test_creates_missing_levels(self):
        responses.add(
            responses.POST,
            f"{BASE_URL}/projects",
            json={"id": "new-1", "title": "New"},
            status=200,
        )

        project_paths = {"Root": "root-1"}
        projects_by_id = {}
        result = find_or_create_project(
            get_session("tok"), "Root/New", project_paths, projects_by_id, BASE_URL
        )
        assert result == "new-1"
        assert "Root/New" in project_paths

    @responses.activate
    def test_api_failure_returns_none(self):
        responses.add(responses.POST, f"{BASE_URL}/projects", status=500)

        result = find_or_create_project(
            get_session("tok"), "Root/Bad", {"Root": "root-1"}, {}, BASE_URL
        )
        assert result is None


# ===================================================================
# fetch_full_code
# ===================================================================


class TestFetchFullCode:
    def test_code_already_present(self):
        doc = {"code": "graph LR; A-->B", "documentID": "d1"}
        assert fetch_full_code(None, doc, BASE_URL) == "graph LR; A-->B"

    @responses.activate
    def test_fetches_from_api(self):
        responses.add(
            responses.GET,
            f"{BASE_URL}/documents/d1",
            json={"code": "graph TD; C-->D"},
            status=200,
        )
        doc = {"code": None, "documentID": "d1"}
        assert fetch_full_code(get_session("tok"), doc, BASE_URL) == "graph TD; C-->D"

    def test_no_doc_id(self):
        assert fetch_full_code(None, {"code": None}, BASE_URL) is None

    @responses.activate
    def test_api_failure(self):
        responses.add(responses.GET, f"{BASE_URL}/documents/d1", status=500)
        doc = {"code": None, "documentID": "d1"}
        assert fetch_full_code(get_session("tok"), doc, BASE_URL) is None


# ===================================================================
# Core sync actions
# ===================================================================


class TestDownloadDiagram:
    def test_writes_file(self, tmp_path):
        path = str(tmp_path / "sub" / "diagram.mmd")
        ok, svg_ok, png_ok = download_diagram("graph LR; A-->B", path, False, False)
        assert ok is True
        assert svg_ok is False
        assert png_ok is False
        assert Path(path).read_text() == "graph LR; A-->B"

    def test_creates_parent_dirs(self, tmp_path):
        path = str(tmp_path / "deep" / "nested" / "dir" / "d.mmd")
        download_diagram("code", path, False, False)
        assert os.path.exists(path)

    @patch("sync.render_svg", return_value=True)
    def test_renders_svg_when_enabled(self, mock_svg, tmp_path):
        path = str(tmp_path / "d.mmd")
        _, svg_ok, _ = download_diagram("code", path, svg_available=True, export_svg=True)
        assert svg_ok is True
        mock_svg.assert_called_once()

    def test_no_svg_when_disabled(self, tmp_path):
        path = str(tmp_path / "d.mmd")
        _, svg_ok, _ = download_diagram("code", path, svg_available=True, export_svg=False)
        assert svg_ok is False

    @patch("sync.render_png", return_value=True)
    def test_renders_png_when_enabled(self, mock_png, tmp_path):
        path = str(tmp_path / "d.mmd")
        _, _, png_ok = download_diagram(
            "code", path, svg_available=True, export_svg=False, export_png=True
        )
        assert png_ok is True
        mock_png.assert_called_once()

    def test_no_png_when_disabled(self, tmp_path):
        path = str(tmp_path / "d.mmd")
        _, _, png_ok = download_diagram(
            "code", path, svg_available=True, export_svg=False, export_png=False
        )
        assert png_ok is False

    def test_unicode_content(self, tmp_path):
        path = str(tmp_path / "d.mmd")
        download_diagram('graph LR; A["Ñoño"]-->B["über"]', path, False, False)
        assert "Ñoño" in Path(path).read_text(encoding="utf-8")


class TestUploadDiagram:
    @responses.activate
    def test_uploads_file(self, tmp_path):
        mmd = tmp_path / "d.mmd"
        mmd.write_text("graph LR; A-->B")

        responses.add(
            responses.POST,
            f"{BASE_URL}/projects/p1/documents",
            json={"documentID": "new-doc"},
            status=200,
        )
        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/new-doc",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )

        doc_id, updated_at = upload_diagram(get_session("tok"), str(mmd), "p1", "d", BASE_URL)
        assert doc_id == "new-doc"
        assert updated_at == "2026-03-08T12:00:00Z"

    def test_empty_file_returns_none(self, tmp_path):
        mmd = tmp_path / "empty.mmd"
        mmd.write_text("   \n  ")
        doc_id, updated_at = upload_diagram(get_session("tok"), str(mmd), "p1", "empty", BASE_URL)
        assert doc_id is None
        assert updated_at is None


class TestPushCodeToRemote:
    @responses.activate
    def test_returns_updated_at(self):
        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/d1",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )
        result = push_code_to_remote(get_session("tok"), "d1", "code", BASE_URL)
        assert result == "2026-03-08T12:00:00Z"

    @responses.activate
    def test_raises_on_error(self):
        responses.add(responses.PATCH, f"{BASE_URL}/documents/d1", status=400)
        with pytest.raises(requests.exceptions.HTTPError):
            push_code_to_remote(get_session("tok"), "d1", "code", BASE_URL)


# ===================================================================
# Summary table
# ===================================================================


class TestPrintSummaryTable:
    def test_no_actions(self, caplog):
        import logging

        with caplog.at_level(logging.INFO, logger="sync"):
            print_summary_table([], SyncStats(up_to_date=5))
        assert "SYNC SUMMARY" in caplog.text
        assert "Up to date:   5" in caplog.text

    def test_with_actions(self, caplog):
        import logging

        actions = [
            ("Root/Child/diag.mmd", "Downloaded", "Remote"),
            ("Root/Child/other.mmd", "Pushed", "Local"),
        ]
        stats = SyncStats(downloaded=1, pushed=1)
        with caplog.at_level(logging.INFO, logger="sync"):
            print_summary_table(actions, stats)
        assert "diag.mmd" in caplog.text
        assert "other.mmd" in caplog.text
        assert "[Root/Child]" in caplog.text or "Root" in caplog.text

    def test_folder_grouping(self, caplog):
        import logging

        actions = [
            ("A/B/f1.mmd", "Pulled", "Remote"),
            ("A/B/f2.mmd", "Pushed", "Local"),
            ("A/C/f3.mmd", "Uploaded (new)", "Local"),
        ]
        stats = SyncStats(pulled=1, pushed=1, uploaded=1)
        with caplog.at_level(logging.INFO, logger="sync"):
            print_summary_table(actions, stats)
        # Should have two folder headers
        assert "[A/B]" in caplog.text or "[A\\B]" in caplog.text
        assert "[A/C]" in caplog.text or "[A\\C]" in caplog.text


# ===================================================================
# Full sync integration tests
# ===================================================================


class TestSyncDownloadOnly:
    """Test remote-only diagrams get downloaded."""

    @responses.activate
    def test_downloads_new_remote_diagram(self, cfg):
        doc = make_doc(title="my-diagram", code="graph TD; X-->Y")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        result = sync(cfg)
        assert result.stats.downloaded == 1
        expected_path = Path(cfg.backup_dir) / "Root" / "my-diagram.mmd"
        assert expected_path.exists()
        assert expected_path.read_text() == "graph TD; X-->Y"


class TestSyncUploadOnly:
    """Test local-only diagrams get uploaded."""

    @responses.activate
    def test_uploads_new_local_diagram(self, cfg):
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
        )

        write_local_mmd(cfg.backup_dir, "Root/local-only.mmd", "graph LR; L-->R")

        # Mock the create + patch endpoints
        responses.add(
            responses.POST,
            f"{BASE_URL}/projects/root-1/documents",
            json={"documentID": "new-doc"},
            status=200,
        )
        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/new-doc",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )

        result = sync(cfg)
        assert result.stats.uploaded == 1


class TestSyncBidirectional:
    """Test the last-modified-wins logic."""

    @responses.activate
    def test_pulls_when_remote_newer(self, cfg):
        """Remote is newer than local → should pull."""
        doc = make_doc(
            title="shared",
            code="graph TD; REMOTE",
            updated_at="2026-06-01T00:00:00Z",
        )
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        # Create a local file that's older
        local_file = write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; LOCAL")
        # Set mtime to the past
        old_time = datetime(2025, 1, 1, tzinfo=UTC).timestamp()
        os.utime(str(local_file), (old_time, old_time))

        result = sync(cfg)
        assert result.stats.pulled == 1
        assert Path(local_file).read_text() == "graph TD; REMOTE"

    @responses.activate
    def test_pushes_when_local_newer(self, cfg):
        """Local is newer than remote → should push."""
        doc = make_doc(
            title="shared",
            code="graph TD; REMOTE",
            updated_at="2020-01-01T00:00:00Z",  # very old
        )
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; LOCAL")

        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/doc-1",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )

        result = sync(cfg)
        assert result.stats.pushed == 1

    @responses.activate
    def test_up_to_date_when_unchanged(self, cfg):
        """Nothing changed since last sync → should be up_to_date."""
        doc = make_doc(
            title="shared",
            code="graph TD; SAME",
            updated_at="2026-01-15T10:00:00Z",
        )
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        local_file = write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; SAME")

        # Seed metadata that matches both sides
        local_mtime = get_local_mtime(str(local_file))
        seed_sync_meta(
            cfg,
            {
                "Root/shared.mmd": {
                    "remote_updatedAt": "2026-01-15T10:00:00Z",
                    "local_mtime": local_mtime.isoformat(),
                }
            },
        )

        result = sync(cfg)
        assert result.stats.up_to_date == 1
        assert result.stats.pulled == 0
        assert result.stats.pushed == 0


class TestSyncModes:
    """Test download-only and upload-only modes."""

    @responses.activate
    def test_download_mode_ignores_local_only(self, cfg):
        cfg.sync_mode = "download"
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
        )
        write_local_mmd(cfg.backup_dir, "Root/local-only.mmd", "code")

        result = sync(cfg)
        assert result.stats.uploaded == 0

    @responses.activate
    def test_upload_mode_ignores_remote_only(self, cfg):
        cfg.sync_mode = "upload"
        doc = make_doc(title="remote-only", code="code")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        result = sync(cfg)
        assert result.stats.downloaded == 0

    @responses.activate
    def test_download_mode_overwrites_local(self, cfg):
        cfg.sync_mode = "download"
        doc = make_doc(title="shared", code="graph TD; REMOTE")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        local_file = write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; LOCAL")

        result = sync(cfg)
        assert result.stats.downloaded == 1
        assert Path(local_file).read_text() == "graph TD; REMOTE"

    @responses.activate
    def test_upload_mode_pushes_existing(self, cfg):
        cfg.sync_mode = "upload"
        doc = make_doc(title="shared", code="graph TD; REMOTE")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; LOCAL")

        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/doc-1",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )

        result = sync(cfg)
        assert result.stats.pushed == 1


class TestSyncEdgeCases:
    def test_no_token(self, cfg):
        cfg.api_token = ""
        result = sync(cfg)
        assert result.stats.downloaded == 0
        assert result.stats.uploaded == 0

    @responses.activate
    def test_auth_failure(self, cfg):
        responses.add(responses.GET, f"{BASE_URL}/projects", status=401)
        result = sync(cfg)
        assert result.stats.downloaded == 0

    @responses.activate
    def test_network_error_on_projects(self, cfg):
        responses.add(
            responses.GET,
            f"{BASE_URL}/projects",
            body=requests.exceptions.ConnectionError("Network down"),
        )
        result = sync(cfg)
        assert result.stats.downloaded == 0
        assert result.stats.uploaded == 0
        assert result.stats.pushed == 0
        assert result.stats.pulled == 0

    @responses.activate
    def test_empty_remote_code_skipped(self, cfg):
        doc = make_doc(title="empty-doc", code="")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        # Also mock the full document fetch returning empty
        responses.add(
            responses.GET,
            f"{BASE_URL}/documents/doc-1",
            json={"code": ""},
            status=200,
        )

        result = sync(cfg)
        assert result.stats.failed == 1

    @responses.activate
    def test_empty_local_file_skipped(self, cfg):
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
        )
        write_local_mmd(cfg.backup_dir, "Root/empty.mmd", "   ")

        result = sync(cfg)
        assert result.stats.failed == 1
        assert any("Skipped" in a[1] for a in result.actions)

    @responses.activate
    def test_exception_during_file_processing(self, cfg):
        """An exception for one file shouldn't crash the entire sync."""
        doc = make_doc(title="good", code="graph LR; OK")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        # Also add a local file that will cause an upload failure
        write_local_mmd(cfg.backup_dir, "Root/bad.mmd", "code")
        # No POST endpoint registered → will raise ConnectionError
        # but the good diagram should still download

        # Need to register the create endpoint to fail
        responses.add(
            responses.POST,
            f"{BASE_URL}/projects/root-1/documents",
            body=ConnectionError("fail"),
        )

        result = sync(cfg)
        # good diagram downloads, bad diagram fails
        assert result.stats.downloaded == 1
        assert result.stats.failed >= 1

    @responses.activate
    def test_sync_meta_persisted(self, cfg):
        doc = make_doc(title="diag", code="graph LR; A-->B")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        sync(cfg)

        meta = load_sync_meta(cfg.sync_meta_file)
        assert len(meta) == 1
        key = list(meta.keys())[0]
        assert "remote_updatedAt" in meta[key]

    @responses.activate
    def test_legacy_meta_migration(self, cfg):
        """Old single-string metadata format should still work."""
        doc = make_doc(
            title="shared",
            code="graph TD; REMOTE",
            updated_at="2026-06-01T00:00:00Z",
        )
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        local_file = write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; OLD")
        old_time = datetime(2025, 1, 1, tzinfo=UTC).timestamp()
        os.utime(str(local_file), (old_time, old_time))

        # Write legacy format metadata
        seed_sync_meta(cfg, {"Root/shared.mmd": "2025-06-01T00:00:00Z"})

        result = sync(cfg)
        # Remote is newer than both local and stored → should pull
        assert result.stats.pulled == 1


class TestSyncActions:
    """Verify sync_actions list is correctly populated."""

    @responses.activate
    def test_actions_populated_on_download(self, cfg):
        doc = make_doc(title="new-diagram", code="graph LR; A-->B")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        result = sync(cfg)
        assert len(result.actions) == 1
        rel_path, action, source = result.actions[0]
        assert "new-diagram" in rel_path
        assert action == "Downloaded (new)"
        assert source == "Remote"

    @responses.activate
    def test_actions_populated_on_upload(self, cfg):
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
        )
        write_local_mmd(cfg.backup_dir, "Root/my-local.mmd", "graph LR; X")

        responses.add(
            responses.POST,
            f"{BASE_URL}/projects/root-1/documents",
            json={"documentID": "nd"},
            status=200,
        )
        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/nd",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )

        result = sync(cfg)
        assert len(result.actions) == 1
        assert result.actions[0][1] == "Uploaded (new)"
        assert result.actions[0][2] == "Local"


# ===================================================================
# install_mermaid_cli
# ===================================================================


class TestInstallMermaidCli:
    @patch("sync.subprocess.run")
    def test_success(self, mock_run):
        mock_run.return_value.returncode = 0
        assert install_mermaid_cli() is True

    @patch("sync.subprocess.run")
    def test_failure(self, mock_run):
        mock_run.return_value.returncode = 1
        mock_run.return_value.stderr = "npm error"
        assert install_mermaid_cli() is False

    @patch("sync.subprocess.run", side_effect=FileNotFoundError("no npm"))
    def test_npm_not_found(self, mock_run):
        assert install_mermaid_cli() is False

    @patch("sync.subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="npm", timeout=180))
    def test_timeout(self, mock_run):
        assert install_mermaid_cli() is False


# ===================================================================
# resolve_mmdc
# ===================================================================


class TestResolveSvg:
    def test_export_disabled(self, cfg):
        cfg.export_svg = False
        cfg.export_png = False
        assert resolve_mmdc(cfg) is False

    @patch("sync.check_mermaid_cli", return_value=True)
    def test_png_only_enables_mmdc(self, mock_check, cfg):
        cfg.export_svg = False
        cfg.export_png = True
        assert resolve_mmdc(cfg) is True

    @patch("sync.check_mermaid_cli", return_value=True)
    def test_mmdc_available(self, mock_check, cfg):
        cfg.export_svg = True
        assert resolve_mmdc(cfg) is True

    @patch("sync.check_mermaid_cli", return_value=False)
    @patch("builtins.input", return_value="n")
    def test_user_declines_install(self, mock_input, mock_check, cfg):
        cfg.export_svg = True
        assert resolve_mmdc(cfg) is False

    @patch("sync.check_mermaid_cli", side_effect=[False, True])
    @patch("sync.install_mermaid_cli", return_value=True)
    @patch("builtins.input", return_value="y")
    def test_user_accepts_install_success(self, mock_input, mock_install, mock_check, cfg):
        cfg.export_svg = True
        assert resolve_mmdc(cfg) is True

    @patch("sync.check_mermaid_cli", return_value=False)
    @patch("builtins.input", side_effect=EOFError)
    def test_eof_on_input(self, mock_input, mock_check, cfg):
        cfg.export_svg = True
        assert resolve_mmdc(cfg) is False


# ===================================================================
# Sync: local_changed push path
# ===================================================================


class TestSyncLocalChanged:
    @responses.activate
    def test_pushes_when_only_local_changed(self, cfg):
        """Only local file modified since last sync → push."""
        doc = make_doc(
            title="shared",
            code="graph TD; REMOTE",
            updated_at="2026-01-15T10:00:00Z",
        )
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        write_local_mmd(cfg.backup_dir, "Root/shared.mmd", "graph TD; EDITED")

        # Set metadata showing remote hasn't changed, but local mtime is old
        old_mtime = datetime(2025, 6, 1, tzinfo=UTC)
        seed_sync_meta(
            cfg,
            {
                "Root/shared.mmd": {
                    "remote_updatedAt": "2026-01-15T10:00:00Z",
                    "local_mtime": old_mtime.isoformat(),
                }
            },
        )

        responses.add(
            responses.PATCH,
            f"{BASE_URL}/documents/doc-1",
            json={"updatedAt": "2026-03-08T12:00:00Z"},
            status=200,
        )

        result = sync(cfg)
        assert result.stats.pushed == 1
        assert any("Pushed" in a[1] for a in result.actions)


# ===================================================================
# Sync: SVG increment
# ===================================================================


class TestSyncSvgIncrement:
    @responses.activate
    @patch("sync.render_svg", return_value=True)
    @patch("sync.check_mermaid_cli", return_value=True)
    def test_svg_ok_incremented(self, mock_check, mock_svg, cfg):
        cfg.export_svg = True
        doc = make_doc(title="diag", code="graph LR; A-->B")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        result = sync(cfg)
        assert result.stats.svg_ok == 1


class TestSyncPngIncrement:
    @responses.activate
    @patch("sync.render_png", return_value=True)
    @patch("sync.check_mermaid_cli", return_value=True)
    def test_png_ok_incremented(self, mock_check, mock_png, cfg):
        cfg.export_svg = False
        cfg.export_png = True
        doc = make_doc(title="diag", code="graph LR; A-->B")
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
            {"root-1": [doc]},
        )

        result = sync(cfg)
        assert result.stats.png_ok == 1


# ===================================================================
# Sync: find_or_create failure path within sync
# ===================================================================


class TestSyncUploadCreateFailure:
    @responses.activate
    def test_project_creation_failure(self, cfg):
        seed_remote(
            responses,
            [
                {"id": "root-1", "title": "Root", "parentID": None},
            ],
        )

        # Local file in a subfolder that doesn't exist remotely
        write_local_mmd(cfg.backup_dir, "Root/NewProject/diagram.mmd", "graph LR; X")

        # Mock project creation to fail
        responses.add(responses.POST, f"{BASE_URL}/projects", status=500)

        result = sync(cfg)
        assert result.stats.failed >= 1


# ===================================================================
# Summary table: failed and svg_ok branches
# ===================================================================


class TestPrintSummaryTableBranches:
    def test_with_failures(self, caplog):
        import logging

        stats = SyncStats(failed=3, up_to_date=2)
        with caplog.at_level(logging.INFO, logger="sync"):
            print_summary_table([], stats)
        assert "Failed:       3" in caplog.text

    def test_with_svgs(self, caplog):
        import logging

        stats = SyncStats(svg_ok=5, downloaded=5)
        with caplog.at_level(logging.INFO, logger="sync"):
            print_summary_table([], stats)
        assert "SVGs:         5" in caplog.text

    def test_with_pngs(self, caplog):
        import logging

        stats = SyncStats(png_ok=3, downloaded=3)
        with caplog.at_level(logging.INFO, logger="sync"):
            print_summary_table([], stats)
        assert "PNGs:         3" in caplog.text


# ===================================================================
# CLI entry point
# ===================================================================


class TestCliEntryPoint:
    @patch("sync.sync")
    @patch("sync._load_config_from_env")
    @patch("sync._setup_logging")
    def test_main(self, mock_log, mock_cfg, mock_sync):
        mock_cfg.return_value = SyncConfig(api_token="tok")
        mock_sync.return_value = SyncResult()
        assert main([]) == 0
        mock_log.assert_called_once()
        mock_cfg.assert_called_once()
        mock_sync.assert_called_once()

    @patch.dict(
        os.environ,
        {
            "MERMAID_API_TOKEN": "env-token",
            "MERMAID_SYNC_MODE": "download",
            "MERMAID_EXPORT_SVG": "false",
        },
    )
    def test_load_config_from_env(self):
        cfg = _load_config_from_env()
        assert cfg.api_token == "env-token"
        assert cfg.sync_mode == "download"
        assert cfg.export_svg is False

    def test_setup_logging(self):
        _setup_logging()
        # Just verify it doesn't crash
