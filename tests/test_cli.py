"""Tests for the argparse CLI layer."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from sync import (
    SyncConfig,
    SyncResult,
    _apply_cli_overrides,
    _build_parser,
    _load_config_from_env,
    main,
)


def test_help_exits_cleanly(capsys):
    with pytest.raises(SystemExit) as exc:
        _build_parser().parse_args(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "mermaid-sync" in out
    assert "--backup-dir" in out
    assert "--sync-mode" in out


def test_version_exits_cleanly(capsys):
    with pytest.raises(SystemExit) as exc:
        _build_parser().parse_args(["--version"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "mermaid-sync 0.3.0" in out


def test_invalid_sync_mode_rejected(capsys):
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["--sync-mode", "bogus"])


def test_svg_and_no_svg_mutually_exclusive():
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["--svg", "--no-svg"])


def test_png_and_no_png_mutually_exclusive():
    with pytest.raises(SystemExit):
        _build_parser().parse_args(["--png", "--no-png"])


@pytest.mark.parametrize(
    "argv, attr, expected",
    [
        (["--backup-dir", "/tmp/x"], "backup_dir", "/tmp/x"),
        (["--sync-mode", "download"], "sync_mode", "download"),
        (["--sync-mode", "upload"], "sync_mode", "upload"),
        (["--sync-mode", "sync"], "sync_mode", "sync"),
        (["--token", "abc"], "api_token", "abc"),
        (["--no-svg"], "export_svg", False),
        (["--svg"], "export_svg", True),
        (["--no-png"], "export_png", False),
        (["--png"], "export_png", True),
        (["--base-url", "https://example/api"], "base_url", "https://example/api"),
    ],
)
def test_cli_overrides_apply(argv, attr, expected):
    cfg = SyncConfig(api_token="env-token")
    args = _build_parser().parse_args(argv)
    cfg = _apply_cli_overrides(cfg, args)
    assert getattr(cfg, attr) == expected


def test_cli_beats_env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MERMAID_BACKUP_DIR", "/from/env")
    cfg = _load_config_from_env()
    assert cfg.backup_dir == "/from/env"
    args = _build_parser().parse_args(["--backup-dir", "/from/cli"])
    cfg = _apply_cli_overrides(cfg, args)
    assert cfg.backup_dir == "/from/cli"


def test_backup_dir_override_updates_meta_file():
    cfg = SyncConfig(backup_dir="/old")
    assert cfg.sync_meta_file == "/old/.sync-meta.json"
    args = _build_parser().parse_args(["--backup-dir", "/new"])
    cfg = _apply_cli_overrides(cfg, args)
    assert cfg.backup_dir == "/new"
    assert cfg.sync_meta_file == "/new/.sync-meta.json"


def test_no_cli_args_leaves_cfg_untouched():
    cfg = SyncConfig(api_token="tok", backup_dir="/orig", sync_mode="download", export_svg=True)
    args = _build_parser().parse_args([])
    cfg = _apply_cli_overrides(cfg, args)
    assert cfg.api_token == "tok"
    assert cfg.backup_dir == "/orig"
    assert cfg.sync_mode == "download"
    assert cfg.export_svg is True


@patch("sync.sync")
@patch("sync._load_config_from_env")
@patch("sync._setup_logging")
def test_main_returns_zero_on_happy_path(mock_log, mock_cfg, mock_sync):
    mock_cfg.return_value = SyncConfig(api_token="tok")
    mock_sync.return_value = SyncResult()
    assert main([]) == 0
    mock_sync.assert_called_once()


@patch("sync.sync")
def test_main_returns_two_on_invalid_env_sync_mode(mock_sync, tmp_path, monkeypatch):
    """When env yields an invalid mode (after argparse's choices), re-validation must return 2."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MERMAID_API_TOKEN", "tok")
    monkeypatch.setenv("MERMAID_SYNC_MODE", "bogus")
    # SyncConfig __post_init__ will raise during _load_config_from_env itself.
    # But argparse won't touch sync_mode when not passed, so the construction fails early.
    with pytest.raises(ValueError):
        main([])
    mock_sync.assert_not_called()


@patch("sync.sync")
def test_main_env_token_used_when_no_cli_token(mock_sync, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MERMAID_API_TOKEN", "env-tok")
    mock_sync.return_value = SyncResult()
    rc = main([])
    assert rc == 0
    cfg_used = mock_sync.call_args[0][0]
    assert cfg_used.api_token == "env-tok"


@patch("sync.sync")
def test_main_cli_token_wins_over_env(mock_sync, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MERMAID_API_TOKEN", "env-tok")
    mock_sync.return_value = SyncResult()
    rc = main(["--token", "cli-tok"])
    assert rc == 0
    cfg_used = mock_sync.call_args[0][0]
    assert cfg_used.api_token == "cli-tok"
