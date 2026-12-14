import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config import factory_reset


def _set_reset_paths(monkeypatch, app_root, data_dir):
    monkeypatch.setattr(factory_reset, "PROJECT_ROOT", app_root)
    monkeypatch.setattr(factory_reset, "APP_STATE_DIR", app_root)
    monkeypatch.setattr(factory_reset, "DATA_DIR", data_dir)
    monkeypatch.setattr(factory_reset, "_port_in_use", lambda _port: False)
    monkeypatch.setenv("TDM_PORT", "18080")
    monkeypatch.delenv("TDM_INSTANCES_FILE", raising=False)
    monkeypatch.delenv("TDM_WEB_AUTH_FILE", raising=False)


def test_factory_reset_clears_user_state_but_preserves_source(monkeypatch, tmp_path):
    app_root = tmp_path / "project"
    data_dir = app_root / "data"
    (app_root / "main.py").parent.mkdir(parents=True)
    (app_root / "main.py").write_text("source", encoding="utf-8")
    (data_dir / "accounts" / "primary").mkdir(parents=True)
    (data_dir / "accounts" / "primary" / "cookies.jar").write_text("session", encoding="utf-8")
    (data_dir / "web_config.json").write_text(
        json.dumps({"setup_done": True, "password": "secret", "active_account": "primary"}),
        encoding="utf-8",
    )
    (data_dir / "instances.json").write_text(json.dumps({"instances": []}), encoding="utf-8")

    legacy_instances = app_root / "instances.json"
    legacy_instances.write_text(json.dumps({"instances": []}), encoding="utf-8")
    external_instances = tmp_path / "custom_state" / "instances.json"
    external_instances.parent.mkdir()
    external_instances.write_text(json.dumps({"instances": []}), encoding="utf-8")
    pairings = app_root / "discord_bot" / "pairings.json"
    pairings.parent.mkdir()
    pairings.write_text("{}", encoding="utf-8")
    shared_auth = tmp_path / "shared" / "web_auth.json"
    shared_auth.parent.mkdir()
    shared_auth.write_text(
        json.dumps({"setup_done": True, "password": "secret", "keep": "value"}),
        encoding="utf-8",
    )

    _set_reset_paths(monkeypatch, app_root, data_dir)
    monkeypatch.setenv("TDM_INSTANCES_FILE", str(external_instances))
    monkeypatch.setenv("TDM_WEB_AUTH_FILE", str(shared_auth))

    factory_reset.reset_to_defaults()

    assert list(data_dir.iterdir()) == []
    assert not legacy_instances.exists()
    assert not external_instances.exists()
    assert not pairings.exists()
    assert json.loads(shared_auth.read_text(encoding="utf-8")) == {"keep": "value"}
    assert (app_root / "main.py").read_text(encoding="utf-8") == "source"


def test_factory_reset_refuses_to_delete_project_root(monkeypatch, tmp_path):
    app_root = tmp_path / "project"
    app_root.mkdir()
    marker = app_root / "main.py"
    marker.write_text("source", encoding="utf-8")
    _set_reset_paths(monkeypatch, app_root, app_root)

    with pytest.raises(ValueError, match="unsafe data directory"):
        factory_reset.reset_to_defaults()

    assert marker.read_text(encoding="utf-8") == "source"


def test_factory_reset_refuses_while_a_tdm_port_is_listening(monkeypatch, tmp_path):
    app_root = tmp_path / "project"
    data_dir = app_root / "data"
    data_dir.mkdir(parents=True)
    marker = data_dir / "settings.json"
    marker.write_text("settings", encoding="utf-8")
    _set_reset_paths(monkeypatch, app_root, data_dir)
    monkeypatch.setattr(factory_reset, "_port_in_use", lambda port: port == 18080)

    with pytest.raises(RuntimeError, match="Stop the main process"):
        factory_reset.reset_to_defaults()

    assert marker.read_text(encoding="utf-8") == "settings"


def test_factory_reset_refuses_while_a_spawned_instance_is_listening(monkeypatch, tmp_path):
    app_root = tmp_path / "project"
    data_dir = app_root / "data"
    data_dir.mkdir(parents=True)
    marker = data_dir / "settings.json"
    marker.write_text("settings", encoding="utf-8")
    registry = tmp_path / "custom_state" / "instances.json"
    registry.parent.mkdir()
    registry.write_text(
        json.dumps({"instances": [{"spawned": True, "port": 18081}]}),
        encoding="utf-8",
    )
    _set_reset_paths(monkeypatch, app_root, data_dir)
    monkeypatch.setenv("TDM_INSTANCES_FILE", str(registry))
    monkeypatch.setattr(factory_reset, "_port_in_use", lambda port: port == 18081)

    with pytest.raises(RuntimeError, match="18081"):
        factory_reset.reset_to_defaults()

    assert marker.read_text(encoding="utf-8") == "settings"
    assert registry.exists()


def test_factory_reset_requires_confirmation_in_noninteractive_cli(tmp_path):
    config = tmp_path / "web_config.json"
    config.write_text(json.dumps({"setup_done": True, "password": "secret"}), encoding="utf-8")
    env = {**os.environ, "TDM_DATA_DIR": str(tmp_path)}

    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"), "--factory-reset"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )

    assert result.returncode == 2
    assert "--factory-reset --yes" in result.stderr
    assert json.loads(config.read_text(encoding="utf-8"))["password"] == "secret"
