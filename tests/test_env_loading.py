"""Tests for CWD-based .env loading."""

from __future__ import annotations

from sync import _load_config_from_env


def test_loads_env_from_cwd(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("MERMAID_API_TOKEN=from-cwd\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MERMAID_API_TOKEN", raising=False)
    cfg = _load_config_from_env()
    assert cfg.api_token == "from-cwd"


def test_explicit_env_file_wins(tmp_path, monkeypatch):
    cwd_env = tmp_path / ".env"
    cwd_env.write_text("MERMAID_API_TOKEN=from-cwd\n")
    custom_env = tmp_path / "other.env"
    custom_env.write_text("MERMAID_API_TOKEN=from-explicit\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MERMAID_API_TOKEN", raising=False)
    cfg = _load_config_from_env(env_file=str(custom_env))
    assert cfg.api_token == "from-explicit"


def test_missing_env_file_is_not_fatal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MERMAID_API_TOKEN", raising=False)
    cfg = _load_config_from_env()
    assert cfg.api_token == ""


def test_explicit_env_file_that_does_not_exist_is_not_fatal(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MERMAID_API_TOKEN", raising=False)
    cfg = _load_config_from_env(env_file=str(tmp_path / "does-not-exist.env"))
    assert cfg.api_token == ""


def test_does_not_touch_monorepo_parent(tmp_path, monkeypatch):
    """Regression: the old loader walked three levels up. Ensure that behaviour is gone.

    Place a .env three levels *above* the cwd; the loader must ignore it.
    """
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    (tmp_path / ".env").write_text("MERMAID_API_TOKEN=should-not-load\n")
    monkeypatch.chdir(deep)
    monkeypatch.delenv("MERMAID_API_TOKEN", raising=False)
    cfg = _load_config_from_env()
    assert cfg.api_token == ""


def test_env_var_already_set_wins_over_file(tmp_path, monkeypatch):
    """load_dotenv(override=False) must not overwrite an already-exported value."""
    (tmp_path / ".env").write_text("MERMAID_API_TOKEN=from-file\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MERMAID_API_TOKEN", "from-environ")
    cfg = _load_config_from_env()
    assert cfg.api_token == "from-environ"


def test_loads_all_supported_vars_from_cwd(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "MERMAID_API_TOKEN=tok\n"
        "MERMAID_BASE_URL=https://example/api\n"
        "MERMAID_BACKUP_DIR=/tmp/d\n"
        "MERMAID_SYNC_MODE=download\n"
        "MERMAID_EXPORT_SVG=false\n"
        "MERMAID_EXPORT_PNG=false\n"
    )
    monkeypatch.chdir(tmp_path)
    for var in (
        "MERMAID_API_TOKEN",
        "MERMAID_BASE_URL",
        "MERMAID_BACKUP_DIR",
        "MERMAID_SYNC_MODE",
        "MERMAID_EXPORT_SVG",
        "MERMAID_EXPORT_PNG",
    ):
        monkeypatch.delenv(var, raising=False)
    cfg = _load_config_from_env()
    assert cfg.api_token == "tok"
    assert cfg.base_url == "https://example/api"
    assert cfg.backup_dir == "/tmp/d"
    assert cfg.sync_mode == "download"
    assert cfg.export_svg is False
    assert cfg.export_png is False
